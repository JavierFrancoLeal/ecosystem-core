# `ecosystem-core` — Single Source of Truth for Post-AI Governance Suites

This repository holds the **normative interoperability contract** (`ECOSYSTEM_CONTRACT.md`) and its **immutable, version-pinned conformance validator** (`validators/ecosystem_core_validator.py`) shared across all suites (`best-ui-ux-designers`, `best-security-governance-architects`, and sibling suites).

## How Cross-Suite Discoveries Transfer Durably

1. **Promote Once:** When a domain-neutral invariant is field-proven in any suite, bump `ECOSYSTEM_CONTRACT.md`, `CHANGELOG.md`, and `validators/ecosystem_core_validator.py` together under SemVer.
2. **Pin Immutably:** Regenerate `validators/CORE_VALIDATOR.sha256` (done automatically by `./sync_core.sh --rehash`). Suites MUST NEVER manually edit their local copy of `ecosystem_core_validator.py`.
3. **Sync Everywhere in One Command:**
   ```bash
   ./sync_core.sh            # Sync contract + frozen validator + sha256 pin into all suites & run CI checks
   ./sync_core.sh --check    # Verify zero drift / zero tampering across all synced suites (CI mode)
   ```

## Design Rules
- **Prose is normative; validator is executable conformance.**
- **Keep `ecosystem_core_validator.py` thin and 100% domain-neutral.** All domain-specific checks (HTML fixtures, SARIF/CWE schemas, pricing benchmarks) belong in each suite's own `validators/validate_repo.py`.
