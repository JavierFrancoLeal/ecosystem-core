#!/usr/bin/env python3
"""Deterministic self-tests for ecosystem_core_validator.py v1.2.0."""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_DIR / "validators"))
import ecosystem_core_validator as core  # noqa: E402


def test_rules_yaml_valid_and_invalid() -> None:
    suite_data = {"suite_id": "security-governance"}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        aud_dir = root / "committee" / "auditors" / "auditor-authz-intent"
        aud_dir.mkdir(parents=True)
        # 1. Valid canonical rules.yaml passes
        (aud_dir / "rules.yaml").write_text(
            """clean_room_required: true
rules:
  - id: "authz-01"
    canonical_id: "security-governance:auditor-authz-intent:authz-01"
    name: "Missing tenant ownership check"
    severity: "BLOCKER"
    engineer_slug: "saltzer-schroeder"
    invariant_id: "saltzer-schroeder-inv-01"
    source_id: "SRC-SALTZER-1975"
    non_sast_rationale: "SAST sees valid ORM call without semantic tenant predicate."
    diff_inspection_protocol: "Inspect route handler queries for caller tenant filter."
    false_positive_exemption: "Explicitly public catalog endpoints."
    mandatory_remediation: "Bind query to authenticated tenant_id."
    cross_model_recommended: true
""",
            encoding="utf-8",
        )
        ok, errs = core.check_auditor_rules_and_citations(root, suite_data)
        assert ok, f"Expected valid rules.yaml to pass, got: {errs}"

        # 2. Invalid placeholder source_id + missing cross_model_recommended fails
        (aud_dir / "rules.yaml").write_text(
            """clean_room_required: true
rules:
  - id: "authz-01"
    canonical_id: "wrong-suite:auditor-authz-intent:authz-01"
    name: "Bad rule"
    severity: "BLOCKER"
    engineer_slug: "saltzer-schroeder"
    invariant_id: "saltzer-schroeder-inv-01"
    source_id: "TBD"
    non_sast_rationale: "reason"
    diff_inspection_protocol: "proto"
    false_positive_exemption: "none"
    mandatory_remediation: "fix"
    cross_model_recommended: false
""",
            encoding="utf-8",
        )
        ok, errs = core.check_auditor_rules_and_citations(root, suite_data)
        assert not ok, "Expected invalid rules.yaml to fail"
        assert any("canonical_id" in e for e in errs)
        assert any("source_id" in e for e in errs)
        assert any("cross_model_recommended" in e for e in errs)


        # 3. Missing schema_version on conjunctive_gate / non-legacy MUST NOT downgrade silently; example.invalid rejected
        (aud_dir / "rules.yaml").write_text(
            """rules:
  - id: "authz-01"
    name: "Missing schema_version rule"
    severity: "BLOCKER"
    source_id: "https://example.invalid/paper"
    mandatory_remediation: "fix"
""",
            encoding="utf-8",
        )
        ok, errs = core.check_auditor_rules_and_citations(root, {"suite_id": "security-governance", "synthesis_mode": "conjunctive_gate"})
        assert not ok and any("canonical_id" in e for e in errs) and any("example.invalid" in e for e in errs)


def test_anti_self_auditing_and_pin() -> None:
    suite_data = {"suite_id": "security-governance"}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        val_dir = root / "validators"
        val_dir.mkdir(parents=True)
        vcopy = val_dir / "ecosystem_core_validator.py"
        shutil.copy2(CORE_DIR / "validators" / "ecosystem_core_validator.py", vcopy)

        # 0. Missing CORE_VALIDATOR.sha256 MUST fail closed
        ok, errs = core.check_anti_self_auditing_integrity(root, suite_data)
        assert not ok and any("Missing mandatory validators/CORE_VALIDATOR.sha256" in e for e in errs), f"Expected missing-pin fail, got {errs}"

        good_hash = hashlib.sha256(vcopy.read_bytes()).hexdigest()
        (val_dir / "CORE_VALIDATOR.sha256").write_text(f"{good_hash}  ecosystem_core_validator.py\n", encoding="utf-8")

        # 1. Clean read-only auditor + matching pin passes
        aud_dir = root / "committee" / "auditors" / "auditor-agentic-abuse"
        aud_dir.mkdir(parents=True)
        (aud_dir / "AUDITOR.md").write_text(
            "---\nname: auditor-agentic-abuse\nallowed-tools: Read Grep Glob\n---\n# Auditor\n",
            encoding="utf-8",
        )
        ok, errs = core.check_anti_self_auditing_integrity(root, suite_data)
        assert ok, f"Expected clean read-only auditor + valid pin to pass, got: {errs}"

        # 2. Missing/malformed frontmatter on AUDITOR.md MUST fail closed
        (aud_dir / "AUDITOR.md").write_text("# No frontmatter here\n", encoding="utf-8")
        ok, errs = core.check_anti_self_auditing_integrity(root, suite_data)
        assert not ok and any("missing or malformed YAML frontmatter" in e for e in errs), f"Expected frontmatter fail, got {errs}"

        # 3. Auditor declaring write_file fails
        (aud_dir / "AUDITOR.md").write_text(
            "---\nname: auditor-agentic-abuse\nallowed-tools: Read write_file Edit\n---\n# Auditor\n",
            encoding="utf-8",
        )
        ok, errs = core.check_anti_self_auditing_integrity(root, suite_data)
        assert not ok and any("forbidden write/edit tools" in e for e in errs), f"Expected write-tool fail, got {errs}"

        # 4. Tampered validator fails pin check
        (aud_dir / "AUDITOR.md").write_text("---\nname: auditor-agentic-abuse\nallowed-tools: Read\n---\n", encoding="utf-8")
        vcopy.write_text(vcopy.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
        ok, errs = core.check_anti_self_auditing_integrity(root, suite_data)
        assert not ok and any("drift/tamper detected" in e for e in errs), f"Expected tamper fail, got {errs}"


if __name__ == "__main__":
    test_rules_yaml_valid_and_invalid()
    test_anti_self_auditing_and_pin()
    print("ALL ECOSYSTEM-CORE v1.2.0 SELF-TESTS PASSED!")
