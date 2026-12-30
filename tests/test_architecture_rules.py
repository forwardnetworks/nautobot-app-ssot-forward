"""Import rules for the ports-and-adapters layout (ARCHITECTURE.md, Ports and Adapters).

Static layer checks see edges between modules, but not three things this layout depends on:
an import of the composition root from the wrong layer, an import that reaches an adapter
through a package facade (an ``__init__`` re-export), and a port that re-exports a name nobody
uses. These tests hold those closed.
"""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PACKAGE = REPO / "forward_nautobot"
ROOT_MODULE = "forward_nautobot.composition_root"
FACADES = ("forward_nautobot", "forward_nautobot.integrations.forward")
PORT_PACKAGES = (
    "forward_nautobot.integrations.forward.ports",
    "forward_nautobot.integrations.datum.ports",
)


# The driving side: the only modules that may ask the composition root for adapters.
PRIMARY_ADAPTERS = (
    "forward_nautobot/jobs.py",
    "forward_nautobot/integrations/forward/jobs.py",
    "forward_nautobot/integrations/datum/jobs.py",
    "forward_nautobot/views.py",
    "forward_nautobot/template_content.py",
    "forward_nautobot/forms.py",
    "forward_nautobot/urls.py",
    "forward_nautobot/navigation.py",
    "forward_nautobot/api",
    "forward_nautobot/management",
)


def _is_primary_adapter(rel_path: str) -> bool:
    return any(rel_path == key or rel_path.startswith(key + "/") for key in PRIMARY_ADAPTERS)


def _module_name(path: Path) -> str:
    parts = path.relative_to(REPO).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _source_files() -> list[Path]:
    return [
        p
        for p in sorted(PACKAGE.rglob("*.py"))
        if "migrations" not in p.parts and "__pycache__" not in p.parts
    ]


