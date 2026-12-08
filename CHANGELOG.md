# Changelog — `ecosystem-core` (`ECOSYSTEM_CONTRACT`)

All notable changes to the cross-suite interoperability contract and its immutable core validator are documented in this file under [Semantic Versioning](https://semver.org/).

## [1.3.0] - 2026-11-25
### Added (Additive, Backward-Compatible MINOR Bump)
- **§4.4 Canonical Tier-A CPU Scanner CLI & JSON Envelope Contract:** Standardizes positional + `--target`/`--root`, `--format json|sarif`, `--json-out`/`--json-output`, `--sarif-out`/`--sarif-output`, fail-closed exit codes (`0` clean, `1` MAJOR, `2` BLOCKER, `3` tool/usage error), and flat top-level JSON envelope (`schema_version`, `suite_id`, `scanner`, `scanner_version`, `evidence_tier`, `exit_code`, `duration_ms`, `files_scanned`, `files_skipped`, `counts`, `findings`).
- **Live Tier-A Conformance Gate in `ecosystem_core_validator.py` (`v1.3.0`):** Automatically executes every suite's installed `pre_scanner` with both `--target/--json-out` and positional `<target> --format json` to enforce §4.4 mechanically across all current and future suites.

## [1.2.0] - 2026-11-22
### Added (Additive, Backward-Compatible MINOR Bump)
- **§8.1 Universal Anti-Self-Auditing & Tamper Protection Invariant:** Prohibits Clean-Room auditors from declaring write/edit tools in `allowed-tools` and forbids acting builder agents from silently mutating `validators/`, `evals/`, `rules.yaml`, or audit logs.
- **§5.2.1 Canonical Clean-Room Auditor `rules.yaml` Schema & `UNVERIFIED_SOURCE` Discipline:** Standardizes portable fields (`id`, `canonical_id`, `name`, `severity`, `engineer_slug`/`architect_slug`/`authority_slug`, `invariant_id`, `source_id`, `non_sast_rationale`/`non_cpu_rationale`, `diff_inspection_protocol`/`artifact_inspection_protocol`, `false_positive_exemption`, `mandatory_remediation`, `cross_model_recommended`) and mandates explicit `UNVERIFIED_SOURCE` labeling for any unverified citation while keeping severity weighting domain-flexible.
- **§8.2 Immutable Version-Pinned `ecosystem_core_validator.py` (`v1.2.0`):** Extracted domain-specific HTML checks out of the core validator so `ecosystem_core_validator.py` is 100% domain-neutral, thin, standalone-executable, and SHA-256 pinned via `validators/CORE_VALIDATOR.sha256`.
- **§6.2 Explicit Nested `adapters/` Mandate:** Codified `adapters/{antigravity,claude-code,codex-chatgpt,cursor,deepseek-harness,windsurf-devin}/` + `adapters/install.sh` directly in the contract.
- **`sync_core.sh`:** One-command propagation + `--check` immutability verification across all local suite repositories and research hubs.

## [1.1.0] - 2026-11-21
- Established 5-suite SDLC Exclusive Ownership Matrix, CPU-first evidence tiers, fail-closed missing-tool gates, `--mode director-only` anti-recursive-discovery rules, `Verdict Envelope v1.1.0`, and `<= 25 KB` operational context budget.
