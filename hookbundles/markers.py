# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Decide whether an environment is the one its unit was asked to build.

prek chooses an environment by its marker: the hook repository and
revision, the language, the dependencies and the language version.
Whoever writes a marker therefore decides which hook an environment
serves, and a unit's marker is written inside the container that ran
the unit's install code. So a marker is evidence to be checked, never
a statement to be believed, and this module is the check.

What a marker is held to comes from places a unit could not reach:
the plan, which names the unit; the base stage's clones, whose
manifests say what a hook has when a configuration sets nothing; and
the base stage's own environments, which say which toolchain versions
the bundle carries.

The same manifests decide how a unit is built. Two hooks of one
repository can take different languages or dependencies from its
manifest while configurations say the same of both, so a unit can be
more than one environment. Each is a build of its own, in a container
of its own, and its marker is held to that one environment.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from hookbundles import values
from hookbundles.archive import TOOL_BUCKETS, Rejected
from hookbundles.entries import inline_entry
from hookbundles.plan import default_version, key_json, load_yaml

if TYPE_CHECKING:
    from hookbundles.plan import Unit

# The markers prek writes: in an environment once its install succeeds,
# which it reads to decide which hook the environment serves, and in a
# clone once it is complete.
MARKERS = {"hooks": ".prek-hook.json", "repos": ".prek-repo.json"}

# A hook repository's manifest: what each of its hooks is, and the
# language and dependencies a hook has when a configuration sets none.
MANIFEST = ".pre-commit-hooks.yaml"

# The environment marker layout this code understands (prek's
# INSTALL_INFO_SCHEMA_VERSION). prek ignores an environment whose
# marker carries any other, so a bundle of them would be dead weight.
MARKER_SCHEMA = 1

# prek names an environment '<language>-' plus twenty random characters.
_ENV_DIR = re.compile(r"(python|pygrep|node|golang)-[A-Za-z0-9]{20}")

# What a hook environment is built from: its language, and its
# additional dependencies in order.
Shape = tuple[str, tuple[str, ...]]

# Why a hook of a planned unit gets no build.
VERSION_REASON = (
    "its repository's manifest asks for a language version, which no bundle carries"
)
INLINE_REASON = (
    "its entry script may carry PEP 723 metadata, which gives it an"
    " environment of its own"
)
DUPLICATE_REASON = (
    "its repository's manifest defines it more than once, and prek uses only the first"
)
LANGUAGE_REASON = "its language is not one a bundle carries an environment for"


@dataclass(frozen=True)
class ManifestHook:
    """What a hook repository's manifest says of one hook's environment.

    versioned is whether it asks for a language version, inline
    whether its entry script may carry PEP 723 metadata, and duplicate
    whether the manifest defines its id more than once. Any of them
    leaves the hook an environment no build here can be sure of.
    """

    language: str
    dependencies: tuple[str, ...]
    versioned: bool = False
    inline: bool = False
    duplicate: bool = False


# What each hook repository's manifest says of its hooks, keyed by
# (URL, revision) and then by hook id.
Manifests = dict[tuple[str, str], dict[str, ManifestHook]]


@dataclass
class Group:
    """What one archive holds for one environment, clone or toolchain."""

    root: str
    name: str
    files: int = 0
    size: int = 0
    marker: bytes | None = None
    manifest: bytes | None = None
    problem: str | None = None
    children: set[str] = field(default_factory=set)
    # In a clone, the paths below it of files that may carry PEP 723
    # metadata: those that open a block, those too large to read, and
    # every symbolic link, whose target this does not follow.
    scripts: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Environment:
    """A hook environment accepted into the bundle."""

    group: Group
    language: str
    language_version: str
    dependencies: tuple[str, ...]
    requested: dict[str, object]
    # The hook ids this is the environment of, for a remote unit; None
    # where the requirement alone decides, as for a local hook.
    hooks: tuple[str, ...] | None
    users: int


def parse_marker(group: Group) -> dict[str, object]:
    """Parse a group's marker as a mapping, or raise Rejected."""
    try:
        marker = values.mapping(values.parse(group.marker or b""))
    except (ValueError, RecursionError):
        raise Rejected("marker is not JSON") from None
    if marker is None:
        raise Rejected("marker is not a mapping")
    return marker


