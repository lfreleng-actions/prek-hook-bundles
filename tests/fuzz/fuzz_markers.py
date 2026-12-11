# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz the environment-marker contract documented in hookbundles.markers."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hookbundles.archive import Rejected  # noqa: E402
from hookbundles.markers import Group, parse_marker  # noqa: E402

_NAME = "python-" + "a" * 20
_MAX_MARKER_BYTES = 64 * 1024
SEEDS = (
    b"{}",
    b"[]",
    b"not-json",
    b'{"language":"python"}',
    b"[" * _MAX_MARKER_BYTES,
    b" " * _MAX_MARKER_BYTES,
)


def assert_marker_contract(result: object) -> None:
    """A parsed marker is a mapping with string keys."""
    if not isinstance(result, dict):
        raise AssertionError("a parsed marker is not a mapping")
    marker = cast("dict[object, object]", result)
    if any(not isinstance(key, str) for key in marker):
        raise AssertionError("a parsed marker has a non-string key")


def test_one_input(data: bytes) -> None:
    """Parse a marker or reject it through the documented Rejected error."""
    group = Group(root="hooks", name=_NAME, marker=data)
    try:
        result = parse_marker(group)
    except Rejected:
        return
    assert_marker_contract(result)


def _start_fuzzing() -> None:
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
    _start_fuzzing()
