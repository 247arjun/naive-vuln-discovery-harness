from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

from naivediscoveryharness.runner import HarnessError, RunConfig, run_discovery


FAKE_COPILOT = r'''#!/usr/bin/env python3
import json
import sys
from pathlib import Path

arguments = sys.argv[1:]
if "--version" in arguments:
    print("GitHub Copilot CLI test-version")
    raise SystemExit(0)

def value(flag):
    return arguments[arguments.index(flag) + 1]

workspace = Path(value("-C"))
repository = workspace / "repository"
inventory = workspace / "inventory"
assert repository.exists() or inventory.exists()
if repository.exists():
    assert (repository / "app.py").is_file()
    assert not (repository / ".git").exists()
    assert not (repository / ".naivediscoveryharness-runs").exists()
if inventory.exists():
    assert (inventory / "resources.json").is_file()

Path(value("--share")).write_text("session transcript\n", encoding="utf-8")
Path(value("--usage-output-file")).write_text('{"requests": 1}\n', encoding="utf-8")
log_dir = Path(value("--log-dir"))
log_dir.mkdir()
(log_dir / "arguments.json").write_text(json.dumps(arguments), encoding="utf-8")
print("# Findings\n\nNo findings in fake run.")
'''


class RunnerTests(unittest.TestCase):
    def test_run_captures_report_and_uses_naive_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = root / "source"
            repository.mkdir()
            (repository / "app.py").write_text("print('hello')\n", encoding="utf-8")
            (repository / ".git").mkdir()
            prior_runs = repository / ".naivediscoveryharness-runs"
            prior_runs.mkdir()
            (prior_runs / "old-report.md").write_text("old finding\n", encoding="utf-8")
            inventory = root / "inventory"
            inventory.mkdir()
            (inventory / "resources.json").write_text("{}\n", encoding="utf-8")
            fake_copilot = root / "copilot"
            fake_copilot.write_text(FAKE_COPILOT, encoding="utf-8")
            fake_copilot.chmod(0o700)

            result = run_discovery(
                RunConfig(
                    repository=repository,
                    inventory=inventory,
                    output_dir=root / "runs",
                    model="test-model",
                    timeout_seconds=10,
                    copilot_command=str(fake_copilot),
                )
            )

            self.assertEqual(result.returncode, 0)
            self.assertFalse(result.timed_out)
            self.assertIn("No findings in fake run", result.report)
            self.assertTrue((result.run_dir / "session.md").is_file())
            self.assertTrue((result.run_dir / "usage.json").is_file())
            self.assertEqual(stat.S_IMODE(result.run_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((result.run_dir / "report.md").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((result.run_dir / "session.md").stat().st_mode), 0o600)

            metadata = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["model"], "test-model")
            self.assertEqual(metadata["copilot_version_before"], "GitHub Copilot CLI test-version")
            self.assertNotIn("copilot_version_required", metadata)

            arguments = json.loads(
                (result.run_dir / "copilot-logs" / "arguments.json").read_text(encoding="utf-8")
            )
            self.assertIn("--no-custom-instructions", arguments)
            self.assertIn("skills=off", arguments)
            self.assertIn("--disable-builtin-mcps", arguments)
            available_tools = arguments.index("--available-tools")
            self.assertEqual(arguments[available_tools + 1 : available_tools + 4], ["view", "grep", "glob"])
            self.assertNotIn("--mode", arguments)
            self.assertNotIn("--no-auto-update", arguments)

    def test_allows_repository_without_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = root / "source"
            repository.mkdir()
            (repository / "app.py").write_text("print('hello')\n", encoding="utf-8")
            fake_copilot = root / "copilot"
            fake_copilot.write_text(FAKE_COPILOT, encoding="utf-8")
            fake_copilot.chmod(0o700)

            result = run_discovery(
                RunConfig(
                    repository=repository,
                    output_dir=root / "runs",
                    copilot_command=str(fake_copilot),
                )
            )

            metadata = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertIsNone(metadata["inventory"])
            self.assertNotIn("./inventory", metadata["prompt"])

    def test_allows_inventory_without_repository(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inventory = root / "inventory"
            inventory.mkdir()
            (inventory / "resources.json").write_text("{}\n", encoding="utf-8")
            fake_copilot = root / "copilot"
            fake_copilot.write_text(FAKE_COPILOT, encoding="utf-8")
            fake_copilot.chmod(0o700)

            result = run_discovery(
                RunConfig(
                    inventory=inventory,
                    output_dir=root / "runs",
                    copilot_command=str(fake_copilot),
                )
            )

            metadata = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertIsNone(metadata["repository"])
            self.assertIsNone(metadata["git"])
            self.assertNotIn("./repository", metadata["prompt"])

    def test_requires_at_least_one_input(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(HarnessError, "at least one"):
                run_discovery(RunConfig(output_dir=Path(temporary) / "runs"))

    def test_rejects_symlink_that_escapes_repository(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = root / "source"
            repository.mkdir()
            (repository / "outside").symlink_to(Path("..") / "outside.txt")
            (root / "outside.txt").write_text("secret\n", encoding="utf-8")
            inventory = root / "inventory.json"
            inventory.write_text("{}\n", encoding="utf-8")
            fake_copilot = root / "copilot"
            fake_copilot.write_text(FAKE_COPILOT, encoding="utf-8")
            fake_copilot.chmod(0o700)

            with self.assertRaisesRegex(HarnessError, "symlink escapes"):
                run_discovery(
                    RunConfig(
                        repository=repository,
                        inventory=inventory,
                        output_dir=root / "runs",
                        copilot_command=str(fake_copilot),
                    )
                )


if __name__ == "__main__":
    unittest.main()