def _manifest_hooks(group: Group) -> dict[str, ManifestHook]:
    """Return what a clone's manifest says of each of its hooks.

    prek keeps a manifest's language_version unless a configuration
    overrides it, and builds a separate environment for the version it
    names; it does the same for the dependencies and version a Python
    entry script declares. Such a hook is marked, so it shares no
    container with a sibling whose environment it would differ from. So
    is an id the manifest defines more than once: prek uses the first
    definition, and which one this would read is not worth staking a
    sibling's environment on.
    """
    hooks: dict[str, ManifestHook] = {}
    try:
        manifest = load_yaml((group.manifest or b"").decode())
    except Exception:  # noqa: BLE001 - whatever a YAML parser raises
        return hooks
    items = [values.mapping(item) for item in values.sequence(manifest) or []]
    names = [values.string(hook.get("id")) if hook else None for hook in items]
    if None in names:
        # An item this cannot read as a hook with a string id, which prek
        # may still read as one: a YAML integer, say, that it takes as
        # text. Its id could repeat another's, so nothing here is sure.
        return hooks
    for hook, name in zip(items, names, strict=True):
        if hook is None or name is None:
            continue
        if names.count(name) > 1:
            hooks[name] = ManifestHook("", (), duplicate=True)
            continue
        language = values.string(hook.get("language")) or ""
        raw = hook.get("additional_dependencies")
        dependencies = () if raw is None else values.strings(raw)
        versioned = not default_version(hook.get("language_version"))
        if not name or not (versioned or (language and dependencies is not None)):
            continue
        hooks[name] = ManifestHook(
            language=language,
            dependencies=dependencies or (),
            versioned=versioned,
            inline=inline_entry(hook.get("entry"), group.scripts),
        )
    return hooks


def read_manifests(repos: dict[str, Group]) -> Manifests:
    """Read the manifest of every sound clone the base stage made.

    The base stage cloned these and ran nothing from them, so what a
    manifest says is the hook repository's word at that revision, and
    not something a unit's install code could have changed.
    """
    manifests: Manifests = {}
    for group in repos.values():
        if group.problem is not None or group.marker is None:
            continue
        try:
            marker = parse_marker(group)
        except Rejected:
            continue
        repo = values.string(marker.get("repo"))
        rev = values.string(marker.get("rev"))
        if repo is not None and rev is not None:
            manifests[repo, rev] = _manifest_hooks(group)
    return manifests


@dataclass(frozen=True)
class Build:
    """One environment to build, in a container of its own.

    unit is the planned unit it belongs to, shape the language and
    dependencies the environment has, and hooks the ids of the unit's
    hooks that use it. hooks is None for a local unit, whose one
    environment serves whichever hook asks for exactly that shape.
    """

    unit: Unit
    shape: Shape
    hooks: tuple[str, ...] | None

    @property
    def uid(self) -> str:
        """A stable identifier for the build, safe as a file name."""
        key = [self.unit.uid, self.shape[0], list(self.shape[1])]
        return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]

    @property
    def label(self) -> str:
        """A short description for logs and summaries."""
        if self.hooks is None:
            return self.unit.label
        return f"{self.unit.label} ({' '.join(self.hooks)})"

    def config(self) -> dict[str, object]:
        """Return the configuration that makes prek build this environment.

        It names the hooks that share the environment and no others, so
        the container installs nothing a sibling environment needs.
        """
        if self.hooks is None:
            return self.unit.config()
        return replace(self.unit, hooks=self.hooks).config()


def declined(unit: Unit, manifests: Manifests) -> dict[str, str]:
    """Return the unit's hooks no build may serve, each with the reason.

    A bundle carries one toolchain a language, and builds a hook only
    the environment its manifest describes. A hook the manifest asks a
    language version for, or a Python hook whose entry script may
    declare its own, gets neither, so it builds on the runner, as the
    planner sends a hook whose configuration asks for a version.
    """
    if unit.local:
        return {}
    manifest = manifests.get((unit.repo, unit.rev), {})
    found: dict[str, str] = {}
    for name in sorted(unit.hooks):
        hook = manifest.get(name)
        if hook is None:
            continue
        if hook.duplicate:
            found[name] = DUPLICATE_REASON
        elif hook.versioned:
            found[name] = VERSION_REASON
        elif (unit.language or hook.language) not in TOOL_BUCKETS:
            # No build could be accepted: the assembler takes only the
            # environments of the languages whose toolchains it seeds.
            found[name] = LANGUAGE_REASON
        elif (
            hook.inline
            and (unit.language or hook.language) == "python"
            and not (unit.dependencies or hook.dependencies)
        ):
            # prek reads the entry script only for a hook with no
            # additional_dependencies, so only such a hook is declined.
            found[name] = INLINE_REASON
    return found


