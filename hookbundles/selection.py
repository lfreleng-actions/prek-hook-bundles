# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Pick the blobs a lint job needs from a bundle's index.

A job running two hooks needs two environments, their toolchains and
their clones, not the whole bundle. The choice is made by comparing
the requirement each hook in the job's configuration states with the
requirement each bundled environment was built for, using the same key
the planner used, so "the same environment" means one thing in both
places.

A hook the bundle has nothing for is not an error. prek builds that
environment on the runner, exactly as it does without a bundle.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hookbundles import entries, plan, values
from hookbundles.archive import TOOL_BUCKETS

if TYPE_CHECKING:
    from collections.abc import Collection


@dataclass(frozen=True)
class Selection:
    """The blobs to install, and how far they cover what was asked.

    wanted counts the hooks that need an environment, missing names
    those the bundle has none for, and environments counts the distinct
    environments chosen, which several hooks may share.
    """

    blobs: tuple[str, ...]
    environments: int
    wanted: int
    missing: tuple[str, ...]


def _entries(index: dict[str, object], key: str) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for item in values.sequence(index.get(key)) or []:
        entry = values.mapping(item)
        if entry is not None:
            found.append(entry)
    return found


def _blob(entry: dict[str, object]) -> str:
    return values.string(entry.get("blob")) or ""


def _serves(entry: dict[str, object], hook: str) -> bool:
    """Whether an environment is the one a hook of this id would use.

    Two hooks of one repository can take different languages or
    dependencies from its manifest while a configuration says the same
    of both, so an environment built for a remote unit lists the hook
    ids it serves. A null list is a local hook's environment, which the
    requirement alone identifies.
    """
    served = entry.get("hooks")
    return served is None or hook in (values.strings(served) or ())


def _git_root(directory: Path) -> Path | None:
    """Return the nearest directory at or above this one holding a .git."""
    for candidate in (directory, *directory.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _roots(root: Path) -> tuple[Path, ...]:
    """Return the directories prek may resolve a local entry against.

    prek resolves it against the configuration's directory when it
    finds the configuration itself, and against the Git root of the
    directory it runs in when it is given one with --config. Which a
    job does is not known here, so all count: the directory holding the
    configuration, the Git root above it, and the Git root above the
    working directory, for a configuration kept outside the checkout.
    """
    here = root.absolute()
    found = (here, _git_root(here), _git_root(Path.cwd()))
    return tuple(dict.fromkeys(path for path in found if path is not None))


def _may_declare(
    key: plan.Key, hook: dict[str, object], roots: tuple[Path, ...]
) -> bool:
    """Whether one hook declaration's entry script may declare its environment.

    prek reads PEP 723 metadata from the entry it runs. A local hook's
    script is in the checkout, and is read here, under each directory
    prek may resolve it against, when the declaration asks for Python
    with no dependencies. A remote hook's script is in its clone, which
    a lint job has not got before it installs, so a declaration naming
    its own entry may.
    """
    if key[0] == "local":
        return key[2:] == ("python", ()) and any(
            entries.declares(hook.get("entry"), root) for root in roots
        )
    return "entry" in hook


def _reads_script(entry: dict[str, object]) -> bool:
    """Whether prek reads an entry script for a hook this environment serves.

    It does for a Python hook with no dependencies, and for no other.
    """
    dependencies = values.strings(entry.get("dependencies"))
    return entry.get("language") == "python" and not dependencies


def select(
    index: dict[str, object],
    config: object,
    hooks: Collection[str] | None = None,
    root: Path | None = None,
) -> Selection:
    """Choose the blobs that serve a configuration.

    hooks, when given, limits the choice to those hook ids, for a job
    that runs part of the configuration. root is the directory holding
    the configuration, by default the working directory; a local hook's
    entry script is looked for there and at the Git roots above it and
    above the working directory.
    """
    found, _ = plan.declarations(config)
    roots = _roots(root or Path())
    # Whether each declaration behind a request may declare its own
    # environment. Declarations of one id and requirement collapse into
    # one request, and one that may not keeps the environment for it.
    behind: dict[tuple[plan.Key, str], list[bool]] = {}
    for key, name, hook in found:
        if hooks is None or name in hooks:
            behind.setdefault((key, name), []).append(_may_declare(key, hook, roots))
    environments = _entries(index, "environments")
    tools = values.mapping(index.get("tools")) or {}

    chosen: dict[str, None] = {}
    buckets: set[str] = set()
    remote: set[tuple[object, object]] = set()
    missing: list[str] = []
    for key, name in sorted(behind):
        wanted = plan.key_json(key)
        matches = [
            entry
            for entry in environments
            if entry.get("requested") == wanted and _serves(entry, name)
        ]
        if all(behind[key, name]):
            matches = [entry for entry in matches if not _reads_script(entry)]
        if not matches:
            label = key[0] if key[0] != "local" else f"local {key[2]}"
            missing.append(" ".join((label, *key[3], f"({name})")))
        elif key[0] != "local":
            # A clone is worth fetching for a hook with an environment
            # to go with it, and for no other.
            remote.add((key[0], key[1]))
        for entry in matches:
            chosen[_blob(entry)] = None
            language = values.string(entry.get("language")) or ""
            buckets.add(TOOL_BUCKETS.get(language, ""))
    clones = [
        _blob(entry)
        for entry in _entries(index, "clones")
        if (entry.get("repo"), entry.get("rev")) in remote
    ]
    toolchains = [
        _blob(tool)
        for bucket in sorted(buckets)
        if (tool := values.mapping(tools.get(bucket))) is not None
    ]
    blobs = [name for name in (*toolchains, *clones, *chosen) if name]
    return Selection(
        blobs=tuple(dict.fromkeys(blobs)),
        environments=len(chosen),
        wanted=len(behind),
        missing=tuple(missing),
    )


def _all_entries(index: dict[str, object]) -> list[dict[str, object]]:
    tools = values.mapping(index.get("tools")) or {}
    return [
        *(tool for item in tools.values() if (tool := values.mapping(item))),
        *_entries(index, "clones"),
        *_entries(index, "environments"),
    ]


def everything(index: dict[str, object]) -> tuple[str, ...]:
    """Return every blob the index names."""
    names = (_blob(entry) for entry in _all_entries(index))
    return tuple(dict.fromkeys(name for name in names if name))


def sizes(index: dict[str, object]) -> dict[str, int]:
    """Return the download size the index records for each blob."""
    return {
        _blob(entry): values.integer(entry.get("size")) or 0
        for entry in _all_entries(index)
    }
