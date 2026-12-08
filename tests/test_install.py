# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""The lint job's half: choosing blobs, and installing them."""

from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest import mock

from hookbundles import MANIFEST_NAME, install, selection, values
from tests import fixtures
from tests.fixtures import ENV_DIR, REV, RUFF, SEED_DIR, Tar

if TYPE_CHECKING:
    from collections.abc import Sequence

# A directory name no blob of the fixture bundle holds.
_PLANTED = ("hooks", "python-" + "e" * 20)


class _Case(unittest.TestCase):
    """A bundle assembled for a store inside a temporary directory."""

    home: Path = Path()
    out: Path = Path()
    blobs: Path = Path()
    index: dict[str, object] = {}  # noqa: RUF012 - replaced in setUp
    names: tuple[str, ...] = ()

    @override
    def setUp(self) -> None:
        """Assemble a bundle of one seed and one ruff environment."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.index, self.blobs, self.home = fixtures.bundle(root)
        self.out = self.blobs.parent
        self.names = selection.everything(self.index)

    def runner(self, **changes: str) -> install.Runner:
        """Return a runner the bundle fits, but for the changes given."""
        fit = {"arch": "x86_64", "image_os": "ubuntu24", "prek_version": ""}
        fit.update(changes)
        home = Path(fit.pop("home", str(self.home)))
        return install.Runner(home=home, **fit)

    def install(self, *extra: str) -> dict[str, object]:
        """Install every blob, and any extra ones, on a fitting runner."""
        names = (*self.names, *extra)
        return install.install(self.index, self.blobs, names, self.runner())

    def planted(self, tar: Tar) -> str:
        """Add a hostile blob to the bundle, and an index entry for it."""
        path = tar.close()
        name = hashlib.sha256(path.read_bytes()).hexdigest() + ".tar"
        _ = path.replace(self.blobs / name)
        entries = values.sequence(self.index["environments"]) or []
        entries.append({"blob": name, "directory": _PLANTED[1]})
        return name

    def hostile(self) -> Tar:
        """Start a hostile blob holding the directory the index gives it."""
        return Tar(self.out / "hostile.tar").directory("/".join(_PLANTED))

    def assert_nothing_written(self) -> None:
        """Require the store to hold no file but prek's own lock file."""
        files = [
            path.name
            for path in self.home.rglob("*")
            if not path.is_dir() and path.name != ".lock"
        ]
        self.assertEqual(files, [])


