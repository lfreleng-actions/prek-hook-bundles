# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Find the entry scripts that may declare a hook's environment.

prek reads PEP 723 inline script metadata from a Python hook's entry
script when the hook has no additional dependencies, and takes the
dependencies and Python version it declares over everything else. Two
hooks that look alike in a manifest or a configuration can then need
different environments. The builder must not put such a hook in a
sibling's container, and a lint job must not count the seed as its
environment.

Neither side runs anything to find out. Each reads the entry's first
word as a path, as prek does, and the file there, and whatever this
cannot be certain of counts as a script that may declare one.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

# The opening line of a PEP 723 inline script metadata block. This
# matches any line prek would take as the opening, and some it would
# not.
INLINE_METADATA = re.compile(rb"(?:^|\r)# /// script(?:\r|$)", re.MULTILINE)

# A script larger than this is not read, and counts as one that may
# carry metadata.
MAX_SCRIPT_BYTES = 1024 * 1024

# The characters every shell-style splitter separates words with, and a
# first word they all read the same way: plain path characters only,
# with no quote, escape, expansion or comment character among them.
_SEPARATORS = " \t\n"
_PLAIN_WORD = re.compile(r"[ \t\n]*([A-Za-z0-9._+@%,=:/-]+)(?:[ \t\n]|\Z)")


def entry_parts(entry: object) -> tuple[str, ...] | None:
    """Return the path an entry's first word names, as its components.

    prek reads a Python hook's entry script from that path, relative to
    the hook's repository or configuration. The result is empty for an
    entry with no word, and None for a word this cannot place there
    with certainty.
    """
    if entry is None:
        return ()
    if not isinstance(entry, str):
        return None
    if not entry.strip(_SEPARATORS):
        return ()
    # Shell-style splitters disagree on quotes, escapes and the like, so
    # a word of plain characters is the one kind this is sure prek
    # reads the same way.
    match = _PLAIN_WORD.match(entry)
    if match is None or match.group(1).startswith("/"):
        return None
    # No normalising: a name before '..' may be a symbolic link, and the
    # path prek opens then goes wherever that link points.
    components = match.group(1).split("/")
    if ".." in components:
        return None
    parts = tuple(part for part in components if part not in ("", "."))
    return parts or None


def inline_entry(entry: object, scripts: set[str]) -> bool:
    """Whether a hook's entry script in a clone may carry metadata.

    scripts holds the clone's files that may, and its symbolic links,
    whose targets a clone archive does not resolve. An entry this
    cannot place counts as one that may: the error is then a hook
    built on the runner.
    """
    parts = entry_parts(entry)
    if parts is None:
        return True
    # A symbolic link on the way is in scripts too, so check each prefix.
    return any("/".join(parts[: end + 1]) in scripts for end in range(len(parts)))


def declares(entry: object, root: Path) -> bool:
    """Whether an entry script under root on this machine may carry metadata.

    This is the lint job's own checkout, so a symbolic link is followed
    as prek follows it. A word this cannot place, or a script it cannot
    read, counts as one that may; a path with no file there does not,
    since prek then reads no metadata either.
    """
    parts = entry_parts(entry)
    if parts is None:
        return True
    if not parts:
        return False
    path = root.joinpath(*parts)
    try:
        if not path.is_file():
            return False
        if path.stat().st_size > MAX_SCRIPT_BYTES:
            return True
        return INLINE_METADATA.search(path.read_bytes()) is not None
    except OSError:
        return True
