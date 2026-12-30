"""Poetry's build backend, plus the commit a distribution was built from.

With SOURCE_COMMIT set, the build writes it to forward_nautobot/_build.json, which
pyproject.toml lists under ``include``, and takes the file out of the tree afterwards.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

from poetry.core.masonry import api

get_requires_for_build_wheel = api.get_requires_for_build_wheel
get_requires_for_build_sdist = api.get_requires_for_build_sdist
get_requires_for_build_editable = api.get_requires_for_build_editable
prepare_metadata_for_build_wheel = api.prepare_metadata_for_build_wheel
prepare_metadata_for_build_editable = api.prepare_metadata_for_build_editable
build_editable = api.build_editable

_COMMIT_FILE = Path("forward_nautobot/_build.json")


@contextlib.contextmanager
def _commit_file():
    commit = os.environ.get("SOURCE_COMMIT", "")
    if not commit:
        # An unpacked sdist keeps the file its own build wrote.
        yield
        return
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("SOURCE_COMMIT must be 40 lowercase hex characters")
    _COMMIT_FILE.write_text(json.dumps({"commit": commit}) + "\n", encoding="utf-8")
    try:
        yield
    finally:
        _COMMIT_FILE.unlink()


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    with _commit_file():
        return api.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None):
    with _commit_file():
        return api.build_sdist(sdist_directory, config_settings)
