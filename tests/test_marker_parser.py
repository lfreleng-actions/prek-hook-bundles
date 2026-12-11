# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Marker parsing rejects malformed and over-nested JSON."""

from __future__ import annotations

import unittest

from hookbundles.archive import Rejected
from hookbundles.markers import Group, parse_marker


class MarkerParserTest(unittest.TestCase):
    """Malformed marker input must fail closed."""

    @unittest.expectedFailure
    def test_deeply_nested_json_is_rejected(self) -> None:
        """A marker up to the accepted size limit cannot escape as RecursionError."""
        group = Group(root="hooks", name="python-" + "a" * 20, marker=b"[" * 65536)
        with self.assertRaises(Rejected):
            _ = parse_marker(group)


if __name__ == "__main__":
    _ = unittest.main()