class SelectTest(_Case):
    """Choosing blobs from a configuration."""

    def select(
        self, repo: dict[str, object], hooks: set[str] | None = None
    ) -> selection.Selection:
        """Select for a configuration of one repos entry."""
        return selection.select(self.index, {"repos": [repo]}, hooks)

    def seed(self) -> set[str]:
        """Return the seed environment's blob."""
        entries = values.sequence(self.index["environments"]) or []
        return {str((values.mapping(entries[0]) or {})["blob"])}

    def test_hook_brings_its_environment_toolchain_and_clone(self) -> None:
        """One remote hook needs three blobs."""
        chosen = self.select({"repo": RUFF, "rev": REV, "hooks": [{"id": "ruff"}]})
        self.assertEqual(set(chosen.blobs), set(self.names) - self.seed())
        self.assertEqual((chosen.environments, chosen.wanted), (1, 1))
        self.assertEqual(chosen.missing, ())

    def test_remote_hook_with_another_entry_is_missing(self) -> None:
        """A configuration's own entry may declare another environment.

        prek reads PEP 723 metadata from the entry it runs, for a Python
        hook with no dependencies, and the fixture's 'ruff' environment
        is one. The script is in the hook's clone, which the job has not
        got yet, so the hook is reported missing rather than guessed at.
        """
        hook = {"id": "ruff", "entry": "tools/lint.py"}
        chosen = self.select({"repo": RUFF, "rev": REV, "hooks": [hook]})
        self.assertEqual((chosen.blobs, chosen.environments), ((), 0))
        self.assertEqual(chosen.missing, (f"{RUFF} (ruff)",))

    def test_remote_hook_with_another_entry_and_dependencies(self) -> None:
        """With dependencies prek reads no script, so the entry is moot."""
        requested = {"repo": RUFF, "rev": REV, "language": "", "dependencies": ["x"]}
        environment = {
            "requested": requested,
            "hooks": ["ruff"],
            "language": "python",
            "dependencies": ["x"],
            "blob": "environment",
        }
        index: dict[str, object] = {"environments": [environment]}
        hook = {
            "id": "ruff",
            "entry": "tools/lint.py",
            "additional_dependencies": ["x"],
        }
        config = {"repos": [{"repo": RUFF, "rev": REV, "hooks": [hook]}]}
        chosen = selection.select(index, config)
        self.assertEqual((chosen.environments, chosen.missing), (1, ()))

    def test_entry_override_is_one_revisions(self) -> None:
        """An entry set at one revision leaves the hook at another served."""
        other = "0" * 40
        config = {
            "repos": [
                {"repo": RUFF, "rev": other, "hooks": [{"id": "ruff", "entry": "x"}]},
                {"repo": RUFF, "rev": REV, "hooks": [{"id": "ruff"}]},
            ]
        }
        chosen = selection.select(self.index, config)
        self.assertEqual(chosen.environments, 1)
        self.assertEqual(chosen.missing, (f"{RUFF} (ruff)",))

    def test_local_script_refuses_the_seed_and_nothing_else(self) -> None:
        """A shared id does not cost a hook with dependencies its match.

        Two local hooks named 'x' run the same script with metadata.
        prek reads it for the one without dependencies, whose request
        is the seed's, and not for the one with them.
        """
        root = self.out.parent / "checkout"
        root.mkdir()
        _ = (root / "inline.py").write_bytes(fixtures.INLINE_SCRIPT)

        def environment(dependencies: list[str], blob: str) -> dict[str, object]:
            requested = {"repo": "local", "rev": "", "language": "python"}
            return {
                "requested": {**requested, "dependencies": dependencies},
                "hooks": None,
                "language": "python",
                "dependencies": dependencies,
                "blob": blob,
            }

        index: dict[str, object] = {
            "environments": [environment([], "seed"), environment(["y"], "with-y")]
        }
        hooks = [
            {"id": "x", "language": "python", "entry": "inline.py"},
            {
                "id": "x",
                "language": "python",
                "entry": "inline.py",
                "additional_dependencies": ["y"],
            },
        ]
        config = {"repos": [{"repo": "local", "hooks": hooks}]}
        chosen = selection.select(index, config, None, root)
        self.assertEqual(chosen.blobs, ("with-y",))
        self.assertEqual(chosen.missing, ("local python (x)",))

    def test_one_plain_declaration_keeps_the_environment(self) -> None:
        """Of two declarations behind one request, the plain one is served.

        A configuration may declare one hook id twice. prek builds each
        declaration its own environment, so one that names a script
        with metadata, or its own entry, does not cost the other the
        bundled environment it would use.
        """
        root = self.out.parent / "checkout"
        root.mkdir()
        _ = (root / "inline.py").write_bytes(fixtures.INLINE_SCRIPT)
        local = [
            {"id": "x", "language": "python", "entry": "inline.py"},
            {"id": "x", "language": "python", "entry": "python -m x"},
        ]
        remote = [{"id": "ruff", "entry": "tools/lint.py"}, {"id": "ruff"}]
        for repo in (
            {"repo": "local", "hooks": local},
            {"repo": RUFF, "rev": REV, "hooks": remote},
        ):
            with self.subTest(repo=repo["repo"]):
                config = {"repos": [repo]}
                chosen = selection.select(self.index, config, None, root)
                self.assertEqual((chosen.environments, chosen.missing), (1, ()))

    def test_nested_configuration_checks_the_git_root_too(self) -> None:
        """With --config, prek resolves a local entry at the Git root.

        The configuration is ci/hooks.yaml. prek run without --config
        resolves 'tools/lint.py' under ci/, and with it under the Git
        root; either script having metadata refuses the seed.
        """
        top = self.out.parent / "checkout"
        (top / ".git").mkdir(parents=True)
        (top / "ci" / "tools").mkdir(parents=True)
        (top / "tools").mkdir()
        hook = {"id": "x", "language": "python", "entry": "tools/lint.py"}
        config = {"repos": [{"repo": "local", "hooks": [hook]}]}
        cases = (
            (fixtures.PLAIN_SCRIPT, fixtures.PLAIN_SCRIPT, True),
            (fixtures.INLINE_SCRIPT, fixtures.PLAIN_SCRIPT, False),
            (fixtures.PLAIN_SCRIPT, fixtures.INLINE_SCRIPT, False),
        )
        for at_root, beside, served in cases:
            with self.subTest(at_root=at_root, beside=beside):
                _ = (top / "tools" / "lint.py").write_bytes(at_root)
                _ = (top / "ci" / "tools" / "lint.py").write_bytes(beside)
                chosen = selection.select(self.index, config, None, top / "ci")
                self.assertEqual(chosen.environments, int(served))

    def test_external_configuration_checks_the_working_git_root(self) -> None:
        """A configuration outside the checkout still finds its scripts.

        With config_path /elsewhere/hooks.yaml, prek --config resolves a
        local entry at the Git root of the directory it runs in, the
        checkout, which neither the configuration's directory nor any
        directory above it holds.
        """
        checkout = self.out.parent / "checkout"
        (checkout / ".git").mkdir(parents=True)
        _ = (checkout / "lint.py").write_bytes(fixtures.INLINE_SCRIPT)
        elsewhere = self.out.parent / "elsewhere"
        elsewhere.mkdir()
        hook = {"id": "x", "language": "python", "entry": "lint.py"}
        config = {"repos": [{"repo": "local", "hooks": [hook]}]}
        with mock.patch.object(Path, "cwd", return_value=checkout):
            chosen = selection.select(self.index, config, None, elsewhere)
        self.assertEqual(chosen.environments, 0)
        self.assertEqual(chosen.missing, ("local python (x)",))

    def test_dependency_free_local_hook_uses_the_seed(self) -> None:
        """A local hook with no dependencies is served by the seed."""
        hook = {"id": "x", "language": "python"}
        chosen = self.select({"repo": "local", "hooks": [hook]})
        self.assertEqual((chosen.environments, chosen.missing), (1, ()))
        self.assertLessEqual(self.seed(), set(chosen.blobs))

    def test_local_hook_whose_script_declares_dependencies(self) -> None:
        """The seed is not the environment of a script with PEP 723 metadata.

        prek reads the script beside the configuration and builds the
        hook an environment with the dependencies it declares, so the
        seed would be fetched for nothing and the hook counted as
        served. A script without metadata, an entry that names no file,
        and one whose script cannot be placed are told apart.
        """
        root = self.out.parent / "checkout"
        (root / "tools").mkdir(parents=True)
        _ = (root / "tools" / "inline.py").write_bytes(fixtures.INLINE_SCRIPT)
        _ = (root / "tools" / "plain.py").write_bytes(fixtures.PLAIN_SCRIPT)
        cases = (
            ("tools/inline.py --check", False),
            ("./tools/plain.py", True),
            ("python -m tool", True),
            ("tools/../tools/plain.py", False),
            ("'tools/plain.py'", False),
        )
        for entry, served in cases:
            with self.subTest(entry=entry):
                hook = {"id": "x", "language": "python", "entry": entry}
                config = {"repos": [{"repo": "local", "hooks": [hook]}]}
                chosen = selection.select(self.index, config, None, root)
                self.assertEqual(chosen.environments, int(served))
                self.assertEqual(len(chosen.missing), int(not served))

    def test_other_revision_is_missing(self) -> None:
        """A hook at a revision the bundle lacks is reported, not served."""
        chosen = self.select({"repo": RUFF, "rev": "0" * 40, "hooks": [{"id": "ruff"}]})
        self.assertEqual((chosen.blobs, chosen.environments), ((), 0))
        self.assertEqual(chosen.missing, (f"{RUFF} (ruff)",))

    def test_another_hook_of_the_same_repository_is_missing(self) -> None:
        """An environment serves the hooks it was built for, and no others.

        The bundle was built for 'ruff'. 'ruff-extra' is at the same
        repository and revision and a configuration says nothing more
        of it, but its manifest gives it a dependency, so prek would
        build it a different environment. Nor does a hook the manifest
        never defined get one.
        """
        for name in ("ruff-extra", "unlisted"):
            with self.subTest(hook=name):
                chosen = self.select(
                    {"repo": RUFF, "rev": REV, "hooks": [{"id": name}]}
                )
                self.assertEqual((chosen.blobs, chosen.environments), ((), 0))
                self.assertEqual(chosen.missing, (f"{RUFF} ({name})",))

    def test_hooks_sharing_an_environment_count_it_once(self) -> None:
        """Two hooks wanting one environment are two wants and one blob."""
        entry: dict[str, object] = {
            "repo": RUFF,
            "rev": REV,
            "hooks": [{"id": "ruff"}, {"id": "ruff-extra"}],
        }
        chosen = self.select(entry)
        self.assertEqual((chosen.wanted, chosen.environments), (2, 1))
        self.assertEqual(chosen.missing, (f"{RUFF} (ruff-extra)",))

    def test_hook_filter(self) -> None:
        """A job running some hooks gets the blobs of those hooks."""
        entry: dict[str, object] = {
            "repo": RUFF,
            "rev": REV,
            "hooks": [{"id": "ruff"}],
        }
        self.assertEqual(self.select(entry, {"mypy"}).blobs, ())
        self.assertTrue(self.select(entry, {"ruff"}).blobs)


