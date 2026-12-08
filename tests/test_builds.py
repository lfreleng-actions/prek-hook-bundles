# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Builds: a unit that is more than one environment is built apart.

Two hooks of one repository, 'ruff' and 'ruff-extra' in the fixture
manifest, look the same in a configuration and differ in what the
manifest gives them. Built in one container, the packaging of the
second's dependency could reach the first's environment, and a lint
job that never asked for that dependency would run the result. So
each environment is a build of its own, and a build's archive is held
to the one environment it was for.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from hookbundles import assemble, entries, markers
from hookbundles.assemble import scan
from tests import fixtures
from tests.assembly import Case, add_environment
from tests.fixtures import (
    ENV_DIR,
    HOME,
    INLINE_SCRIPT,
    OTHER_DIR,
    PLAIN_SCRIPT,
    REV,
    RUFF,
    SEED_DIR,
    Tar,
    marker,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hookbundles.markers import Group

_EXTRA = ("./core[extra]",)

# The one clone a ScanTest archive holds, and its marker.
_CLONE = "repos/0123456789abcdef"
_REPO_MARKER = json.dumps({"repo": RUFF, "rev": REV}).encode()

# A directory name neither honest build uses.
_PLANTED = "python-" + "c" * 20


def _hook_ids(config: dict[str, object]) -> str:
    """Return a build configuration as text, to look for hook ids in."""
    return json.dumps(config, sort_keys=True)


class SplitTest(unittest.TestCase):
    """How a unit becomes builds."""

    def test_hooks_with_different_manifest_defaults_build_apart(self) -> None:
        """One unit, two environments, two builds, each naming its own hook."""
        unit = fixtures.unit(hooks=("ruff", "ruff-extra"))
        plain, extra = fixtures.builds(unit)
        self.assertEqual((plain.shape, plain.hooks), (("python", ()), ("ruff",)))
        self.assertEqual(
            (extra.shape, extra.hooks), (("python", _EXTRA), ("ruff-extra",))
        )
        self.assertNotEqual(plain.uid, extra.uid)
        self.assertNotIn("ruff-extra", _hook_ids(plain.config()))
        self.assertIn('"id": "ruff-extra"', _hook_ids(extra.config()))
        self.assertNotIn('"id": "ruff"', _hook_ids(extra.config()))

    def test_hooks_that_agree_share_a_build(self) -> None:
        """Explicit dependencies make every hook of the unit one environment."""
        unit = fixtures.unit(dependencies=("x",), hooks=("ruff", "ruff-extra"))
        (build,) = fixtures.builds(unit)
        self.assertEqual(build.shape, ("python", ("x",)))
        self.assertEqual(build.hooks, ("ruff", "ruff-extra"))

    def test_local_unit_is_one_build(self) -> None:
        """A local unit states its own shape, and no manifest is read."""
        unit = fixtures.unit("local", "", ("aislop@1",), "node")
        (build,) = fixtures.builds(unit)
        self.assertEqual((build.shape, build.hooks), (("node", ("aislop@1",)), None))
        self.assertEqual(build.config(), unit.config())

    def test_unit_with_nothing_to_build(self) -> None:
        """An undefined hook, or an absent clone, yields no build."""
        self.assertEqual(fixtures.builds(fixtures.unit(hooks=("unlisted",))), [])
        absent = fixtures.unit(repo="https://github.com/example/absent")
        self.assertEqual(fixtures.builds(absent), [])

    def test_manifest_language_version_shares_no_build(self) -> None:
        """A hook the manifest asks a version for is built by no one.

        prek keeps a manifest's language_version and builds that hook an
        environment of its own. 'ruff-pinned' differs from 'ruff' only
        in asking for 3.12, so grouped by language and dependencies
        alone it would share a container with 'ruff', whose
        environment its install code could then replace. A bundle
        carries one Python, so it gets no build, and 'ruff' builds
        alone. 'default' asks for no version, and shares as before.
        """
        unit = fixtures.unit(hooks=("ruff", "ruff-default", "ruff-pinned"))
        (build,) = fixtures.builds(unit)
        self.assertEqual(build.shape, ("python", ()))
        self.assertEqual(build.hooks, ("ruff", "ruff-default"))
        self.assertNotIn("ruff-pinned", _hook_ids(build.config()))
        manifests = fixtures.MANIFESTS
        expected = {"ruff-pinned": markers.VERSION_REASON}
        self.assertEqual(markers.declined(unit, manifests), expected)
        pinned = fixtures.unit(hooks=("ruff-pinned",))
        self.assertEqual(fixtures.builds(pinned), [])

    def test_inline_metadata_shares_no_build(self) -> None:
        """A hook whose entry script declares dependencies is built by no one.

        prek reads PEP 723 metadata from a Python hook's entry script
        and builds the hook an environment with those dependencies.
        'ruff-inline' looks like 'ruff' in the manifest, so grouped by
        the manifest alone it would share a container with 'ruff',
        whose environment its dependencies' install code could then
        replace. It gets no build; 'ruff' and 'ruff-plain' build alone.
        """
        unit = fixtures.unit(hooks=("ruff", "ruff-inline", "ruff-plain"))
        (build,) = fixtures.builds(unit)
        self.assertEqual(build.hooks, ("ruff", "ruff-plain"))
        self.assertNotIn("ruff-inline", _hook_ids(build.config()))
        expected = {"ruff-inline": markers.INLINE_REASON}
        self.assertEqual(markers.declined(unit, fixtures.MANIFESTS), expected)

    def test_inline_metadata_is_ignored_beside_dependencies(self) -> None:
        """prek reads no entry script for a hook with dependencies.

        So 'ruff-extra', whose manifest gives it some, builds as before,
        and so does 'ruff-inline' where a configuration gives it some.
        Neither is declined, and the environment is the dependencies'.
        """
        for unit, shape in (
            (fixtures.unit(hooks=("ruff-extra",)), ("python", _EXTRA)),
            (
                fixtures.unit(dependencies=("y",), hooks=("ruff-inline",)),
                ("python", ("y",)),
            ),
        ):
            with self.subTest(unit=unit.hooks):
                self.assertEqual(markers.declined(unit, fixtures.MANIFESTS), {})
                (build,) = fixtures.builds(unit)
                self.assertEqual(build.shape, shape)

    def test_inline_metadata_matters_only_to_python(self) -> None:
        """A configuration that makes the hook another language keeps it."""
        unit = fixtures.unit(language="node", hooks=("ruff-inline",))
        self.assertEqual(markers.declined(unit, fixtures.MANIFESTS), {})

    def test_duplicate_id_shares_no_build(self) -> None:
        """A hook the manifest defines twice is built by no one.

        prek uses the first definition of 'ruff-twice', which brings a
        dependency; read as the second, it looks like 'ruff' and would
        share its container, where that dependency's install code could
        replace the environment of 'ruff'. It gets no build, and 'ruff'
        builds alone.
        """
        unit = fixtures.unit(hooks=("ruff", "ruff-twice"))
        (build,) = fixtures.builds(unit)
        self.assertEqual(build.hooks, ("ruff",))
        self.assertNotIn("ruff-twice", _hook_ids(build.config()))
        expected = {"ruff-twice": markers.DUPLICATE_REASON}
        self.assertEqual(markers.declined(unit, fixtures.MANIFESTS), expected)

    def test_language_without_a_carried_environment_builds_nothing(self) -> None:
        """A build no environment of could be accepted is not run.

        'ruff-ruby' is Ruby in its manifest, and a bundle carries no
        Ruby toolchain; a configuration making 'ruff' Ruby, or system,
        which installs nothing, is the same. A configuration making
        'ruff-ruby' a language the bundle carries builds it.
        """
        unit = fixtures.unit(hooks=("ruff", "ruff-ruby"))
        (build,) = fixtures.builds(unit)
        self.assertEqual(build.hooks, ("ruff",))
        expected = {"ruff-ruby": markers.LANGUAGE_REASON}
        self.assertEqual(markers.declined(unit, fixtures.MANIFESTS), expected)
        for language in ("ruby", "system"):
            with self.subTest(language=language):
                other = fixtures.unit(language=language, hooks=("ruff",))
                self.assertEqual(fixtures.builds(other), [])
        node = fixtures.unit(language="node", hooks=("ruff-ruby",))
        (build,) = fixtures.builds(node)
        self.assertEqual(build.shape, ("node", ()))

    def test_entry_scripts_are_placed_conservatively(self) -> None:
        """An entry this cannot place in the clone may carry metadata."""
        scripts = {"scripts/lint.py", "link"}
        cases: tuple[tuple[object, bool], ...] = (
            (None, False),
            ("", False),
            ("ruff check", False),
            ("scripts/plain.py", False),
            ("scripts/lint.py --fix", True),
            ("./scripts//lint.py", True),
            ("link/anything.py", True),
            ("scripts/../scripts/plain.py", True),
            ("alias/../plain.py", True),
            (".", True),
            (" \t\n", False),
            ("\tscripts/plain.py\n--x", False),
            ("scripts/li\\\nnt.py", True),
            ("scripts/pl\\ain.py", True),
            ('"scripts/plain.py"', True),
            ("scripts/plain.py#x", True),
            ("scripts/plain.py\r", True),
            ("/usr/local/bin/hook", True),
            ("~/hook.py", True),
            ("../outside.py", True),
            ("${HOOK}", True),
            ("'unclosed", True),
            (42, True),
        )
        for entry, expected in cases:
            with self.subTest(entry=entry):
                self.assertIs(entries.inline_entry(entry, scripts), expected)

    def test_manifests_are_read_as_the_fixture_states(self) -> None:
        """The base stage's clone yields what the other tests assume."""
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            fixtures.base(work)
            repos = scan(work / "base" / "repos.tar", "repos", HOME)
        self.assertEqual(markers.read_manifests(repos), fixtures.MANIFESTS)
        (clone,) = repos.values()
        self.assertEqual(clone.scripts, {"scripts/lint.py"})
        self.assertIsNotNone(clone.manifest)


class ScanTest(unittest.TestCase):
    """Which of a clone's files may carry PEP 723 metadata."""

    def manifests(self, hooks: list[object]) -> markers.Manifests:
        """Read a clone whose manifest holds these items, as JSON."""
        clone = self.clone(
            lambda tar: tar.file(f"{_CLONE}/.prek-repo.json", _REPO_MARKER).file(
                f"{_CLONE}/.pre-commit-hooks.yaml", json.dumps(hooks).encode()
            )
        )
        return markers.read_manifests({clone.name: clone})

    def test_manifest_with_an_id_this_cannot_read(self) -> None:
        """A manifest any of whose items is not a string-id hook is unread.

        prek reads the YAML integer 123 as the id '123', so the second
        item repeats the first, whose dependency would otherwise reach
        a container with 'plain' and '123'. Nothing in such a manifest
        is built; nor in one holding an item that is not a mapping.
        """
        plain = {"id": "plain", "language": "python"}
        cases: tuple[list[object], ...] = (
            [
                {"id": 123, "language": "python", "additional_dependencies": ["x"]},
                {"id": "123", "language": "python"},
                plain,
            ],
            ["not a hook", plain],
        )
        for hooks in cases:
            with self.subTest(hooks=hooks):
                manifests = self.manifests(hooks)
                self.assertEqual(manifests, {(RUFF, REV): {}})
                unit = fixtures.unit(hooks=("123", "plain"))
                self.assertEqual(markers.builds_for(unit, manifests), [])

    def clone(self, extend: Callable[[Tar], Tar]) -> Group:
        """Scan a clone with the members extend adds; return it."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repos.tar"
            tar = Tar(path).directory("repos").directory(_CLONE)
            _ = extend(tar).close()
            (clone,) = scan(path, "repos", HOME).values()
        return clone

    def scripts(self, extend: Callable[[Tar], Tar]) -> set[str]:
        """Scan a clone with the members extend adds; return its scripts."""
        return self.clone(extend).scripts

    def test_entry_through_a_link_and_back(self) -> None:
        """alias -> pkg/sub, so prek's alias/../lint.py is pkg/lint.py.

        Normalised without the filesystem, the path is a plain lint.py
        that does not exist, and the metadata in pkg/lint.py is missed.
        """
        entry = {"id": "h", "language": "python", "entry": "alias/../lint.py"}
        clone = self.clone(
            lambda tar: (
                tar.file(f"{_CLONE}/.prek-repo.json", _REPO_MARKER)
                .file(f"{_CLONE}/.pre-commit-hooks.yaml", json.dumps([entry]).encode())
                .directory(f"{_CLONE}/pkg")
                .directory(f"{_CLONE}/pkg/sub")
                .file(f"{_CLONE}/pkg/lint.py", INLINE_SCRIPT)
                .link(f"{_CLONE}/alias", "pkg/sub")
            )
        )
        self.assertEqual(clone.scripts, {"alias", "pkg/lint.py"})
        manifests = markers.read_manifests({clone.name: clone})
        self.assertTrue(manifests[RUFF, REV]["h"].inline)
        unit = fixtures.unit(hooks=("h",))
        self.assertEqual(
            markers.declined(unit, manifests), {"h": markers.INLINE_REASON}
        )
        self.assertEqual(markers.builds_for(unit, manifests), [])

    def test_escaped_entry_shares_no_build(self) -> None:
        """An entry splitters read differently is declined, not guessed at.

        Python's shlex keeps a backslash-newline that prek's splitter
        drops, so 'scripts/li' + backslash-newline + 'nt.py' is the
        script with metadata to prek. Its plain sibling builds alone.
        """
        hooks = [
            {"id": "plain", "language": "python", "entry": "plain.py"},
            {"id": "escaped", "language": "python", "entry": "scripts/li\\\nnt.py"},
        ]
        clone = self.clone(
            lambda tar: (
                tar.file(f"{_CLONE}/.prek-repo.json", _REPO_MARKER)
                .file(f"{_CLONE}/.pre-commit-hooks.yaml", json.dumps(hooks).encode())
                .file(f"{_CLONE}/plain.py", PLAIN_SCRIPT)
                .directory(f"{_CLONE}/scripts")
                .file(f"{_CLONE}/scripts/lint.py", INLINE_SCRIPT)
            )
        )
        manifests = markers.read_manifests({clone.name: clone})
        unit = fixtures.unit(hooks=("escaped", "plain"))
        self.assertEqual(
            markers.declined(unit, manifests), {"escaped": markers.INLINE_REASON}
        )
        (build,) = markers.builds_for(unit, manifests)
        self.assertEqual(build.hooks, ("plain",))

    def test_link_counts_whatever_it_names(self) -> None:
        """A symbolic link's target is not followed, so the link counts."""
        found = self.scripts(lambda tar: tar.link(f"{_CLONE}/x", "y"))
        self.assertEqual(found, {"x"})

    def test_large_file_counts_unread(self) -> None:
        """A file too large to read counts as one that may carry it."""
        with mock.patch.object(assemble, "_MAX_SCRIPT_BYTES", 4):
            found = self.scripts(lambda tar: tar.file(f"{_CLONE}/big.py", b"print()"))
        self.assertEqual(found, {"big.py"})

    def test_block_after_crlf_counts(self) -> None:
        """Windows line endings do not hide a block."""
        script = b"#!/usr/bin/env python3\r\n# /// script\r\n# ///\r\n"
        found = self.scripts(lambda tar: tar.file(f"{_CLONE}/w.py", script))
        self.assertEqual(found, {"w.py"})

    def test_marker_text_inside_a_line_does_not_count(self) -> None:
        """prek takes the block's opening only as a whole line."""
        found = self.scripts(lambda tar: tar.file(f"{_CLONE}/p.py", PLAIN_SCRIPT))
        self.assertEqual(found, set())

    def test_build_ids_are_stable(self) -> None:
        """The sandbox and the assembler must name a build alike."""
        unit = fixtures.unit(hooks=("ruff", "ruff-extra"))
        first = [build.uid for build in fixtures.builds(unit)]
        second = [build.uid for build in fixtures.builds(unit)]
        self.assertEqual(first, second)
        self.assertEqual(len(set(first)), len(first))


class IsolationTest(Case):
    """What one build of a unit can do to another's environment: nothing."""

    def test_each_build_contributes_its_own_environment(self) -> None:
        """Both shapes of one unit arrive, each tagged with its hook."""
        unit = fixtures.unit(hooks=("ruff", "ruff-extra"))
        self.archive(unit, build=0)
        extra = marker(OTHER_DIR, dependencies=_EXTRA)
        self.archive(unit, extra, build=1, directory=OTHER_DIR)
        index = self.assemble(unit)
        self.assertEqual(index["skipped"], [])
        found = {
            str(entry["directory"]): entry["hooks"]
            for entry in self.entries(index, "environments")
        }
        expected = {SEED_DIR: None, ENV_DIR: ["ruff"], OTHER_DIR: ["ruff-extra"]}
        self.assertEqual(found, expected)

    def test_build_cannot_supply_its_siblings_environment(self) -> None:
        """A build that also makes the other hook's environment is refused.

        The 'ruff-extra' build's container holds its own environment
        and one it manufactured with the marker of plain 'ruff'. The
        marker is valid for the unit, and was once accepted. It is not
        the environment this build was for.
        """
        unit = fixtures.unit(hooks=("ruff", "ruff-extra"))
        self.archive(unit, build=0)
        self.archive(
            unit,
            marker(OTHER_DIR, dependencies=_EXTRA),
            add_environment(_PLANTED, marker(_PLANTED)),
            build=1,
            directory=OTHER_DIR,
        )
        index = self.assemble(unit)
        directories = [
            entry["directory"] for entry in self.entries(index, "environments")
        ]
        self.assertEqual(directories, [SEED_DIR, ENV_DIR])
        (skipped,) = self.entries(index, "skipped")
        self.assertIn("ruff-extra", str(skipped["label"]))
        self.assertIn("are not the build's", str(skipped["reason"]))

    def test_sibling_environment_alone_is_refused_too(self) -> None:
        """Nor may a build hand over the other shape in place of its own."""
        unit = fixtures.unit(hooks=("ruff", "ruff-extra"))
        self.archive(unit, marker(ENV_DIR, dependencies=_EXTRA), build=0)
        self.archive(unit, marker(OTHER_DIR), build=1, directory=OTHER_DIR)
        index = self.assemble(unit)
        directories = [
            entry["directory"] for entry in self.entries(index, "environments")
        ]
        self.assertEqual(directories, [SEED_DIR])
        self.assertEqual(len(self.entries(index, "skipped")), 2)

    def test_build_with_two_environments_is_refused(self) -> None:
        """A build is for one environment, even of the right shape."""
        reason = self.reason(
            fixtures.unit(), None, add_environment(OTHER_DIR, marker(OTHER_DIR))
        )
        self.assertIn("more than one environment", reason)

    def test_hook_the_manifest_asks_a_version_for_is_reported(self) -> None:
        """Its sibling is bundled, and it is listed as skipped, with why."""
        unit = fixtures.unit(hooks=("ruff", "ruff-pinned"))
        self.archive(unit, build=0)
        index = self.assemble(unit)
        found = {
            str(entry["directory"]): entry["hooks"]
            for entry in self.entries(index, "environments")
        }
        self.assertEqual(found, {SEED_DIR: None, ENV_DIR: ["ruff"]})
        (skipped,) = self.entries(index, "skipped")
        self.assertIn("ruff-pinned", str(skipped["label"]))
        self.assertIn("language version", str(skipped["reason"]))

    def test_unit_of_versioned_hooks_alone_says_why_once(self) -> None:
        """With no build at all, the version is the one reason given."""
        index = self.assemble(fixtures.unit(hooks=("ruff-pinned",)))
        (skipped,) = self.entries(index, "skipped")
        self.assertIn("language version", str(skipped["reason"]))

    def test_hook_with_inline_metadata_is_reported(self) -> None:
        """Its sibling is bundled, and it is listed as skipped, with why."""
        unit = fixtures.unit(hooks=("ruff", "ruff-inline"))
        self.archive(unit, build=0)
        index = self.assemble(unit)
        found = {
            str(entry["directory"]): entry["hooks"]
            for entry in self.entries(index, "environments")
        }
        self.assertEqual(found, {SEED_DIR: None, ENV_DIR: ["ruff"]})
        (skipped,) = self.entries(index, "skipped")
        self.assertIn("ruff-inline", str(skipped["label"]))
        self.assertIn("PEP 723", str(skipped["reason"]))


if __name__ == "__main__":
    _ = unittest.main()