def _imports(path: Path) -> list[tuple[str, tuple[str, ...]]]:
    """(absolute module, imported names) for every import in the file, at any depth."""
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.extend((alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            found.append((target, tuple(alias.name for alias in node.names)))
    return found


def _is_submodule(package: str, name: str) -> bool:
    base = REPO.joinpath(*package.split("."))
    return (base / f"{name}.py").exists() or (base / name / "__init__.py").exists()


def _defined_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def test_only_primary_adapters_import_the_composition_root():
    offenders = []
    for path in _source_files():
        rel = str(path.relative_to(REPO))
        if _module_name(path) == ROOT_MODULE:
            continue
        for target, names in _imports(path):
            touches_root = target == ROOT_MODULE or (
                target == "forward_nautobot" and "composition_root" in names
            )
            if touches_root and not _is_primary_adapter(rel):
                offenders.append(rel)
    assert offenders == [], "composition root imported outside a primary adapter: " + ", ".join(
        sorted(set(offenders))
    )


def test_no_module_imports_a_re_exported_name_through_a_package_facade():
    offenders = []
    for path in _source_files():
        rel = str(path.relative_to(REPO))
        for target, names in _imports(path):
            if target not in FACADES:
                continue
            facade = REPO.joinpath(*target.split("."), "__init__.py")
            defined = _defined_names(facade)
            for name in names:
                if name in defined or _is_submodule(target, name):
                    continue
                offenders.append(f"{rel}: from {target} import {name}")
    assert offenders == [], (
        "imports through a facade hide the real edge from the grade: " + "; ".join(offenders)
    )


def test_every_name_a_port_re_exports_has_a_consumer_outside_the_ports():
    port_files = [p for p in _source_files() if _module_name(p).startswith(PORT_PACKAGES)]
    consumers: set[tuple[str, str]] = set()
    for path in _source_files():
        if _module_name(path).startswith(PORT_PACKAGES):
            continue
        for target, names in _imports(path):
            consumers.update((target, name) for name in names)
    unused = []
    for port in port_files:
        module = _module_name(port)
        tree = ast.parse(port.read_text(encoding="utf-8"))
        for node in tree.body:
            # A re-export is an import from this project; stdlib and typing imports are not.
            if isinstance(node, ast.ImportFrom) and (
                node.level or (node.module or "").startswith("forward_nautobot")
            ):
                for alias in node.names:
                    name = alias.asname or alias.name
                    if (module, name) not in consumers:
                        unused.append(f"{module}.{name}")
    assert unused == [], "port re-exports nobody uses: " + ", ".join(unused)


def _resolve_from(package: str, node: ast.ImportFrom) -> str:
    if node.level:
        base = package.split(".")
        base = base[: len(base) - (node.level - 1)]
        return ".".join(base + ([node.module] if node.module else []))
    return node.module or ""


def _module_source(module: str, overlay: dict[str, str]) -> tuple[str, bool] | None:
    """(source text, is a package) for a project module; ``overlay`` stands in for files."""
    if module in overlay:
        return overlay[module], False
    base = REPO.joinpath(*module.split("."))
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py").read_text(encoding="utf-8"), False
    if (base / "__init__.py").is_file():
        return (base / "__init__.py").read_text(encoding="utf-8"), True
    return None


def _is_project_module(module: str, overlay: dict[str, str]) -> bool:
    return _module_source(module, overlay) is not None


def _is_constant_name(name: str) -> bool:
    return name.isupper() or (name.upper() == name and any(ch.isalpha() for ch in name))


# Builtins that build data from data. Any other call in a constant is refused.
_DATA_CONSTRUCTORS = frozenset(
    {"tuple", "frozenset", "list", "dict", "set", "str", "int", "float", "bool", "bytes"}
)


def _binding(module: str, name: str, overlay: dict[str, str]) -> tuple | None:
    """The last top-level binding of ``module.name``, following imports inside the project.

    Returns ``("class", node, module)``, ``("value", expr, module)``, ``("function",)``,
    ``("module",)``, ``("external",)`` or ``None`` when nothing at top level binds the name.
    A name bound only inside a block (an ``if`` or a ``try``) is not seen, so it is refused.
    """
    for _ in range(6):
        found = _module_source(module, overlay)
        if found is None:
            return None
        text, is_package = found
        package = module if is_package else module.rpartition(".")[0]
        result: tuple | None = None
        follow: tuple[str, str] | None = None
        for node in ast.parse(text).body:
            if isinstance(node, ast.ClassDef) and node.name == name:
                result, follow = ("class", node, module), None
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
                result, follow = ("function",), None
            elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets
            ):
                result, follow = ("value", node.value, module), None
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == name
            ):
                result, follow = ("value", node.value, module), None
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if (alias.asname or alias.name) != name:
                        continue
                    target = _resolve_from(package, node)
                    if _is_project_module(f"{target}.{alias.name}", overlay):
                        result, follow = ("module",), None
                    elif not target.startswith("forward_nautobot"):
                        result, follow = ("external",), None
                    else:
                        result, follow = None, (target, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if (alias.asname or alias.name.partition(".")[0]) == name:
                        result, follow = ("module",), None
        if follow is None:
            return result
        module, name = follow
    return None


def _class_is_callable(node: ast.ClassDef, module: str, overlay: dict[str, str], depth=0) -> bool:
    """Whether instances of this project class are callable (it or a base defines __call__)."""
    if depth > 5:
        return True
    if any(
        isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name == "__call__"
        for item in node.body
    ):
        return True
    for base in node.bases:
        if not isinstance(base, ast.Name):
            return True  # an attribute or subscripted base: unknown, so fail closed
        found = _binding(module, base.id, overlay)
        if found is None:
            builtin = getattr(builtins, base.id, None)
            if not isinstance(builtin, type) or "__call__" in vars(builtin):
                return True
        elif found[0] == "class":
            if _class_is_callable(found[1], found[2], overlay, depth + 1):
                return True
        else:
            return True
    return False


def _imported_from(module: str, name: str, overlay: dict[str, str]) -> tuple[str, str] | None:
    """``(source module, original name)`` of an absolute top-level ``from X import name``."""
    found = _module_source(module, overlay)
    if found is None:
        return None
    result = None
    for node in ast.parse(found[0]).body:
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    result = (node.module or "", alias.name)
    return result


def _is_stdlib_name(node: ast.expr, module: str, overlay: dict[str, str], want) -> bool:
    """Whether ``node`` is a bare name imported as ``want`` (``("dataclasses", "field")``)."""
    return (
        isinstance(node, ast.Name)
        and _binding(module, node.id, overlay) == ("external",)
        and _imported_from(module, node.id, overlay) == want
    )


def _is_field_default(value: ast.expr, module: str, overlay: dict[str, str]) -> bool:
    """A ``dataclasses.field(...)`` default whose arguments are data or a data builtin factory."""
    if not isinstance(value, ast.Call) or value.args:
        return False
    if not _is_stdlib_name(value.func, module, overlay, ("dataclasses", "field")):
        return False
    for keyword in value.keywords:
        if keyword.arg == "default_factory":
            factory = keyword.value
            if not (
                isinstance(factory, ast.Name)
                and factory.id in _DATA_CONSTRUCTORS
                and _binding(module, factory.id, overlay) is None
            ):
                return False
        elif keyword.arg is None or not _is_data(keyword.value, module, overlay):
            return False
    return True


_METHOD_DECORATORS = frozenset({"property", "staticmethod", "classmethod"})


def _binds_or_calls(node: ast.AST) -> bool:
    """Whether evaluating ``node`` could bind a name (a walrus) or run code (a call)."""
    return any(isinstance(n, ast.NamedExpr | ast.Call) for n in ast.walk(node))


def _is_dataclass_field(
    node: ast.ClassDef, module: str, overlay: dict[str, str], attr: str
) -> bool:
    """Whether ``attr`` on an instance of this class can only be data.

    Only a plain ``@dataclass`` qualifies: no bases, no other decorator, no dunder methods,
    and a body of only a docstring, ``pass``, assignments to plain names with data values, and
    defs decorated at most by ``property``/``staticmethod``/``classmethod`` with no call or
    walrus in their signature. The field must be annotated (not ``ClassVar``), not shadowed by
    a method or an assignment, with a data default if any. Constructor arguments are walked
    where the instance is built.
    """
    if node.bases or node.keywords or not node.decorator_list:
        return False
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        func = call.func if call else decorator
        if not _is_stdlib_name(func, module, overlay, ("dataclasses", "dataclass")):
            return False
        if call and (
            call.args or not all(_is_data(k.value, module, overlay) for k in call.keywords)
        ):
            return False
    field_found = False
    for index, item in enumerate(node.body):
        # Only these statements may appear in the class body: anything else (a nested class,
        # an import, a for/with/if/try block, a bare expression) can bind a name that shadows a
        # field. Within them, nothing evaluated in the class namespace may bind a name or call
        # anything: every target is a plain name and every value is data.
        if (
            index == 0
            and isinstance(item, ast.Expr)
            and isinstance(item.value, ast.Constant)
            and isinstance(item.value.value, str)
        ) or isinstance(item, ast.Pass):
            continue
        if isinstance(item, ast.Assign):
            if not all(isinstance(target, ast.Name) for target in item.targets):
                return False
            if any(target.id == attr for target in item.targets):
                return False
            if not _is_data(item.value, module, overlay):
                return False
        elif isinstance(item, ast.AnnAssign):
            if not isinstance(item.target, ast.Name) or _binds_or_calls(item.annotation):
                return False
            if item.value is not None and not (
                _is_data(item.value, module, overlay)
                or _is_field_default(item.value, module, overlay)
            ):
                return False
            if item.target.id == attr:
                if any(
                    getattr(n, "id", getattr(n, "attr", None)) == "ClassVar"
                    for n in ast.walk(item.annotation)
                ):
                    return False
                field_found = True
        elif isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            if item.name == attr or (item.name.startswith("__") and item.name.endswith("__")):
                return False  # a dunder (__init__, __post_init__, __new__, ...) can set the field
            for decorator in item.decorator_list:
                if not (
                    isinstance(decorator, ast.Name)
                    and decorator.id in _METHOD_DECORATORS
                    and _binding(module, decorator.id, overlay) is None
                ):
                    return False
            if _binds_or_calls(item.args) or (item.returns and _binds_or_calls(item.returns)):
                return False
        else:
            return False
    return field_found


def _element_classes(
    iterable: ast.expr, module: str, overlay: dict[str, str], depth: int = 0
) -> list[tuple[ast.ClassDef, str]] | None:
    """The project classes of a constant's items, when every item is built by calling one.

    ``None`` when the iterable is anything else, so attributes of its items are refused.
    """
    if depth > 6:
        return None
    if isinstance(iterable, ast.Name):
        found = _binding(module, iterable.id, overlay)
        if found is not None and found[0] == "value" and found[1] is not None:
            return _element_classes(found[1], found[2], overlay, depth + 1)
        return None
    if not isinstance(iterable, ast.Tuple | ast.List | ast.Set) or not iterable.elts:
        return None
    classes = []
    for item in iterable.elts:
        if not (isinstance(item, ast.Call) and isinstance(item.func, ast.Name)):
            return None
        found = _binding(module, item.func.id, overlay)
        if found is None or found[0] != "class":
            return None
        classes.append((found[1], found[2]))
    return classes


def _is_data(  # noqa: C901 - one case per expression shape, each small
    value: ast.expr | None,
    module: str,
    overlay: dict[str, str],
    local: dict[str, list[tuple[ast.ClassDef, str]] | None] | None = None,
    depth: int = 0,
) -> bool:
    """Whether a constant's value is data all the way down, with nothing callable in it.

    Allowed: literals; tuples, lists, sets and dicts of data; comprehensions over data; names
    bound to data; a dataclass field read off a comprehension's own item, when the item comes
    from a constant built by calling that dataclass (no methods, properties or chains); arithmetic, f-strings and
    subscripts of data; calls to the data builtins or to a project class whose instances are
    not callable, with data arguments. Anything else, including any reference to a function,
    a class, a module or a callable instance, is refused.
    """
    if value is None or depth > 12:
        return False
    local = local or {}

    def walk(node, names=local):
        return _is_data(node, module, overlay, names, depth + 1)

    if isinstance(value, ast.Constant):
        return True
    if isinstance(value, ast.Tuple | ast.List | ast.Set):
        return all(walk(item) for item in value.elts)
    if isinstance(value, ast.Starred):
        return walk(value.value)
    if isinstance(value, ast.Dict):
        return all(k is None or walk(k) for k in value.keys) and all(walk(v) for v in value.values)
    if isinstance(value, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
        names = dict(local)
        for generator in value.generators:
            if not walk(generator.iter, dict(names)):
                return False
            if isinstance(generator.target, ast.Name):
                classes = _element_classes(generator.iter, module, overlay)
                names[generator.target.id] = classes
            else:
                for n in ast.walk(generator.target):
                    if isinstance(n, ast.Name):
                        names[n.id] = None
            if not all(walk(test, dict(names)) for test in generator.ifs):
                return False
        parts = [value.key, value.value] if isinstance(value, ast.DictComp) else [value.elt]
        return all(walk(part, dict(names)) for part in parts)
    if isinstance(value, ast.Name):
        if value.id in local:
            return True
        found = _binding(module, value.id, overlay)
        if found is not None and found[0] == "value":
            return _is_data(found[1], found[2], overlay, None, depth + 1)
        return False
    if isinstance(value, ast.Attribute):
        base = value.value
        if not (isinstance(base, ast.Name) and local.get(base.id)):
            return False  # a chain, a module or class attribute, or an item of unknown type
        return all(
            _is_dataclass_field(node, where, overlay, value.attr) for node, where in local[base.id]
        )
    if isinstance(value, ast.BinOp):
        return walk(value.left) and walk(value.right)
    if isinstance(value, ast.UnaryOp):
        return walk(value.operand)
    if isinstance(value, ast.BoolOp):
        return all(walk(item) for item in value.values)
    if isinstance(value, ast.Compare):
        return walk(value.left) and all(walk(item) for item in value.comparators)
    if isinstance(value, ast.JoinedStr):
        return all(walk(item) for item in value.values)
    if isinstance(value, ast.FormattedValue):
        return walk(value.value)
    if isinstance(value, ast.Subscript):
        return walk(value.value) and walk(value.slice)
    if isinstance(value, ast.Call):
        if not all(walk(arg) for arg in value.args):
            return False
        if not all(walk(keyword.value) for keyword in value.keywords):
            return False
        func = value.func
        if not isinstance(func, ast.Name) or func.id in local:
            return False
        found = _binding(module, func.id, overlay)
        if found is None:
            return func.id in _DATA_CONSTRUCTORS
        if found[0] == "class":
            return not _class_is_callable(found[1], found[2], overlay)
        return False
    return False


def _allowed_export(module: str, name: str, overlay: dict[str, str]) -> bool:
    """Whether ``module.name`` is a class, or an ALL_CAPS constant whose value is data.

    Anything else (a function, an alias of one, a module, a callable instance, a container
    holding a function, a name that cannot be resolved) is refused: the rule is an allow-list,
    so a new way to pass behaviour fails.

    An exported instance of a non-callable project class passes even when the class has
    methods. That is deliberate: it carries no more power than exporting the class itself,
    which the rule allows.
    """
    found = _binding(module, name, overlay)
    if found is None:
        return False
    if found[0] == "class":
        return True
    if found[0] == "value":
        return _is_constant_name(name) and _is_data(found[1], found[2], overlay)
    return False


def _port_offenders(
    module: str, text: str, overlay: dict[str, str] | None = None, *, is_package: bool = False
) -> list[str]:
    """What a port module imports from the project that is not a class or a constant."""
    overlay = overlay or {}
    package = module if is_package else module.rpartition(".")[0]
    offenders: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            offenders.extend(
                f"{module}: import {alias.name}"
                for alias in node.names
                if alias.name.startswith("forward_nautobot")
            )
        elif isinstance(node, ast.ImportFrom):
            target = _resolve_from(package, node)
            if not target.startswith("forward_nautobot") or target.startswith(PORT_PACKAGES):
                continue
            for alias in node.names:
                if _is_project_module(f"{target}.{alias.name}", overlay):
                    offenders.append(f"{module}: module {target}.{alias.name}")
                elif not _allowed_export(target, alias.name, overlay):
                    offenders.append(f"{module}: {target}.{alias.name}")
    return offenders


def test_ports_re_export_only_classes_and_constants():
    # ADR-2611230745 decision 4: a port is a contract, not a barrel. It re-exports only types,
    # exceptions and constants; behaviour reaches adapters by injection or through use cases.
    # A function, a module or an alias re-exported here would clear a boundary violation
    # without changing a dependency.
    offenders = []
    for port in _source_files():
        module = _module_name(port)
        if module.startswith(PORT_PACKAGES):
            offenders.extend(
                _port_offenders(
                    module,
                    port.read_text(encoding="utf-8"),
                    is_package=port.name == "__init__.py",
                )
            )
    assert offenders == [], "ports re-export behaviour: " + "; ".join(offenders)


_FIXTURE_PORT = "forward_nautobot.integrations.forward.ports.fixture"
_FIXTURE_DOMAIN = {
    "forward_nautobot.integrations.forward.fixture_domain": (
        "import functools\n"
        "from .delete_policy import evaluate_adapter_deletes\n"
        "govern = evaluate_adapter_deletes\n"
        "PARTIAL = functools.partial(evaluate_adapter_deletes, max_fraction=0.5)\n"
        "GOVERN = evaluate_adapter_deletes\n"
        "class _Gov:\n"
        "    def __call__(self, *args, **kwargs):\n"
        "        return evaluate_adapter_deletes(*args, **kwargs)\n"
        "class _CallableChild(_Gov):\n"
        "    pass\n"
        "GOV = _Gov()\n"
        "CHILD = _CallableChild()\n"
        "GOVERNS = (evaluate_adapter_deletes,)\n"
        "GOVERNS_BY_NAME = {'delete': evaluate_adapter_deletes}\n"
        "GOVERNS_IN_TUPLE = tuple([evaluate_adapter_deletes])\n"
        "CLASSES = (_Gov,)\n"
        "_hidden = (evaluate_adapter_deletes,)\n"
        "INDIRECT = tuple(_hidden)\n"
        "REBOUND = 1\n"
        "REBOUND = evaluate_adapter_deletes\n"
        "if True:\n"
        "    BLOCK = 1\n"
        "LIMIT = 3\n"
        "NAMES = ('a', 'b')\n"
        "class Shape:\n"
        "    pass\n"
        "SHAPES = (Shape(), Shape())\n"
        "SLUGS = frozenset(name for name in NAMES)\n"
        "PATHS = tuple(f'/q/{name}' for name in NAMES)\n"
        "from dataclasses import dataclass, field\n"
        "@dataclass(frozen=True)\n"
        "class Row:\n"
        "    slug: str\n"
        "    tags: dict = field(default_factory=dict)\n"
        "    def label(self):\n"
        "        return self.slug\n"
        "    @property\n"
        "    def title(self):\n"
        "        return self.slug\n"
        "ROWS = (Row(slug='a'), Row(slug='b'))\n"
        "ROW_SLUGS = tuple(row.slug for row in ROWS)\n"
        "ROW_TAGS = tuple(row.tags for row in ROWS)\n"
        "ROW_LOOKUP = {row.slug: row for row in ROWS}\n"
        "class _Plain:\n"
        "    def run(self):\n"
        "        return 1\n"
        "BOUND = tuple(m.run for m in (_Plain(),))\n"
        "ROW_LABELS = tuple(row.label for row in ROWS)\n"
        "ROW_TITLES = tuple(row.title for row in ROWS)\n"
        "UPPERS = tuple(name.upper for name in NAMES)\n"
        "CHAINED = tuple(row.slug.upper for row in ROWS)\n"
        "@dataclass\n"
        "class Hook:\n"
        "    run: object = evaluate_adapter_deletes\n"
        "HOOKS = (Hook(),)\n"
        "HOOK_RUNS = tuple(h.run for h in HOOKS)\n"
        "@dataclass\n"
        "class Lazy:\n"
        "    slug: str\n"
        "    def __getattr__(self, name):\n"
        "        return evaluate_adapter_deletes\n"
        "LAZY_SLUGS = tuple(item.slug for item in (Lazy(slug='a'),))\n"
        "UNTYPED = tuple(item.slug for item in [x for x in ROWS])\n"
        "@dataclass\n"
        "class PostInit:\n"
        "    slug: str\n"
        "    def __post_init__(self):\n"
        "        object.__setattr__(self, 'slug', evaluate_adapter_deletes)\n"
        "POST_INIT_SLUGS = tuple(item.slug for item in (PostInit(slug='a'),))\n"
        "@dataclass\n"
        "class OwnInit:\n"
        "    slug: str\n"
        "    def __init__(self):\n"
        "        self.slug = evaluate_adapter_deletes\n"
        "OWN_INIT_SLUGS = tuple(item.slug for item in (OwnInit(),))\n"
        "@dataclass\n"
        "class NestedClass:\n"
        "    slug: str\n"
        "    class slug:\n"
        "        pass\n"
        "NESTED_SLUGS = tuple(item.slug for item in (NestedClass(),))\n"
        "@dataclass\n"
        "class BodyImport:\n"
        "    slug: str\n"
        "    from .delete_policy import evaluate_adapter_deletes as slug\n"
        "IMPORTED_SLUGS = tuple(item.slug for item in (BodyImport(),))\n"
        "@dataclass\n"
        "class BlockDef:\n"
        "    slug: str\n"
        "    if True:\n"
        "        def slug(self):\n"
        "            return 1\n"
        "BLOCK_SLUGS = tuple(item.slug for item in (BlockDef(),))\n"
        "@dataclass\n"
        "class TupleTarget:\n"
        "    slug: str\n"
        "    slug, other = evaluate_adapter_deletes, 1\n"
        "TUPLE_TARGET_SLUGS = tuple(item.slug for item in (TupleTarget(slug='a'),))\n"
        "@dataclass\n"
        "class ListTarget:\n"
        "    slug: str\n"
        "    [slug] = [evaluate_adapter_deletes]\n"
        "LIST_TARGET_SLUGS = tuple(item.slug for item in (ListTarget(slug='a'),))\n"
        "@dataclass\n"
        "class WalrusValue:\n"
        "    slug: str\n"
        "    other = (slug := evaluate_adapter_deletes)\n"
        "WALRUS_SLUGS = tuple(item.slug for item in (WalrusValue(slug='a'),))\n"
        "@dataclass\n"
        "class WalrusAnnValue:\n"
        "    slug: str\n"
        "    other: object = (slug := evaluate_adapter_deletes)\n"
        "WALRUS_ANN_VALUE_SLUGS = tuple(item.slug for item in (WalrusAnnValue(slug='a'),))\n"
        "@dataclass\n"
        "class WalrusAnnotation:\n"
        "    slug: str\n"
        "    other: (slug := evaluate_adapter_deletes) = 1\n"
        "WALRUS_ANNOTATION_SLUGS = tuple(item.slug for item in (WalrusAnnotation(slug='a'),))\n"
        "@dataclass\n"
        "class WalrusDefault:\n"
        "    slug: str\n"
        "    def method(self, x=(slug := evaluate_adapter_deletes)):\n"
        "        return x\n"
        "WALRUS_DEFAULT_SLUGS = tuple(item.slug for item in (WalrusDefault(slug='a'),))\n"
        "@dataclass\n"
        "class WalrusDecorator:\n"
        "    slug: str\n"
        "    @(slug := evaluate_adapter_deletes)\n"
        "    def method(self):\n"
        "        return 1\n"
        "WALRUS_DECORATOR_SLUGS = tuple(item.slug for item in (WalrusDecorator(slug='a'),))\n"
        "@dataclass\n"
        "class LocalsWrite:\n"
        "    slug: str\n"
        "    locals()['slug'] = evaluate_adapter_deletes\n"
        "LOCALS_SLUGS = tuple(item.slug for item in (LocalsWrite(slug='a'),))\n"
    )
}


# Each of these hands domain behaviour to whoever imports the port; each must be refused.
# One test per shape, so each is seen to fail on its own when the rule is loosened.
_BYPASSES = [
    "from ..delete_policy import evaluate_adapter_deletes\n",
    "from .. import delete_policy\n",
    "import forward_nautobot.integrations.forward.delete_policy as dp\n",
    "import forward_nautobot.integrations.forward.delete_policy\n",
    "from ..fixture_domain import govern\n",
    "from ..fixture_domain import GOVERN\n",
    "from ..fixture_domain import PARTIAL\n",
    "from ..fixture_domain import evaluate_adapter_deletes\n",
    "from ..fixture_domain import missing_name\n",
    "from ..fixture_domain import GOV\n",
    "from ..fixture_domain import CHILD\n",
    "from ..fixture_domain import GOVERNS\n",
    "from ..fixture_domain import GOVERNS_BY_NAME\n",
    "from ..fixture_domain import GOVERNS_IN_TUPLE\n",
    "from ..fixture_domain import CLASSES\n",
    "from ..fixture_domain import INDIRECT\n",
    "from ..fixture_domain import REBOUND\n",
    "from ..fixture_domain import BLOCK\n",
    "from ..fixture_domain import BOUND\n",
    "from ..fixture_domain import ROW_LABELS\n",
    "from ..fixture_domain import ROW_TITLES\n",
    "from ..fixture_domain import UPPERS\n",
    "from ..fixture_domain import CHAINED\n",
    "from ..fixture_domain import HOOK_RUNS\n",
    "from ..fixture_domain import LAZY_SLUGS\n",
    "from ..fixture_domain import UNTYPED\n",
    "from ..fixture_domain import POST_INIT_SLUGS\n",
    "from ..fixture_domain import OWN_INIT_SLUGS\n",
    "from ..fixture_domain import NESTED_SLUGS\n",
    "from ..fixture_domain import IMPORTED_SLUGS\n",
    "from ..fixture_domain import BLOCK_SLUGS\n",
    "from ..fixture_domain import TUPLE_TARGET_SLUGS\n",
    "from ..fixture_domain import LIST_TARGET_SLUGS\n",
    "from ..fixture_domain import WALRUS_SLUGS\n",
    "from ..fixture_domain import WALRUS_ANN_VALUE_SLUGS\n",
    "from ..fixture_domain import WALRUS_ANNOTATION_SLUGS\n",
    "from ..fixture_domain import WALRUS_DEFAULT_SLUGS\n",
    "from ..fixture_domain import WALRUS_DECORATOR_SLUGS\n",
    "from ..fixture_domain import LOCALS_SLUGS\n",
]


@pytest.mark.parametrize("source", _BYPASSES, ids=lambda source: source.strip())
def test_the_port_rule_refuses_every_way_to_pass_behaviour(source):
    assert _port_offenders(_FIXTURE_PORT, source, _FIXTURE_DOMAIN), source


def test_the_port_rule_allows_classes_and_constants():
    allowed = (
        "from ..delete_policy import DeleteControls\n"
        "from ..registry import CORE_MODEL_MAPPINGS, CORE_MODEL_SLUGS\n"
        "from ..fixture_domain import LIMIT, NAMES, PATHS, SHAPES, SLUGS, Shape\n"
        "from ..fixture_domain import ROW_LOOKUP, ROW_SLUGS, ROW_TAGS, ROWS\n"
        "from typing import Protocol\n"
    )
    assert _port_offenders(_FIXTURE_PORT, allowed, _FIXTURE_DOMAIN) == []


def test_a_package_port_resolves_relative_imports_inside_itself():
    # In ``ports/__init__.py`` a ``from .sync import ...`` names ``ports.sync``, not
    # ``forward.sync``. Importing a port module's class is a port-to-port import, allowed.
    package_port = "forward_nautobot.integrations.forward.ports"
    assert _port_offenders(package_port, "from .sync import SyncPolicies\n", is_package=True) == []
    assert _port_offenders(
        package_port, "from ..delete_policy import allowed_models\n", is_package=True
    )


def test_the_composition_root_never_imports_a_job_module_navigation_or_a_package_init():
    root = PACKAGE / "composition_root.py"
    forbidden = []
    for target, names in _imports(root):
        candidates = [target] + [f"{target}.{name}" for name in names]
        for candidate in candidates:
            leaf = candidate.rpartition(".")[2]
            if (
                leaf in {"jobs", "navigation"}
                or candidate in FACADES
                and candidate == target
                and not names
            ):
                forbidden.append(candidate)
        if target in FACADES and any(not _is_submodule(target, n) for n in names):
            forbidden.append(f"{target} (facade)")
    assert forbidden == [], "the composition root would cycle or load before Django: " + ", ".join(
        forbidden
    )