class InstallTest(_Case):
    """Writing blobs into an empty store."""

    def test_installs_what_was_built(self) -> None:
        """Files, modes, links and the index copy all arrive."""
        report = self.install()
        tool = self.home / "hooks" / ENV_DIR / "bin" / "tool"
        self.assertEqual(tool.read_bytes(), b"#!/bin/sh\n")
        self.assertEqual(tool.stat().st_mode & 0o777, 0o755)
        link = self.home / "hooks" / ENV_DIR / "bin" / "python"
        self.assertEqual(link.readlink(), Path(fixtures.python(str(self.home))))
        self.assertTrue(link.exists())
        self.assertTrue((self.home / "hooks" / SEED_DIR).is_dir())
        copy = values.parse((self.home / MANIFEST_NAME).read_text())
        self.assertEqual(copy, self.index)
        self.assertEqual(report["blobs"], len(self.names))

    def test_bundle_for_another_runner_is_not_applicable(self) -> None:
        """A sound bundle that does not fit is declined, writing nothing."""
        cases: tuple[dict[str, str], ...] = (
            {"arch": "aarch64"},
            {"image_os": "ubuntu22"},
            {"image_os": ""},
            {"prek_version": "0.4.15"},
            {"home": str(self.home) + "-elsewhere"},
        )
        for changes in cases:
            runner = self.runner(**changes)
            with (
                self.subTest(changes=changes),
                self.assertRaises(install.NotApplicable),
            ):
                _ = install.install(self.index, self.blobs, self.names, runner)
        self.assert_nothing_written()

    def test_populated_store_is_not_applicable(self) -> None:
        """The installer never merges into a store it did not create."""
        (self.home / "hooks" / "python-existing").mkdir(parents=True)
        with self.assertRaises(install.NotApplicable):
            _ = self.install()

    def test_store_that_records_a_bundle_is_not_applicable(self) -> None:
        """A record already there, of any kind, is another install's."""
        (self.home / MANIFEST_NAME).mkdir(parents=True)
        with self.assertRaises(install.NotApplicable):
            _ = self.install()
        self.assertFalse((self.home / "hooks").exists())

    def test_failure_to_record_undoes_the_install(self) -> None:
        """Environments without a record are not left behind.

        Whether the record cannot be written or cannot be published,
        the store ends with neither the environments nor a record.
        """
        failure = PermissionError("read-only")
        for target, name in ((Path, "write_text"), (os, "link")):
            with (
                self.subTest(step=name),
                mock.patch.object(target, name, side_effect=failure),
                self.assertRaises(install.InstallError),
            ):
                _ = self.install()
            self.assert_nothing_written()
            self.assertFalse((self.home / "hooks").exists())
            self.assertFalse((self.home / MANIFEST_NAME).exists())

    def test_another_writers_record_is_kept(self) -> None:
        """A record that appears during the install is not replaced."""
        theirs = self.home / MANIFEST_NAME

        def intrude(home: Path) -> None:
            self.assertEqual(home, self.home)
            _ = theirs.write_text("theirs")

        with (
            mock.patch.object(install, "require_empty", intrude),
            self.assertRaises(install.InstallError),
        ):
            _ = self.install()
        self.assertEqual(theirs.read_text(), "theirs")
        entries = sorted(path.name for path in self.home.iterdir())
        self.assertEqual(entries, [".lock", MANIFEST_NAME])

    def test_undo_leaves_another_writers_files(self) -> None:
        """A collision removes what this install placed, and nothing else.

        Something fills an environment's directory after the store was
        found empty. The install fails on it, and the other writer's
        file, in the directory this install wanted, is still there.
        """
        theirs = self.home / "hooks" / ENV_DIR / "theirs"

        def intrude(home: Path) -> None:
            theirs.parent.mkdir(parents=True)
            _ = theirs.write_text("not from a bundle")
            self.assertEqual(home, self.home)

        with (
            mock.patch.object(install, "require_empty", intrude),
            self.assertRaises(install.InstallError),
        ):
            _ = self.install()
        self.assertEqual(theirs.read_text(), "not from a bundle")
        left = sorted(
            str(path.relative_to(self.home))
            for path in self.home.rglob("*")
            if not path.is_dir()
        )
        self.assertEqual(left, [".lock", f"hooks/{ENV_DIR}/theirs"])
        self.assertFalse((self.home / "tools").exists())

    def test_staging_directory_is_always_removed(self) -> None:
        """Nothing but the store's own directories and record remain."""
        _ = self.install()
        entries = sorted(path.name for path in self.home.iterdir())
        expected = [".lock", MANIFEST_NAME, "hooks", "repos", "tools"]
        self.assertEqual(entries, sorted(expected))

    def test_store_is_locked_while_it_changes(self) -> None:
        """prek's own lock is held from the emptiness check to the last move.

        prek takes this lock before it writes to its store, so while it
        is held nothing prek does can land in a group between that
        group's move and an undo.
        """
        held: list[bool] = []
        check, publish = install.require_empty, install.publish

        def is_held() -> bool:
            descriptor = os.open(self.home / ".lock", os.O_RDWR)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            finally:
                os.close(descriptor)
            return False

        def checking(home: Path) -> None:
            held.append(is_held())
            check(home)

        def publishing(
            staging: Path, home: Path, placed: Sequence[tuple[str, str]], index: str
        ) -> None:
            publish(staging, home, placed, index)
            held.append(is_held())

        with (
            mock.patch.object(install, "require_empty", checking),
            mock.patch.object(install, "publish", publishing),
        ):
            _ = self.install()
        self.assertEqual(held, [True, True])
        self.assertFalse(is_held())

    def test_blob_with_an_impossible_timestamp(self) -> None:
        """A time no clock produced is refused before it reaches the disk."""
        member = "/".join((*_PLANTED, "late"))
        for mtime in (10**30, -1):
            with self.subTest(mtime=mtime):
                name = self.planted(self.hostile().file(member, mtime=mtime))
                with self.assertRaisesRegex(install.InstallError, "out of range"):
                    _ = self.install(name)
                self.assert_nothing_written()

    def test_blob_the_index_does_not_name(self) -> None:
        """A blob the index does not name is not installed."""
        with self.assertRaisesRegex(install.InstallError, "no such blob"):
            _ = self.install("0" * 64 + ".tar")
        self.assert_nothing_written()

    def test_altered_blob(self) -> None:
        """A blob must hash to its name."""
        with (self.blobs / self.names[0]).open("ab") as handle:
            _ = handle.write(b"\0" * 512)
        with self.assertRaisesRegex(install.InstallError, "does not match"):
            _ = self.install()
        self.assert_nothing_written()

    def test_blob_writing_outside_its_group(self) -> None:
        """A blob may write the one group the index gives it."""
        for member in (f"hooks/{ENV_DIR}/bin/planted", "tools/python/planted"):
            with self.subTest(member=member):
                name = self.planted(self.hostile().file(member))
                with self.assertRaisesRegex(install.InstallError, "outside"):
                    _ = self.install(name)
                self.assert_nothing_written()

    def test_blob_with_an_escaping_link(self) -> None:
        """The installer applies the link rule itself."""
        link = "/".join((*_PLANTED, "escape"))
        name = self.planted(self.hostile().link(link, "/etc/passwd"))
        with self.assertRaisesRegex(install.InstallError, "link target"):
            _ = self.install(name)
        self.assert_nothing_written()

    def test_blob_with_a_link_that_climbs_through_another(self) -> None:
        """A target that leaves the store by way of a second link."""
        prefix = "/".join(_PLANTED)
        tar = self.hostile().link(f"{prefix}/alias", f"{self.home}/tools")
        name = self.planted(tar.link(f"{prefix}/escape", "alias/../../outside"))
        with self.assertRaisesRegex(install.InstallError, "climbs after descending"):
            _ = self.install(name)
        self.assert_nothing_written()


