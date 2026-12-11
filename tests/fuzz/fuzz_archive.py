# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz the archive member rules documented in hookbundles.archive."""

from __future__ import annotations

import posixpath
import sys
import tarfile
import tempfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hookbundles.archive import (  # noqa: E402
    Layout,
    Rejected,
    check_member,
    clean_name,
    group_of,
    reach,
    sanitised,
)

_HOME = "/home/u/.cache/prek"
_ENV = "python-" + "a" * 20
_GROUP = ("hooks", _ENV)
_ROOT = f"hooks/{_ENV}"
_TYPES = (
    tarfile.REGTYPE,
    tarfile.DIRTYPE,
    tarfile.SYMTYPE,
    tarfile.LNKTYPE,
    tarfile.FIFOTYPE,
)


@dataclass(frozen=True)
class Accepted:
    """The parts of a member the archive rules let through."""

    name: str
    kind: bytes
    linkname: str
    mode: int
    mtime: int | float = 0


_SUPPORTED_MAX_MTIME = 2**33


def _record(
    name: bytes,
    target: bytes = b"",
    kind: bytes = b"0",
    mtime: bytes = b"1",
    mode: bytes = b"644",
) -> bytes:
    return b"\0".join((name, target, kind, mtime, mode))


SEEDS = (
    _record(f"{_ROOT}/bin/tool".encode()),
    _record(f"./{_ROOT}/bin/trimmed/".encode()),
    _record(
        f"{_ROOT}/bin/python".encode(),
        f"{_HOME}/tools/python/cpython-3.13/bin/python".encode(),
        b"2",
    ),
    _record(b"hooks/" + _ENV.encode() + b"/../escape"),
    _record(f"{_ROOT}/".encode() + b"n" * 300),
    _record(f"{_ROOT}/bin/escape".encode(), b"bin/../outside", b"2"),
    _record(f"{_ROOT}/bin/escape".encode(), b"../../../../outside", b"2"),
    _record(f"{_ROOT}/bin/setuid".encode(), kind=b"0", mode=b"4777"),
    _record(f"{_ROOT}/bin/future-mtime".encode(), mtime=b"8589934593"),
    b"\0".join(
        (
            _record(f"{_ROOT}/same".encode()),
            _record(f"{_ROOT}/same".encode()),
        )
    ),
    _record(f"{_ROOT}/bin/hard-link".encode(), b"target", b"3"),
    b"\0".join(
        (
            _record(f"{_ROOT}/target".encode(), b"../../tools", b"2"),
            _record(f"{_ROOT}/alias".encode(), b"target", b"2"),
        )
    ),
)


def _number(raw: bytes, width: int, *, base: int = 10, signed: bool = False) -> int:
    """Interpret a bounded numeric field, with arbitrary bytes as a fallback."""
    field = raw[:width]
    digits = b"01234567" if base == 8 else b"0123456789"
    number = field[1:] if signed and field.startswith(b"-") else field
    if number and all(byte in digits for byte in number):
        return int(field, base)
    if not field:
        return 0
    return int.from_bytes(field[:8], "little", signed=signed)


def _members(data: bytes) -> list[tarfile.TarInfo]:
    fields = data.split(b"\0")
    members: list[tarfile.TarInfo] = []
    for offset in range(0, min(len(fields), 80), 5):
        member = tarfile.TarInfo(fields[offset].decode("utf-8", "surrogateescape"))
        raw_kind = fields[offset + 2] if offset + 2 < len(fields) else b""
        if raw_kind[:1].isdigit():
            member.type = _TYPES[(raw_kind[0] - ord("0")) % len(_TYPES)]
        elif raw_kind:
            member.type = _TYPES[raw_kind[0] % len(_TYPES)]
        else:
            member.type = _TYPES[0]
        raw_target = fields[offset + 1] if offset + 1 < len(fields) else b""
        member.linkname = raw_target.decode("utf-8", "surrogateescape")
        raw_mtime = fields[offset + 3] if offset + 3 < len(fields) else b""
        member.mtime = _number(raw_mtime, 20, signed=True)
        raw_mode = fields[offset + 4] if offset + 4 < len(fields) else b""
        member.mode = _number(raw_mode, 8, base=8)
        members.append(member)
    return members


def _independent_target(name: str, target: str) -> str | None:
    """Resolve the documented lexical link form without archive helpers."""
    if not target or "\0" in target:
        return None
    if target.startswith("/"):
        if posixpath.normpath(target) != target or not target.startswith(_HOME + "/"):
            return None
        destination = target[len(_HOME) + 1 :]
    else:
        named = False
        for component in target.split("/"):
            if component == ".." and named:
                return None
            named = named or component not in ("", ".", "..")
        destination = posixpath.normpath(
            posixpath.join(posixpath.dirname(name), target)
        )
    if destination in ("", ".", "..") or destination.startswith(("../", "/")):
        return None
    return destination


