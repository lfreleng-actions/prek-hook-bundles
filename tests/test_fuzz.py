# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Replay fuzz seeds and verify each harness oracle has a negative control."""

from __future__ import annotations

import subprocess
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hookbundles.plan import declarations, load_yaml
from tests.fuzz import fuzz_archive, fuzz_configs, fuzz_markers

_ROOT = Path(__file__).resolve().parents[1]


class FuzzReplayTest(unittest.TestCase):
    """Every seed runs through its target without importing Atheris."""

    def test_archive_seeds_and_oracle(self) -> None:
        for seed in fuzz_archive.SEEDS:
            with self.subTest(seed_length=len(seed)):
                fuzz_archive.test_one_input(seed)
        wrong = [fuzz_archive.Accepted("../outside", b"0", "", 0o7777)]
        with self.assertRaises(AssertionError):
            fuzz_archive.assert_archive_contract(wrong)
        archive_root = "hooks/python-" + "a" * 20
        chained_escape = [
            fuzz_archive.Accepted(
                f"{archive_root}/alias",
                tarfile.SYMTYPE,
                "../../tools",
                0o777,
            ),
            fuzz_archive.Accepted(
                f"{archive_root}/alias/escape",
                tarfile.SYMTYPE,
                "../../../tools",
                0o777,
            ),
        ]
        with self.assertRaises(AssertionError):
            fuzz_archive.assert_archive_contract(chained_escape)
        future_timestamp = [
            fuzz_archive.Accepted(
                f"{archive_root}/bin/future",
                tarfile.REGTYPE,
                "",
                0o644,
                8589934593,
            )
        ]
        with self.assertRaises(AssertionError):
            fuzz_archive.assert_archive_contract(future_timestamp)

    def test_marker_seeds_and_oracle(self) -> None:
        for seed in fuzz_markers.SEEDS:
            with self.subTest(seed_length=len(seed)):
                fuzz_markers.test_one_input(seed)
        with self.assertRaises(AssertionError):
            fuzz_markers.assert_marker_contract([])

    def test_config_seeds_and_oracle(self) -> None:
        for seed in fuzz_configs.SEEDS:
            with self.subTest(seed_length=len(seed)):
                fuzz_configs.test_one_input(seed)
        accepted_seeds = (
            (
                fuzz_configs.LOCAL_SEED,
                ("local", "", "python", ("setuptools>=70",)),
                "local-tool",
            ),
            (
                fuzz_configs.REMOTE_SEED,
                (
                    "https://example.invalid/hooks",
                    "a" * 40,
                    "python",
                    ("click>=8",),
                ),
                "remote-tool",
            ),
        )
        for seed, expected_key, expected_hook in accepted_seeds:
            with self.subTest(seed=expected_hook):
                result = declarations(load_yaml(seed.decode("utf-8")))
                fuzz_configs.assert_config_contract(result)
                found, notes = result
                self.assertEqual(notes, [])
                self.assertEqual(
                    [(key, name) for key, name, _ in found],
                    [(expected_key, expected_hook)],
                )
        wrong_key: tuple[str, str, str, tuple[str, ...]] = (
            "https://example.invalid/hooks",
            "bad-revision",
            "",
            (),
        )
        wrong_declaration: tuple[object, object, object] = (
            wrong_key,
            "hook",
            {},
        )
        wrong: tuple[list[object], list[object]] = ([wrong_declaration], [])
        with self.assertRaises(AssertionError):
            fuzz_configs.assert_config_contract(wrong)

    def test_config_fuzzer_fails_when_yaml_is_unavailable(self) -> None:
        with patch.object(
            fuzz_configs,
            "load_yaml",
            side_effect=ModuleNotFoundError("PyYAML is unavailable"),
        ) as load_yaml:
            with self.assertRaisesRegex(ModuleNotFoundError, "PyYAML is unavailable"):
                fuzz_configs.main()
        load_yaml.assert_called_once_with("null")

    def test_only_harnesses_match_atheris_discovery(self) -> None:
        if not (_ROOT / ".git").exists():
            self.skipTest("Git metadata is unavailable")
        completed = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.py"],
            cwd=_ROOT,
            check=True,
            capture_output=True,
        )
        needle = b"import " + b"atheris"
        discovered = {
            path.decode()
            for path in completed.stdout.split(b"\0")
            if path and needle in (_ROOT / path.decode()).read_bytes()
        }
        expected = {
            "tests/fuzz/fuzz_archive.py",
            "tests/fuzz/fuzz_markers.py",
            "tests/fuzz/fuzz_configs.py",
        }
        self.assertEqual(discovered, expected)


if __name__ == "__main__":
    _ = unittest.main()
