# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""The assembler: what a build may and may not put in a bundle.

Each refusal here is an attack the design has to stop: one build's
install code trying to supply the environment, toolchain or clone
that some other hook's lint job would then run. tests/test_builds.py
covers the case of two environments within one unit.
"""

from __future__ import annotations

import hashlib
import tarfile
import unittest

from hookbundles import assemble, values
from tests import fixtures
from tests.assembly import Case, add_file, add_link
from tests.fixtures import ENV_DIR, HOME, OTHER_DIR, SEED_DIR, Tar, marker


class AcceptTest(Case):
    """What a sound build contributes."""

    def test_unit_environment_is_bundled(self) -> None:
        """An environment whose marker names the unit is accepted."""
        unit = fixtures.unit()
        self.archive(unit)
        index = self.assemble(unit)
        seed, built = self.entries(index, "environments")
        self.assertEqual((seed["unit"], built["unit"]), ("seed", unit.uid))
        self.assertEqual(built["directory"], ENV_DIR)
        self.assertEqual((seed["hooks"], built["hooks"]), (None, ["ruff"]))
        self.assertEqual(
            built["requested"],
            {
                "repo": unit.repo,
                "rev": unit.rev,
                "language": "",
                "dependencies": [],
            },
        )
        self.assertEqual(index["skipped"], [])

    def test_blobs_are_named_by_their_content(self) -> None:
        """A blob's name is the SHA-256 of its bytes."""
        index = self.assemble()
        tools = values.mapping(index["tools"]) or {}
        entries = [
            values.mapping(tools["python"]) or {},
            *self.entries(index, "clones"),
            *self.entries(index, "environments"),
        ]
        self.assertEqual(len(entries), 3)
        for entry in entries:
            digest = hashlib.sha256(self.blob(entry).read_bytes()).hexdigest()
            self.assertEqual(entry["blob"], digest + ".tar")

    def test_blob_holds_its_own_group_only(self) -> None:
        """An environment's blob has no member outside its directory."""
        unit = fixtures.unit()
        self.archive(unit)
        built = self.entries(self.assemble(unit), "environments")[1]
        with tarfile.open(self.blob(built)) as tar:
            names = tar.getnames()
        self.assertTrue(names)
        self.assertTrue(all(name.startswith(f"hooks/{ENV_DIR}") for name in names))

    def test_manifest_default_dependencies_are_accepted(self) -> None:
        """A hook setting none takes its repository manifest's own."""
        unit = fixtures.unit(hooks=("ruff-extra",))
        self.archive(unit, marker(ENV_DIR, dependencies=("./core[extra]",)))
        index = self.assemble(unit)
        self.assertEqual(index["skipped"], [])
        self.assertEqual(
            self.entries(index, "environments")[1]["hooks"], ["ruff-extra"]
        )

    def test_local_unit_is_accepted(self) -> None:
        """A local hook's environment names no repository."""
        unit = fixtures.unit("local", "", ("aislop@1",), "python")
        self.archive(unit, marker(ENV_DIR, repo=None, dependencies=("aislop@1",)))
        self.assertEqual(self.assemble(unit)["skipped"], [])

    def test_permission_bits_beyond_rwx_are_dropped(self) -> None:
        """Set-user-id does not survive into a blob."""
        unit = fixtures.unit()
        self.archive(unit, None, add_file(f"hooks/{ENV_DIR}/bin/su", b"x", 0o4755))
        built = self.entries(self.assemble(unit), "environments")[1]
        with tarfile.open(self.blob(built)) as tar:
            self.assertEqual(tar.getmember(f"hooks/{ENV_DIR}/bin/su").mode, 0o755)

    def test_unfinished_directory_is_ignored(self) -> None:
        """A directory prek never marked is not an environment."""
        unit = fixtures.unit()
        self.archive(unit, None, add_file(f"hooks/{OTHER_DIR}/partial"))
        index = self.assemble(unit)
        self.assertEqual(len(self.entries(index, "environments")), 2)
        self.assertEqual(index["skipped"], [])