def _resolve_tree_path(
    path: str, entries: dict[str, Accepted], base: tuple[str, ...] = ()
) -> str | None:
    """Resolve a store path through prior links, one component at a time."""
    if path.startswith("/"):
        if path == _HOME:
            components: deque[str] = deque()
        elif path.startswith(_HOME + "/"):
            components = deque(path[len(_HOME) + 1 :].split("/"))
        else:
            return path
        resolved: list[str] = []
    else:
        components = deque(path.split("/"))
        resolved = list(base)

    links = 0
    while components:
        component = components.popleft()
        if component in ("", "."):
            continue
        if component == "..":
            if not resolved:
                return "../" + "/".join(components)
            _ = resolved.pop()
            continue
        resolved.append(component)
        entry = entries.get("/".join(resolved))
        if entry is not None and entry.kind == tarfile.SYMTYPE:
            links += 1
            if links > 40:
                return None
            parent = tuple(resolved[:-1])
            target = entry.linkname
            if target.startswith("/"):
                if target == _HOME:
                    resolved = []
                elif target.startswith(_HOME + "/"):
                    resolved = []
                    components.extendleft(reversed(target[len(_HOME) + 1 :].split("/")))
                else:
                    return target
            else:
                resolved = list(parent)
                components.extendleft(reversed(target.split("/")))
    return "/".join(resolved)


def assert_archive_contract(accepted: list[Accepted]) -> None:
    """Check member layout and extraction properties independently."""
    allowed = set(_TYPES[:3])
    prefixes = (f"hooks/{_ENV}", "tools")
    entries: dict[str, Accepted] = {}
    for item in accepted:
        if not item.name or item.name.startswith("/"):
            raise AssertionError("an accepted name is empty or absolute")
        if item.name != posixpath.normpath(item.name):
            raise AssertionError("an accepted name is not canonical")
        if not (item.name == _ROOT or item.name.startswith(_ROOT + "/")):
            raise AssertionError("an accepted name escaped its assigned group")
        if item.kind not in allowed:
            raise AssertionError("an unsupported member type was accepted")
        if not 0 <= item.mtime <= _SUPPORTED_MAX_MTIME:
            raise AssertionError("an accepted member has an unsupported timestamp")
        if item.mode & 0o7000:
            raise AssertionError("privileged permission bits survived sanitising")
        parts = item.name.split("/")
        for index in range(1, len(parts)):
            ancestor = entries.get("/".join(parts[:index]))
            if ancestor is not None and ancestor.kind != tarfile.DIRTYPE:
                raise AssertionError("a member path passes through a non-directory")
        previous = entries.get(item.name)
        if previous is not None and (
            previous.kind != tarfile.DIRTYPE or item.kind != tarfile.DIRTYPE
        ):
            raise AssertionError("a non-directory member name was repeated")
        if item.kind != tarfile.DIRTYPE and any(
            name.startswith(item.name + "/") for name in entries
        ):
            raise AssertionError("a member replaces an existing directory")
        resolved_name = _resolve_tree_path(item.name, entries)
        if resolved_name is not None and resolved_name != item.name:
            raise AssertionError("a member path resolves through a symbolic link")
        if item.kind == tarfile.SYMTYPE:
            destination = _independent_target(item.name, item.linkname)
            if destination is None or not any(
                destination == prefix or destination.startswith(prefix + "/")
                for prefix in prefixes
            ):
                raise AssertionError("an accepted link leaves its reachable paths")
            parent = _resolve_tree_path(posixpath.dirname(item.name), entries)
            if parent is not None:
                destination = _resolve_tree_path(
                    item.linkname, entries, tuple(parent.split("/"))
                )
                if destination is not None and not any(
                    destination == prefix or destination.startswith(prefix + "/")
                    for prefix in prefixes
                ):
                    raise AssertionError(
                        "an accepted link resolves outside its reachable paths"
                    )
        entries[item.name] = item


def test_one_input(data: bytes) -> None:
    """Run install._write's validation sequence on generated members."""
    layout = Layout()
    accepted: list[Accepted] = []
    for member in _members(data):
        try:
            name = clean_name(member.name)
            if group_of(name) != _GROUP:
                raise Rejected("member is outside the assigned group")
            _ = check_member(member, _HOME, reach(*_GROUP))
            layout.add(name, directory=member.isdir())
        except Rejected:
            break
        cleaned = sanitised(member, name)
        accepted.append(
            Accepted(name, member.type, member.linkname, cleaned.mode, cleaned.mtime)
        )
    assert_archive_contract(accepted)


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
