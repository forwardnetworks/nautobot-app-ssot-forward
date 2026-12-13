"""Import rules for the ports-and-adapters layout (ARCHITECTURE.md, Ports and Adapters).

Static layer checks see edges between modules, but not three things this layout depends on:
an import of the composition root from the wrong layer, an import that reaches an adapter
through a package facade (an ``__init__`` re-export), and a port that re-exports a name nobody
uses. These tests hold those closed.
"""

from __future__ import annotations

import ast
from pathlib import Path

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