class RefuseTest(Case):
    """What a hostile build cannot contribute."""

    def test_marker_naming_another_repository(self) -> None:
        """A unit cannot supply the environment of a different hook."""
        content = marker(ENV_DIR, repo="https://github.com/pre-commit/mirrors-mypy")
        reason = self.reason(fixtures.unit(), content)
        self.assertIn("repository other than the unit's", reason)

    def test_marker_naming_another_revision(self) -> None:
        """Nor that of another revision of its own repository."""
        reason = self.reason(fixtures.unit(), marker(ENV_DIR, rev="0" * 40))
        self.assertIn("repository other than the unit's", reason)

    def test_remote_unit_cannot_pose_as_local(self) -> None:
        """Nor the environment every dependency-free local hook uses."""
        reason = self.reason(fixtures.unit(), marker(ENV_DIR, repo=None))
        self.assertIn("repository other than the unit's", reason)

    def test_marker_with_other_dependencies(self) -> None:
        """Explicit dependencies must be the unit's, in order."""
        unit = fixtures.unit(dependencies=("a", "b"))
        reason = self.reason(unit, marker(ENV_DIR, dependencies=("b", "a")))
        self.assertIn("dependencies are not the build's", reason)

    def test_unit_without_dependencies_cannot_claim_any(self) -> None:
        """A unit cannot supply a sibling unit's environment.

        prek selects by the marker's dependencies. A unit of the same
        repository that states some is a different environment, and a
        unit that states none may carry the manifest's and no others.
        """
        for unit, claimed in (
            (fixtures.unit(), ("pytest",)),
            (fixtures.unit(), ("./core[extra]",)),
            (fixtures.unit(hooks=("ruff-extra",)), ()),
            (fixtures.unit(hooks=("ruff-extra",)), ("pytest",)),
        ):
            with self.subTest(hooks=unit.hooks, claimed=claimed):
                reason = self.reason(unit, marker(ENV_DIR, dependencies=claimed))
                self.assertIn("dependencies are not the build's", reason)

    def test_hook_the_manifest_does_not_define(self) -> None:
        """With no manifest entry, nothing says what to build."""
        unit = fixtures.unit(hooks=("unlisted",))
        (skipped,) = self.entries(self.assemble(unit), "skipped")
        self.assertIn("manifest defines none of its hooks", str(skipped["reason"]))

    def test_unit_whose_repository_did_not_clone(self) -> None:
        """With no clone in the base stage, there is no manifest to read."""
        unit = fixtures.unit(repo="https://github.com/example/absent")
        (skipped,) = self.entries(self.assemble(unit), "skipped")
        self.assertIn("no clone of its repository", str(skipped["reason"]))

    def test_marker_with_another_language_version(self) -> None:
        """An environment is built with the base stage's toolchain."""
        reason = self.reason(fixtures.unit(), marker(ENV_DIR, version="3.11.9"))
        self.assertIn("language_version is not the base toolchain's", reason)

    def test_local_unit_with_other_language(self) -> None:
        """A local unit's environment is in the language it asked for."""
        unit = fixtures.unit("local", "", ("x",), "node")
        reason = self.reason(unit, marker(ENV_DIR, repo=None, dependencies=("x",)))
        self.assertIn("language or dependencies are not the build's", reason)

    def test_toolchain_outside_the_base(self) -> None:
        """An environment may not point prek at a toolchain of its own."""
        for toolchain in (
            "/usr/bin/python3",
            f"{HOME}/tools/python/planted/bin/python",
            f"{HOME}/tools/python/cpython-3.13/../../../x",
            f"{HOME}/hooks/{ENV_DIR}/bin/python",
        ):
            with self.subTest(toolchain=toolchain):
                content = marker(ENV_DIR, toolchain=toolchain)
                self.assertIn("toolchain", self.reason(fixtures.unit(), content))

    def test_marker_lying_about_its_directory(self) -> None:
        """env_path must be where the environment is."""
        reason = self.reason(fixtures.unit(), marker(OTHER_DIR))
        self.assertIn("env_path", reason)

    def test_symbolic_link_out_of_reach(self) -> None:
        """A link may reach its own environment and tools/, no further."""
        for target in (
            "/etc/passwd",
            "../../../../etc/passwd",
            f"../../{SEED_DIR}/bin/tool",
            f"{HOME}/hooks/{SEED_DIR}/bin/tool",
            f"{HOME}/repos/0123456789abcdef/x",
            f"{HOME}/tools/../../x",
        ):
            with self.subTest(target=target):
                step = add_link(f"hooks/{ENV_DIR}/bin/escape", target)
                reason = self.reason(fixtures.unit(), None, step)
                self.assertIn("link target", reason)

    def test_link_that_climbs_through_anotheradd_link(self) -> None:
        """'alias/../..' leaves from where alias points, not where it is.

        Read as text, the second target stays inside the environment.
        On disk it resolves through 'alias' to the store's tools/, and
        climbs out of the store from there.
        """
        for target in (
            f"alias/../../{ENV_DIR}/payload",
            "alias/../../../outside",
            "bin/../alias/../../x",
            "./alias/..",
        ):
            with self.subTest(target=target):
                reason = self.reason(
                    fixtures.unit(),
                    None,
                    add_link(f"hooks/{ENV_DIR}/alias", f"{HOME}/tools"),
                    add_link(f"hooks/{ENV_DIR}/escape", target),
                )
                self.assertIn("climbs after descending", reason)

    def test_link_that_climbs_first_is_accepted(self) -> None:
        """The form real environments use: up, then down."""
        unit = fixtures.unit()
        self.archive(
            unit,
            None,
            add_file(f"hooks/{ENV_DIR}/lib/pkg/cli.js"),
            add_link(f"hooks/{ENV_DIR}/bin/cli", "../lib/pkg/cli.js"),
            add_link(f"hooks/{ENV_DIR}/lib64", "./lib"),
        )
        self.assertEqual(self.assemble(unit)["skipped"], [])

    def test_member_types_other_than_file_directoryadd_link(self) -> None:
        """Hard links and devices are refused outright."""
        for kind in (tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                step = add_link(
                    f"hooks/{ENV_DIR}/odd", f"hooks/{ENV_DIR}/bin/tool", kind
                )
                reason = self.reason(fixtures.unit(), None, step)
                self.assertIn("not allowed", reason)

    def test_member_placed_through_a_symbolicadd_link(self) -> None:
        """A path through a link is refused, whichever comes first."""
        reason = self.reason(
            fixtures.unit(),
            None,
            add_link(f"hooks/{ENV_DIR}/alias", "bin"),
            add_file(f"hooks/{ENV_DIR}/alias/planted"),
        )
        self.assertIn("passes through a non-directory", reason)
        reason = self.reason(
            fixtures.unit(),
            None,
            add_file(f"hooks/{ENV_DIR}/lib/module"),
            add_link(f"hooks/{ENV_DIR}/lib", "bin"),
        )
        self.assertIn("replaces a directory", reason)

    def test_member_outside_hooks(self) -> None:
        """A unit's archive may hold hooks/ and nothing beside it."""
        for name in ("tools/python/cpython-3.13/bin/python", "../escape", "/abs"):
            with self.subTest(name=name):
                reason = self.reason(fixtures.unit(), None, add_file(name))
                self.assertRegex(reason, "outside hooks/|unacceptable member name")

    def test_unit_cannot_replace_a_seed(self) -> None:
        """The base stage's environments come from the base stage."""
        unit = fixtures.unit()
        self.archive(
            unit,
            None,
            add_file(f"hooks/{SEED_DIR}/.prek-hook.json", marker(SEED_DIR, repo=None)),
            add_file(f"hooks/{SEED_DIR}/bin/tool", b"planted", 0o755),
        )
        seed = self.entries(self.assemble(unit), "environments")[0]
        with tarfile.open(self.blob(seed)) as tar:
            handle = tar.extractfile(f"hooks/{SEED_DIR}/bin/tool")
            self.assertEqual(handle.read() if handle else b"", b"#!/bin/sh\n")

    def test_second_unit_cannot_take_a_directory_name(self) -> None:
        """Two units claiming one directory: the later one is dropped."""
        first = fixtures.unit()
        second = fixtures.unit(dependencies=("x",))
        self.archive(first)
        self.archive(second, marker(ENV_DIR, dependencies=("x",)))
        (skipped,) = self.entries(self.assemble(first, second), "skipped")
        self.assertEqual(skipped["unit"], second.uid)

    def test_failed_build_is_skipped_with_its_status(self) -> None:
        """A build that did not finish is reported, not fatal."""
        unit = fixtures.unit()
        (build,) = fixtures.builds(unit)
        record: dict[str, object] = {"builds": {build.uid: {"status": "timed out"}}}
        (skipped,) = self.entries(self.assemble(unit, record=record), "skipped")
        self.assertEqual(skipped["reason"], "build timed out")

    def test_unsound_base_is_fatal(self) -> None:
        """A base export breaking a rule stops the build."""
        _ = (
            Tar(self.work / "base" / "tools.tar")
            .directory("tools")
            .directory("tools/python")
            .link("tools/python/escape", "/etc")
            .close()
        )
        with self.assertRaises(assemble.AssemblyError):
            _ = self.assemble()


if __name__ == "__main__":
    _ = unittest.main()