class DefaultStoreTest(unittest.TestCase):
    """The store a lint job installs into is the one prek will read."""

    def store(self, **environ: str) -> Path:
        """Resolve the store for a runner whose home is /home/runner."""
        return install.default_store({"HOME": "/home/runner", **environ})

    def test_prek_home_wins(self) -> None:
        """PREK_HOME is the store, whatever the cache directory."""
        found = self.store(PREK_HOME="/srv/prek", XDG_CACHE_HOME="/tmp/cache")
        self.assertEqual(found, Path("/srv/prek"))

    def test_prek_home_with_a_tilde(self) -> None:
        """prek expands a leading ~ in PREK_HOME, and so does this."""
        self.assertEqual(self.store(PREK_HOME="~/p"), Path("/home/runner/p"))

    def test_absolute_cache_home(self) -> None:
        """Without PREK_HOME, an absolute XDG_CACHE_HOME holds the store."""
        found = self.store(XDG_CACHE_HOME="/tmp/cache")
        self.assertEqual(found, Path("/tmp/cache/prek"))

    def test_default_cache(self) -> None:
        """Unset, empty or relative, the cache directory is ~/.cache."""
        expected = Path("/home/runner/.cache/prek")
        for environ in ({}, {"XDG_CACHE_HOME": ""}, {"XDG_CACHE_HOME": "cache"}):
            with self.subTest(environ=environ):
                self.assertEqual(self.store(**environ), expected)


if __name__ == "__main__":
    _ = unittest.main()