def builds_for(unit: Unit, manifests: Manifests) -> list[Build]:
    """Return the builds a unit needs: one for each distinct environment.

    A local unit states its language and dependencies itself, so it is
    one build. A remote unit's hooks each take the manifest's language
    and, where the unit sets no dependencies, the manifest's
    dependencies. Hooks that agree on both share a build, and hooks
    that differ in either get one each. A hook the manifest does not
    define, or one declined, gets none, so a unit can come back with
    no build at all.
    """
    if unit.local:
        return [Build(unit, (unit.language, unit.dependencies), None)]
    manifest = manifests.get((unit.repo, unit.rev), {})
    refused = declined(unit, manifests)
    served: dict[Shape, list[str]] = {}
    for name in unit.hooks:
        hook = manifest.get(name)
        if hook is not None and name not in refused:
            language = unit.language or hook.language
            shape = (language, unit.dependencies or hook.dependencies)
            served.setdefault(shape, []).append(name)
    return [
        Build(unit, shape, tuple(sorted(names)))
        for shape, names in sorted(served.items())
    ]


@dataclass(frozen=True)
class Base:
    """What the trusted base stage established, which units are held to.

    tools is the toolchains it installed. versions is the version of
    each language's toolchain, as the seed environments record it: a
    bundle carries one toolchain a language, so an environment built
    with any other version is one the base stage did not provide for.
    """

    home: str
    tools: dict[str, Group]
    versions: dict[str, str]


def _check_toolchain(marker: dict[str, object], language: str, base: Base) -> None:
    """Require the toolchain to be one the base stage put in the store."""
    bucket = TOOL_BUCKETS[language]
    prefix = f"{base.home}/tools/{bucket}/"
    toolchain = values.string(marker.get("toolchain")) or ""
    if not toolchain.startswith(prefix) or posixpath.normpath(toolchain) != toolchain:
        raise Rejected("marker toolchain is not in the bundle's tools/")
    entry = toolchain.removeprefix(prefix).split("/", 1)[0]
    if bucket not in base.tools or entry not in base.tools[bucket].children:
        raise Rejected("marker toolchain is not one the base stage installed")


def _requested(unit: Unit | None, language: str) -> dict[str, object]:
    """Return the requirement an environment answers, as the plan keys it.

    A lint job computes the same key from its own configuration, and
    that equality is how it picks the blobs to fetch.
    """
    if unit is None:
        # A seed: what a local hook with no dependencies asks for.
        return key_json(("local", "", language, ()))
    return key_json((unit.repo, unit.rev, unit.language, unit.dependencies))


def check_marker(group: Group, base: Base, build: Build | None) -> Environment:
    """Accept an environment as the one a build was for, or raise Rejected.

    build is None for a seed environment, which the base stage built
    from a local hook with no dependencies.
    """
    unit = None if build is None else build.unit
    if not _ENV_DIR.fullmatch(group.name):
        raise Rejected("directory is not named as prek names environments")
    marker = parse_marker(group)
    if marker.get("schema_version") != MARKER_SCHEMA:
        raise Rejected("marker schema is not one this builder knows")
    if marker.get("env_path") != f"{base.home}/hooks/{group.name}":
        raise Rejected("marker env_path is not the directory it is in")
    extra = values.mapping(marker.get("extra"))
    if extra is None or not all(isinstance(item, str) for item in extra.values()):
        raise Rejected("marker extra is not a mapping of strings")
    language = values.string(marker.get("language")) or ""
    if language not in TOOL_BUCKETS or not group.name.startswith(language + "-"):
        raise Rejected("marker language does not match the directory")
    _check_toolchain(marker, language, base)
    version = values.string(marker.get("language_version"))
    dependencies = values.strings(marker.get("dependencies"))
    if not version or dependencies is None:
        raise Rejected("marker language_version or dependencies is malformed")
    if unit is not None and version != base.versions.get(language):
        raise Rejected("marker language_version is not the base toolchain's")

    remote = unit is not None and not unit.local
    identity: object = {"url": unit.repo, "rev": unit.rev} if unit and remote else None
    if marker.get("repo") != identity:
        raise Rejected("marker names a repository other than the unit's")
    # prek selects an environment by its marker's language and
    # dependencies as well as its repository. Hold both to the one
    # environment this build was for, so that a build can supply
    # neither the environment of another unit of the same repository
    # nor that of another hook of its own unit.
    shape: Shape = (language, ()) if build is None else build.shape
    if (language, dependencies) != shape:
        raise Rejected("marker language or dependencies are not the build's")
    return Environment(
        group=group,
        language=language,
        language_version=version,
        dependencies=dependencies,
        requested=_requested(unit, language),
        hooks=None if build is None else build.hooks,
        users=0 if unit is None else len(unit.users),
    )
