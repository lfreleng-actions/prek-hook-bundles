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
import unittest

from tests import fixtures
from tests.assembly import Case, add_environment
from tests.fixtures import ENV_DIR, OTHER_DIR, SEED_DIR, marker

_EXTRA = ("./core[extra]",)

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


if __name__ == "__main__":
    _ = unittest.main()
