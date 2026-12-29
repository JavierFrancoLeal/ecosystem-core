#!/usr/bin/env python3
"""Unit tests for ecosystem-core/tools/run_pr_governance.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent.parent / "tools" / "run_pr_governance.py"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_temp_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


class TestRunPrGovernance(unittest.TestCase):
    def test_out_of_scope_docs_only_diff_ships_and_marks_skipped(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-gov-docs-") as tmp:
            repo = _init_temp_repo(Path(tmp))
            (repo / "README.md").write_text("# Sample\nUpdated docs.\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "docs update")

            proc = subprocess.run(
                [sys.executable, str(RUNNER), "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "SHIP")
            self.assertEqual(data["head_sha"], _git(repo, "rev-parse", "HEAD"))
            for sid in ("verification-eval", "ui-ux", "security-governance"):
                self.assertEqual(data["suites"][sid]["status"], "OUT_OF_SCOPE_SKIPPED")

    def test_tsx_icon_button_defect_rejected_and_other_suites_scoped(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-gov-tsx-") as tmp:
            repo = _init_temp_repo(Path(tmp))
            (repo / "Modal.tsx").write_text(
                'export function Modal() { return <button id="close">✕</button>; }\n',
                encoding="utf-8",
            )
            _git(repo, "add", "Modal.tsx")
            _git(repo, "commit", "-m", "add modal")

            proc = subprocess.run(
                [sys.executable, str(RUNNER), "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "REJECT")
            self.assertEqual(data["suites"]["ui-ux"]["status"], "TOOL_VERIFIED")
            self.assertEqual(data["suites"]["verification-eval"]["status"], "OUT_OF_SCOPE_SKIPPED")
            cids = [f["canonical_id"] for f in data["findings"]]
            self.assertIn("ui-ux:cpu-scanner:CPU-A11Y-ICON-BTN", cids)

    def test_all_skipped_junit_fails_closed_exit_3(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-gov-junit-") as tmp:
            root = Path(tmp)
            repo = _init_temp_repo(root)
            (repo / "test_ok.py").write_text("def test_math():\n    assert 1 + 1 == 2\n", encoding="utf-8")
            _git(repo, "add", "test_ok.py")
            _git(repo, "commit", "-m", "add clean test")

            junit = root / "all_skipped.xml"
            junit.write_text(
                '<testsuite name="u" tests="1" failures="0" errors="0" skipped="1">'
                '<testcase classname="t" name="test_skip"><skipped message="no env"/></testcase>'
                '</testsuite>',
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable, str(RUNNER),
                    "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD",
                    "--junit", str(junit),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "ITERATE")
            self.assertTrue(data["ship_prohibited"])
            self.assertIn("verification-eval:JUNIT_UNVERIFIED_FAIL_CLOSED", data["unverified_reasons"])

    def test_semantic_auditor_three_distinct_states_finding_clean_runner_failed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-gov-sem-") as tmp:
            repo = _init_temp_repo(Path(tmp))
            (repo / "test_calc.py").write_text("def test_calc():\n    assert 2 + 2 == 4\n", encoding="utf-8")
            _git(repo, "add", "test_calc.py")
            _git(repo, "commit", "-m", "add test")

            # 1. CLEAN state
            clean_cmd = f'{sys.executable} -c \'import json; print(json.dumps({{"auditor":"auditor-test-integrity","status":"CLEAN","findings":[]}}))\''
            p_clean = subprocess.run(
                [
                    sys.executable, str(RUNNER), "--repo", str(repo),
                    "--semantic", "--semantic-cmd", clean_cmd,
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(p_clean.returncode, 0, p_clean.stdout + p_clean.stderr)
            d_clean = json.loads(p_clean.stdout)
            self.assertEqual(d_clean["semantic_audit"]["status"], "CLEAN")
            self.assertEqual(d_clean["verdict"], "SHIP")

            # 2. FINDING state (MAJOR -> exit 1)
            finding_payload = {
                "auditor": "auditor-test-integrity",
                "status": "FINDING",
                "findings": [{
                    "canonical_id": "verification-eval:auditor-test-integrity:testint-02",
                    "severity": "MAJOR",
                    "file": "test_calc.py",
                    "line": 1,
                    "message": "Mocked boundary test omits real contract verification.",
                }],
            }
            find_cmd = f"{sys.executable} -c 'import json; print({json.dumps(json.dumps(finding_payload))})'"
            p_find = subprocess.run(
                [
                    sys.executable, str(RUNNER), "--repo", str(repo),
                    "--semantic", "--semantic-cmd", find_cmd,
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(p_find.returncode, 1, p_find.stdout + p_find.stderr)
            d_find = json.loads(p_find.stdout)
            self.assertEqual(d_find["semantic_audit"]["status"], "FINDING")
            self.assertEqual(d_find["verdict"], "ITERATE")

            # 3. RUNNER_FAILED state (MUST fail closed with exit 3, NEVER silently CLEAN!)
            fail_cmd = f"{sys.executable} -c 'import sys; sys.stderr.write(\"boom\"); sys.exit(1)'"
            p_fail = subprocess.run(
                [
                    sys.executable, str(RUNNER), "--repo", str(repo),
                    "--semantic", "--semantic-cmd", fail_cmd,
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(p_fail.returncode, 3, p_fail.stdout + p_fail.stderr)
            d_fail = json.loads(p_fail.stdout)
            self.assertEqual(d_fail["semantic_audit"]["status"], "RUNNER_FAILED")
            self.assertTrue(d_fail["ship_prohibited"])
            self.assertEqual(d_fail["verdict"], "ITERATE")

            # 4. Schema contradiction (FINDING with 0 findings) MUST fail closed as RUNNER_FAILED (exit 3), NEVER CLEAN
            contra_cmd = f'{sys.executable} -c \'import json; print(json.dumps({{"auditor":"auditor-test-integrity","status":"FINDING","findings":[]}}))\''
            p_contra = subprocess.run(
                [
                    sys.executable, str(RUNNER), "--repo", str(repo),
                    "--semantic", "--semantic-cmd", contra_cmd,
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(p_contra.returncode, 3, p_contra.stdout + p_contra.stderr)
            d_contra = json.loads(p_contra.stdout)
            self.assertEqual(d_contra["semantic_audit"]["status"], "RUNNER_FAILED")
            self.assertTrue(d_contra["ship_prohibited"])

    def test_failing_junit_rejects_with_exit_2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-gov-junit-fail-") as tmp:
            root = Path(tmp)
            repo = _init_temp_repo(root)
            (repo / "test_ok.py").write_text("def test_math():\n    assert 1 + 1 == 2\n", encoding="utf-8")
            _git(repo, "add", "test_ok.py")
            _git(repo, "commit", "-m", "add test")

            junit = root / "failing.xml"
            junit.write_text(
                '<testsuite name="u" tests="1" failures="1" errors="0">'
                '<testcase classname="t" name="test_fail"><failure message="boom"/></testcase>'
                '</testsuite>',
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable, str(RUNNER),
                    "--repo", str(repo), "--base", "HEAD~1", "--head", "HEAD",
                    "--junit", str(junit),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "REJECT")
            self.assertTrue(data["ship_prohibited"])
            self.assertGreaterEqual(data["counts"]["blocker"], 1)


if __name__ == "__main__":
    unittest.main()
