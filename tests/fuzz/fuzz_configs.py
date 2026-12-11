# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz the hook-configuration contract documented in hookbundles.plan."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hookbundles.plan import declarations, load_yaml  # noqa: E402

_MAX_CONFIG_BYTES = 512 * 1024
_SEEDED = frozenset({"python", "node", "golang", "pygrep"})
LOCAL_SEED = b"""repos:
  - repo: local
    hooks:
      - id: local-tool
        language: python
        additional_dependencies:
          - setuptools>=70
"""
REMOTE_SEED = b"""repos:
  - repo: https://example.invalid/hooks
    rev: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
    hooks:
      - id: remote-tool
        language: python
        additional_dependencies:
          - click>=8
"""
SEEDS = (
    b"repos: []",
    b"repos: &a [*a]",
    b"repos: [",
    b"[" * 5000,
    b" " * (_MAX_CONFIG_BYTES - len(b"repos: []")) + b"repos: []",
    b" " * (_MAX_CONFIG_BYTES + 1),
    LOCAL_SEED,
    REMOTE_SEED,
)


def _is_commit(revision: str) -> bool:
    """Check the documented full-commit shape without plan's regex."""
    return len(revision) in (40, 64) and all(
        character in "0123456789abcdef" for character in revision
    )


def assert_config_contract(result: object) -> None:
    """Every returned key describes a buildable local or pinned remote hook."""
    if not isinstance(result, tuple):
        raise AssertionError("declarations did not return requirements and notes")
    parsed = cast("tuple[object, ...]", result)
    if len(parsed) != 2:
        raise AssertionError("declarations did not return requirements and notes")
    found, notes = parsed
    if not isinstance(found, list) or not isinstance(notes, list):
        raise AssertionError("declarations returned values of the wrong type")
    if any(not isinstance(note, str) for note in cast("list[object]", notes)):
        raise AssertionError("a configuration note is not text")
    for declaration in cast("list[object]", found):
        if not isinstance(declaration, tuple):
            raise AssertionError("a declaration has the wrong shape")
        row = cast("tuple[object, ...]", declaration)
        if len(row) != 3:
            raise AssertionError("a declaration has the wrong shape")
        key, hook, _ = row
        if not isinstance(hook, str):
            raise AssertionError("a hook id is not text")
        if not isinstance(key, tuple):
            raise AssertionError("a requirement key has the wrong shape")
        key_fields = cast("tuple[object, ...]", key)
        if len(key_fields) != 4:
            raise AssertionError("a requirement key has the wrong shape")
        repository, revision, language, dependencies = key_fields
        if not all(
            isinstance(value, str) for value in (repository, revision, language)
        ):
            raise AssertionError("a requirement key contains non-text fields")
        if not isinstance(dependencies, tuple) or any(
            not isinstance(dependency, str)
            for dependency in cast("tuple[object, ...]", dependencies)
        ):
            raise AssertionError("dependencies are not a tuple of strings")
        if repository == "local":
            if revision != "" or language not in _SEEDED:
                raise AssertionError("a local requirement is not buildable")
        elif not isinstance(repository, str) or not isinstance(revision, str):
            raise AssertionError("a remote requirement has non-text identity")
        elif not repository.startswith("https://") or not _is_commit(revision):
            raise AssertionError("a remote requirement is not pinned HTTPS")


def test_one_input(data: bytes) -> None:
    """Load YAML, then check every object the planner successfully parses."""
    text = data.decode("utf-8", "surrogateescape")
    try:
        config = load_yaml(text)
    except Exception:  # noqa: BLE001 - parser exceptions reject this input
        return
    assert_config_contract(declarations(config))


def main() -> None:
    _ = load_yaml("null")
    import atheris  # type: ignore[import-not-found, unused-ignore]  # pyright: ignore[reportMissingModuleSource]

    atheris.instrument_all()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    with tempfile.TemporaryDirectory() as seed_directory:
        for index, seed in enumerate(SEEDS):
            _ = Path(seed_directory, f"seed-{index}").write_bytes(seed)
        arguments = sys.argv[:]
        if not any(Path(argument).is_file() for argument in arguments[1:]):
            arguments.append(seed_directory)
        _ = atheris.Setup(arguments, test_one_input)
        _ = atheris.Fuzz()


if __name__ == "__main__":
    main()
