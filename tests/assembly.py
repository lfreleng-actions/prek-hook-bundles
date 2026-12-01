# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""A test case that assembles a bundle from archives built by hand.

The archives stand in for what the sandbox saves: the base stage's
export, and one archive for each build. A test writes a build's
archive member by member, as a hostile container might, and reads
back what the assembler made of it.
"""

from __future__ import annotations

import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, override

from hookbundles import assemble, values
from hookbundles.plan import Plan
from tests import fixtures
from tests.fixtures import ENV_DIR, HOME, SEED_DIR, Tar, marker

if TYPE_CHECKING:
    from collections.abc import Callable

    from hookbundles.plan import Unit

    Extend = Callable[[Tar], Tar]


def add_file(name: str, data: bytes = b"x", mode: int = 0o644) -> Extend:
    """Return a step adding a file to a build's archive."""

    def extend(tar: Tar) -> Tar:
        return tar.file(name, data, mode)

    return extend


def add_link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> Extend:
    """Return a step adding a link to a build's archive."""

    def extend(tar: Tar) -> Tar:
        return tar.link(name, target, kind)

    return extend


def add_environment(directory: str, content: bytes) -> Extend:
    """Return a step adding a second environment to a build's archive."""

    def extend(tar: Tar) -> Tar:
        return fixtures.environment(tar, directory, content)

    return extend


class Case(unittest.TestCase):
    """A work directory holding a base export, and helpers to assemble."""

    work: Path = Path()
    out: Path = Path()

    @override
    def setUp(self) -> None:
        """Create the work directory with a sound base export."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name) / "work"
        self.out = Path(temporary.name) / "out"
        fixtures.base(self.work)

    def archive(
        self,
        unit: Unit,
        content: bytes | None = None,
        *steps: Extend,
        build: int = 0,
        directory: str = ENV_DIR,
    ) -> None:
        """Write the archive of one of a unit's builds.

        It holds one environment, at directory and with the given
        marker, then whatever the extra steps add. build picks among
        the unit's builds, in the order fixtures.builds gives them.
        """
        target = fixtures.builds(unit)[build]
        tar = Tar(self.work / "builds" / f"{target.uid}.tar").directory("hooks")
        tar = fixtures.environment(tar, directory, content or marker(directory))
        for step in steps:
            tar = step(tar)
        _ = tar.close()

    def assemble(
        self, *units: Unit, record: dict[str, object] | None = None
    ) -> dict[str, object]:
        """Assemble, with every build recorded as built unless record says."""
        return assemble.assemble(
            fixtures.settings(),
            Plan(units=units, notes=(), surveyed=0),
            fixtures.built(*units) if record is None else record,
            self.work,
            assemble.Writer(self.out / "blobs", HOME, 0),
        )

    def entries(self, index: dict[str, object], key: str) -> list[dict[str, object]]:
        """Return an index list as mappings."""
        items = values.sequence(index[key]) or []
        return [values.mapping(item) or {} for item in items]

    def reason(self, unit: Unit, content: bytes | None = None, *steps: Extend) -> str:
        """Assemble a unit whose one build must be skipped; return the reason."""
        self.archive(unit, content, *steps)
        index = self.assemble(unit)
        built = [entry["directory"] for entry in self.entries(index, "environments")]
        self.assertEqual(built, [SEED_DIR])
        (skipped,) = self.entries(index, "skipped")
        return str(skipped["reason"])

    def blob(self, entry: dict[str, object]) -> Path:
        """Return the path of an index entry's blob."""
        return self.out / "blobs" / str(entry["blob"])
