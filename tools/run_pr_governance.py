#!/usr/bin/env python3
"""Unified multi-suite PR governance runner for the Trasunto SDLC Suite Ecosystem (v1.3.0).

Python 3.9+ standard library only (zero external dependencies).
Stages changed files from `<base>..<head>` into a fresh isolated per-run temp directory,
routes only applicable §4.4 Tier-A CPU scanners, distinguishes OUT_OF_SCOPE_SKIPPED vs
ZERO_COVERAGE_ERROR vs TOOL_VERIFIED, optionally executes Clean-Room semantic auditing
(`auditor-test-integrity`) with explicit FINDING / CLEAN / RUNNER_FAILED states, and emits
a single commit-SHA-bound JSON governance envelope.

Exit codes:
  0 - SHIP (0 BLOCKER, 0 MAJOR, all applicable gates verified)
  1 - ITERATE (MAJOR findings present, 0 BLOCKER, no unverified gates)
  2 - REJECT (BLOCKER findings present)
  3 - ITERATE / UNVERIFIED (ZERO_COVERAGE_ERROR, SCANNER_ERROR, JUnit fail-closed, or semantic RUNNER_FAILED)
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

UIUX_EXTS = {".html", ".htm", ".css", ".jsx", ".tsx", ".vue", ".svelte"}
VERIFY_CODE_EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go"}
SEC_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go",
    ".sh", ".bash", ".zsh", ".yml", ".yaml", ".json", ".toml",
    ".tf", ".sql", ".env",
}
VALID_SEVERITIES = {"BLOCKER", "MAJOR", "MINOR"}
ALL_SUITES = ("verification-eval", "ui-ux", "security-governance")

SUITE_SCANNER_RELPATHS: dict[str, tuple[str, str]] = {
    "verification-eval": ("best-verification-eval-engineers", "tools/verify_cpu_scanner.py"),
    "ui-ux": ("best-ui-ux-designers", "tools/uiux_cpu_scanner.py"),
    "security-governance": ("best-security-governance-architects", "tools/sec_cpu_scanner.py"),
}


def _run_git(repo: Path, args: list[str], *, text: bool = True) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=False,
        timeout=30,
    )


def resolve_git_ref(repo: Path, ref: str) -> str:
    proc = _run_git(repo, ["rev-parse", "--verify", ref])
    if proc.returncode != 0:
        raise RuntimeError(f"Unable to resolve git ref '{ref}' in {repo}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def get_changed_files(repo: Path, base_sha: str, head_sha: str) -> list[str]:
    proc = _run_git(repo, ["diff", "--name-only", "--diff-filter=ACMR", base_sha, head_sha])
    if proc.returncode != 0:
        raise RuntimeError(f"git diff failed for {base_sha}..{head_sha}: {proc.stderr.strip()}")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def get_unified_diff(repo: Path, base_sha: str, head_sha: str, max_chars: int = 24000) -> str:
    proc = _run_git(repo, ["diff", "--unified=3", base_sha, head_sha])
    if proc.returncode != 0:
        return ""
    text = proc.stdout
    if len(text) > max_chars:
        return text[:max_chars] + "\n... [DIFF TRUNCATED FOR BOUNDED SEMANTIC CONTEXT] ...\n"
    return text


def _is_test_or_ci_path(relpath: str) -> bool:
    norm = relpath.replace("\\", "/")
    p = Path(norm)
    lower = p.name.lower()
    if norm.startswith(".github/workflows/") and p.suffix.lower() in (".yml", ".yaml"):
        return True
    if p.suffix.lower() not in VERIFY_CODE_EXTS:
        return False
    parts_lower = {part.lower() for part in p.parts[:-1]}
    if parts_lower & {"test", "tests", "__tests__", "spec", "specs"}:
        return True
    if (
        lower.startswith("test_")
        or lower.startswith("test-")
        or "_test." in lower
        or ".test." in lower
        or ".spec." in lower
    ):
        return True
    return False


def filter_in_scope_files(suite_id: str, changed_files: list[str]) -> list[str]:
    matched: list[str] = []
    for rel in changed_files:
        p = Path(rel)
        suf = p.suffix.lower()
        name = p.name
        if suite_id == "ui-ux":
            if suf in UIUX_EXTS:
                matched.append(rel)
        elif suite_id == "verification-eval":
            if _is_test_or_ci_path(rel):
                matched.append(rel)
        elif suite_id == "security-governance":
            if suf in SEC_EXTS or name in ("Dockerfile", ".env") or name.startswith(".env."):
                matched.append(rel)
    return matched


def stage_changed_files(repo: Path, head_sha: str, rel_files: list[str], stage_dir: Path) -> list[str]:
    """Materialize exact `<head_sha>` file blobs into an isolated staging directory."""
    staged: list[str] = []
    for rel in rel_files:
        proc = _run_git(repo, ["show", f"{head_sha}:{rel}"], text=False)
        if proc.returncode != 0:
            continue
        dest = stage_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(proc.stdout)
        staged.append(rel)
    return staged


def _normalize_finding_path(raw_file: str, stage_dir: Path) -> str:
    if not raw_file:
        return "unknown"
    try:
        p = Path(raw_file)
        if p.is_absolute():
            return str(p.resolve().relative_to(stage_dir.resolve()))
    except Exception:
        pass
    stage_prefix = str(stage_dir.resolve()) + os.sep
    if raw_file.startswith(stage_prefix):
        return raw_file[len(stage_prefix):]
    return raw_file


def _extract_files_scanned(payload: dict[str, Any]) -> int:
    if isinstance(payload.get("files_scanned"), int):
        return int(payload["files_scanned"])
    cov = payload.get("scan_coverage")
    if isinstance(cov, dict) and isinstance(cov.get("files_scanned"), int):
        return int(cov["files_scanned"])
    results = payload.get("results")
    if isinstance(results, list):
        return len(results)
    return 0


def run_suite_tier_a(
    suite_id: str,
    suites_root: Path,
    stage_dir: Path,
    in_scope_files: list[str],
    run_tmp: Path,
) -> dict[str, Any]:
    if not in_scope_files:
        return {
            "suite_id": suite_id,
            "status": "OUT_OF_SCOPE_SKIPPED",
            "evidence_tier": "OUT_OF_SCOPE_SKIPPED",
            "files_in_scope": 0,
            "files_scanned": 0,
            "elapsed_ms": 0.0,
            "findings": [],
        }

    repo_name, scanner_rel = SUITE_SCANNER_RELPATHS[suite_id]
    scanner_path = suites_root / repo_name / scanner_rel
    if not scanner_path.is_file():
        return {
            "suite_id": suite_id,
            "status": "SCANNER_ERROR",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "files_in_scope": len(in_scope_files),
            "files_scanned": 0,
            "elapsed_ms": 0.0,
            "error": f"Scanner not found: {scanner_path}",
            "findings": [
                {
                    "canonical_id": f"ecosystem-core:pr-runner:SCANNER_NOT_FOUND",
                    "rule_id": "SCANNER_NOT_FOUND",
                    "suite_id": suite_id,
                    "severity": "MAJOR",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "file": str(scanner_path),
                    "line": 1,
                    "message": f"Required Tier-A scanner missing for suite '{suite_id}'.",
                }
            ],
        }

    # Build a per-suite stage subset containing ONLY this suite's in-scope files
    suite_stage = run_tmp / f"stage_{suite_id}"
    suite_stage.mkdir(parents=True, exist_ok=True)
    for rel in in_scope_files:
        src = stage_dir / rel
        if src.is_file():
            dst = suite_stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    sarif_out = run_tmp / f"{suite_id}.sarif"
    cmd = [sys.executable, str(scanner_path), "--target", str(suite_stage), "--format", "json"]

    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    except Exception as exc:
        return {
            "suite_id": suite_id,
            "status": "SCANNER_ERROR",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "files_in_scope": len(in_scope_files),
            "files_scanned": 0,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "error": str(exc),
            "findings": [
                {
                    "canonical_id": "ecosystem-core:pr-runner:SCANNER_EXECUTION_FAILED",
                    "rule_id": "SCANNER_EXECUTION_FAILED",
                    "suite_id": suite_id,
                    "severity": "MAJOR",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "file": suite_id,
                    "line": 1,
                    "message": f"Tier-A scanner failed for '{suite_id}': {exc}",
                }
            ],
        }

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    if proc.returncode not in (0, 1, 2):
        return {
            "suite_id": suite_id,
            "status": "SCANNER_ERROR",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "files_in_scope": len(in_scope_files),
            "files_scanned": 0,
            "elapsed_ms": elapsed_ms,
            "returncode": proc.returncode,
            "error": (proc.stderr or proc.stdout).strip()[:500],
            "findings": [
                {
                    "canonical_id": "ecosystem-core:pr-runner:SCANNER_EXECUTION_FAILED",
                    "rule_id": "SCANNER_EXECUTION_FAILED",
                    "suite_id": suite_id,
                    "severity": "MAJOR",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "file": suite_id,
                    "line": 1,
                    "message": f"Tier-A scanner exited with unexpected code {proc.returncode}.",
                }
            ],
        }

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {
            "suite_id": suite_id,
            "status": "SCANNER_ERROR",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "files_in_scope": len(in_scope_files),
            "files_scanned": 0,
            "elapsed_ms": elapsed_ms,
            "error": f"Invalid scanner JSON: {exc}",
            "findings": [
                {
                    "canonical_id": "ecosystem-core:pr-runner:SCANNER_INVALID_JSON",
                    "rule_id": "SCANNER_INVALID_JSON",
                    "suite_id": suite_id,
                    "severity": "MAJOR",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "file": suite_id,
                    "line": 1,
                    "message": f"Tier-A scanner returned non-JSON stdout: {exc}",
                }
            ],
        }

    files_scanned = _extract_files_scanned(payload)
    if files_scanned == 0:
        return {
            "suite_id": suite_id,
            "status": "ZERO_COVERAGE_ERROR",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "files_in_scope": len(in_scope_files),
            "files_scanned": 0,
            "elapsed_ms": elapsed_ms,
            "in_scope_sample": in_scope_files[:10],
            "findings": [
                {
                    "canonical_id": "ecosystem-core:pr-runner:ZERO_COVERAGE_ON_IN_SCOPE_DIFF",
                    "rule_id": "ZERO_COVERAGE_ON_IN_SCOPE_DIFF",
                    "suite_id": suite_id,
                    "severity": "MAJOR",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "file": in_scope_files[0],
                    "line": 1,
                    "message": (
                        f"Suite '{suite_id}' had {len(in_scope_files)} in-scope changed file(s) "
                        "but scanned 0 files (fail-closed zero-coverage guard)."
                    ),
                }
            ],
        }

    norm_findings: list[dict[str, Any]] = []
    for f in payload.get("findings", []):
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity", "MAJOR")).upper()
        if sev not in VALID_SEVERITIES:
            sev = "MAJOR"
        raw_file = str(f.get("file") or f.get("file_path") or "unknown")
        norm_findings.append(
            {
                "canonical_id": str(f.get("canonical_id", f"{suite_id}:unknown:{f.get('rule_id', 'UNKNOWN')}")),
                "rule_id": str(f.get("rule_id", "UNKNOWN")),
                "suite_id": suite_id,
                "severity": sev,
                "evidence_tier": str(f.get("evidence_tier", "TOOL_VERIFIED")),
                "file": _normalize_finding_path(raw_file, suite_stage),
                "line": int(f.get("line", 1)),
                "message": str(f.get("message", "")),
            }
        )

    result: dict[str, Any] = {
        "suite_id": suite_id,
        "status": "TOOL_VERIFIED",
        "evidence_tier": "TOOL_VERIFIED",
        "files_in_scope": len(in_scope_files),
        "files_scanned": files_scanned,
        "elapsed_ms": elapsed_ms,
        "findings": norm_findings,
    }
    if sarif_out.is_file():
        result["sarif_path"] = str(sarif_out)
    return result


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if not text:
        raise ValueError("Empty semantic auditor output")
    # Direct parse first
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Fallback: extract fenced ```json ... ``` block or outermost {...}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        obj = json.loads(fenced.group(1))
        if isinstance(obj, dict):
            return obj
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last > first:
        obj = json.loads(text[first : last + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("No valid JSON object found in semantic auditor output")


def run_semantic_auditor(
    suites_root: Path,
    repo: Path,
    base_sha: str,
    head_sha: str,
    changed_files: list[str],
    tier_a_findings: list[dict[str, Any]],
    semantic_cmd_override: str | None = None,
) -> dict[str, Any]:
    """Run Clean-Room `auditor-test-integrity` with 3 explicit states: FINDING | CLEAN | RUNNER_FAILED."""
    rules_path = (
        suites_root
        / "best-verification-eval-engineers"
        / "committee"
        / "auditors"
        / "auditor-test-integrity"
        / "rules.yaml"
    )
    if not rules_path.is_file():
        return {
            "auditor": "auditor-test-integrity",
            "status": "RUNNER_FAILED",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "error": f"Clean-Room rules.yaml not found: {rules_path}",
            "findings": [],
        }

    rules_text = rules_path.read_text(encoding="utf-8")
    diff_text = get_unified_diff(repo, base_sha, head_sha)
    prompt = (
        "You are the Clean-Room read-only semantic auditor `auditor-test-integrity`.\n"
        "You have ZERO write access. Audit ONLY the provided PR diff against the rules below.\n"
        "Do NOT repeat deterministic Tier-A findings already listed.\n"
        "Output ONLY a single valid JSON object (no prose before or after) matching:\n"
        '{\n'
        '  "auditor": "auditor-test-integrity",\n'
        '  "status": "CLEAN" | "FINDING",\n'
        '  "findings": [\n'
        '    {\n'
        '      "canonical_id": "verification-eval:auditor-test-integrity:<rule_id>",\n'
        '      "severity": "BLOCKER" | "MAJOR" | "MINOR",\n'
        '      "file": "<repo-relative-path>",\n'
        '      "line": 1,\n'
        '      "message": "<concrete defect grounded in the diff>"\n'
        '    }\n'
        '  ]\n'
        '}\n'
        "If no semantic rule in rules.yaml is violated by the diff, return status='CLEAN' and findings=[].\n\n"
        f"=== CHANGED FILES ({base_sha[:8]}..{head_sha[:8]}) ===\n"
        + "\n".join(changed_files)
        + "\n\n=== TIER-A FINDINGS ALREADY REPORTED ===\n"
        + json.dumps(tier_a_findings, indent=2)
        + "\n\n=== AUDITOR RULES (rules.yaml) ===\n"
        + rules_text
        + "\n\n=== UNIFIED DIFF ===\n"
        + diff_text
    )

    t0 = time.monotonic()
    runner_label = "override"
    if semantic_cmd_override:
        cmd = shlex.split(semantic_cmd_override)
    else:
        runner_label = "codex:gpt-6.2-sol:high"
        cmd = [
            "codex", "exec",
            "--ignore-user-config",
            "-s", "read-only",
            "--ephemeral",
            "-m", "gpt-6.2-sol",
            "-c", "model_reasoning_effort=high",
            "--skip-git-repo-check",
            "-",
        ]

    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
            cwd=str(repo),
        )
    except Exception as exc:
        return {
            "auditor": "auditor-test-integrity",
            "runner": runner_label,
            "status": "RUNNER_FAILED",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "error": f"Runner invocation failed: {exc}",
            "findings": [],
        }

    # Automatic failover to DSH if default Codex hits 429/usage-limit/quota
    if not semantic_cmd_override and proc.returncode != 0:
        err_lower = ((proc.stderr or "") + "\n" + (proc.stdout or "")).lower()
        if any(tok in err_lower for tok in ("429", "rate limit", "usage limit", "quota", "capacity")) and shutil.which("dsh"):
            runner_label = "dsh:pro-failover"
            dsh_overlay = Path.home() / ".gemini/config/skills/dsh-supervisor/overlays/pro.yml"
            dsh_cmd = ["dsh", "--profile", "headless"]
            if dsh_overlay.is_file():
                dsh_cmd.extend(["--patch", str(dsh_overlay)])
            dsh_cmd.append(prompt)
            try:
                proc = subprocess.run(dsh_cmd, capture_output=True, text=True, check=False, timeout=180, cwd=str(repo))
            except Exception as exc:
                return {
                    "auditor": "auditor-test-integrity",
                    "runner": runner_label,
                    "status": "RUNNER_FAILED",
                    "evidence_tier": "UNVERIFIED_MISSING_TOOL",
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                    "error": f"DSH failover invocation failed: {exc}",
                    "findings": [],
                }

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    if proc.returncode != 0:
        return {
            "auditor": "auditor-test-integrity",
            "runner": runner_label,
            "status": "RUNNER_FAILED",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "elapsed_ms": elapsed_ms,
            "returncode": proc.returncode,
            "error": (proc.stderr or proc.stdout).strip()[:600],
            "findings": [],
        }

    try:
        parsed = _extract_json_object(proc.stdout)
        raw_status = str(parsed.get("status", "")).upper()
        raw_findings = parsed.get("findings")
        if raw_status not in ("CLEAN", "FINDING") or not isinstance(raw_findings, list):
            raise ValueError(f"Invalid semantic schema: status={raw_status!r}, findings_type={type(raw_findings).__name__}")
        validated: list[dict[str, Any]] = []
        for item in raw_findings:
            if not isinstance(item, dict):
                raise ValueError("Semantic finding entry must be an object")
            cid = str(item.get("canonical_id", "")).strip()
            parts = cid.split(":")
            if len(parts) != 3 or not all(parts):
                raise ValueError(f"Invalid 3-part canonical_id: {cid!r}")
            sev = str(item.get("severity", "")).upper()
            if sev not in VALID_SEVERITIES:
                raise ValueError(f"Invalid severity '{sev}' for {cid}")
            validated.append(
                {
                    "canonical_id": cid,
                    "rule_id": parts[2],
                    "suite_id": parts[0],
                    "severity": sev,
                    "evidence_tier": "STATIC_LLM_INFERRED",
                    "file": str(item.get("file", "unknown")),
                    "line": int(item.get("line", 1)),
                    "message": str(item.get("message", "")),
                }
            )
        if raw_status == "FINDING" and not validated:
            raise ValueError("Semantic schema contradiction: status='FINDING' with 0 findings")
        if raw_status == "CLEAN" and validated:
            raise ValueError(f"Semantic schema contradiction: status='CLEAN' with {len(validated)} findings")
        return {
            "auditor": "auditor-test-integrity",
            "runner": runner_label,
            "status": raw_status,
            "evidence_tier": "STATIC_LLM_INFERRED",
            "elapsed_ms": elapsed_ms,
            "findings": validated,
        }
    except Exception as exc:
        return {
            "auditor": "auditor-test-integrity",
            "runner": runner_label,
            "status": "RUNNER_FAILED",
            "evidence_tier": "UNVERIFIED_MISSING_TOOL",
            "elapsed_ms": elapsed_ms,
            "error": f"Semantic JSON validation failed: {exc}",
            "raw_excerpt": proc.stdout.strip()[:400],
            "findings": [],
        }


def run_pr_governance(
    repo: Path,
    base_ref: str = "HEAD~1",
    head_ref: str = "HEAD",
    suites_arg: str = "auto",
    suites_root: Path | None = None,
    junit_path: Path | None = None,
    enable_semantic: bool = False,
    semantic_cmd_override: str | None = None,
) -> tuple[int, dict[str, Any]]:
    t_start = time.monotonic()
    repo = repo.resolve()
    resolved_suites_root = (suites_root or Path(__file__).resolve().parent.parent.parent).resolve()

    base_sha = resolve_git_ref(repo, base_ref)
    head_sha = resolve_git_ref(repo, head_ref)
    changed_files = get_changed_files(repo, base_sha, head_sha)

    if suites_arg.strip().lower() == "auto":
        selected_suites = list(ALL_SUITES)
    else:
        selected_suites = [s.strip() for s in suites_arg.split(",") if s.strip()]
        unknown = [s for s in selected_suites if s not in ALL_SUITES]
        if unknown:
            raise ValueError(f"Unknown suite(s): {unknown}. Expected subset of {list(ALL_SUITES)} or 'auto'.")

    suite_results: dict[str, dict[str, Any]] = {}
    all_findings: list[dict[str, Any]] = []
    junit_gate: dict[str, Any] | None = None
    unverified_reasons: list[str] = []

    with tempfile.TemporaryDirectory(prefix="pr-gov-run-") as tmp_str:
        run_tmp = Path(tmp_str)
        stage_dir = run_tmp / "staged_head"
        stage_dir.mkdir(parents=True, exist_ok=True)
        stage_changed_files(repo, head_sha, changed_files, stage_dir)

        for suite_id in selected_suites:
            in_scope = filter_in_scope_files(suite_id, changed_files)
            sres = run_suite_tier_a(suite_id, resolved_suites_root, stage_dir, in_scope, run_tmp)
            suite_results[suite_id] = sres
            all_findings.extend(sres.get("findings", []))
            if sres["status"] in ("ZERO_COVERAGE_ERROR", "SCANNER_ERROR"):
                unverified_reasons.append(f"{suite_id}:{sres['status']}")

        # Optional JUnit provenance verification via eval_ingest.py
        if junit_path is not None:
            eval_ingest = resolved_suites_root / "best-verification-eval-engineers" / "tools" / "eval_ingest.py"
            ver_scanner = resolved_suites_root / "best-verification-eval-engineers" / "tools" / "verify_cpu_scanner.py"
            ver_stage = run_tmp / "stage_verification-eval"
            sarif_p = run_tmp / "verification-eval.sarif"
            if ver_stage.is_dir() and ver_scanner.is_file():
                subprocess.run(
                    [sys.executable, str(ver_scanner), "--target", str(ver_stage), "--sarif-output", str(sarif_p)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
            if not sarif_p.is_file():
                sarif_p.write_text(
                    json.dumps({
                        "version": "2.1.0",
                        "runs": [{
                            "tool": {"driver": {"name": "verify_cpu_scanner", "version": "1.2.0", "rules": []}},
                            "results": [],
                            "properties": {"scan_coverage": {"total_candidate_files": 0, "files_scanned": 0, "files_skipped": {"total": 0}}},
                        }],
                    }),
                    encoding="utf-8",
                )
            proc = subprocess.run(
                [sys.executable, str(eval_ingest), "--tier-a-sarif", str(sarif_p), "--junit", str(junit_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            try:
                jdata = json.loads(proc.stdout)
            except Exception:
                jdata = {"error": proc.stderr.strip(), "exit_code": proc.returncode}
            junit_gate = {"exit_code": proc.returncode, "summary": jdata}

            # Merge JUnit/eval_ingest findings into unified all_findings (fail-closed)
            junit_findings_merged = 0
            if isinstance(jdata, dict) and isinstance(jdata.get("findings"), list):
                existing_keys = {(f["canonical_id"], f["file"], f["line"]) for f in all_findings}
                for jf in jdata["findings"]:
                    if not isinstance(jf, dict):
                        continue
                    jsev = str(jf.get("severity", "MAJOR")).upper()
                    if jsev not in VALID_SEVERITIES:
                        jsev = "MAJOR"
                    jcid = str(jf.get("canonical_id", "verification-eval:junit:EVAL_INGEST_FINDING"))
                    jfile = str(jf.get("file") or jf.get("file_path") or str(junit_path.name))
                    jline = int(jf.get("line", 1))
                    key = (jcid, jfile, jline)
                    if key not in existing_keys:
                        existing_keys.add(key)
                        all_findings.append(
                            {
                                "canonical_id": jcid,
                                "rule_id": str(jf.get("rule_id") or jcid.split(":")[-1]),
                                "suite_id": "verification-eval",
                                "severity": jsev,
                                "evidence_tier": str(jf.get("evidence_tier", "TOOL_VERIFIED")),
                                "file": jfile,
                                "line": jline,
                                "message": str(jf.get("message", "")),
                            }
                        )
                        junit_findings_merged += 1

            if proc.returncode == 3 or proc.returncode not in (0, 1, 2):
                unverified_reasons.append("verification-eval:JUNIT_UNVERIFIED_FAIL_CLOSED")
            elif proc.returncode == 2 and junit_findings_merged == 0:
                all_findings.append(
                    {
                        "canonical_id": "verification-eval:junit:TEST_SUITE_FAILURE",
                        "rule_id": "TEST_SUITE_FAILURE",
                        "suite_id": "verification-eval",
                        "severity": "BLOCKER",
                        "evidence_tier": "TOOL_VERIFIED",
                        "file": str(junit_path.name),
                        "line": 1,
                        "message": "eval_ingest.py exited with code 2 (BLOCKER / REJECT) on JUnit evidence.",
                    }
                )
            elif proc.returncode == 1 and junit_findings_merged == 0:
                all_findings.append(
                    {
                        "canonical_id": "verification-eval:junit:TEST_SUITE_MAJOR",
                        "rule_id": "TEST_SUITE_MAJOR",
                        "suite_id": "verification-eval",
                        "severity": "MAJOR",
                        "evidence_tier": "TOOL_VERIFIED",
                        "file": str(junit_path.name),
                        "line": 1,
                        "message": "eval_ingest.py exited with code 1 (MAJOR / ITERATE) on JUnit evidence.",
                    }
                )

    semantic_result: dict[str, Any] | None = None
    if enable_semantic:
        semantic_result = run_semantic_auditor(
            resolved_suites_root,
            repo,
            base_sha,
            head_sha,
            changed_files,
            all_findings,
            semantic_cmd_override=semantic_cmd_override,
        )
        all_findings.extend(semantic_result.get("findings", []))
        if semantic_result["status"] == "RUNNER_FAILED":
            unverified_reasons.append("auditor-test-integrity:RUNNER_FAILED")

    counts = {
        "blocker": sum(1 for f in all_findings if f["severity"] == "BLOCKER"),
        "major": sum(1 for f in all_findings if f["severity"] == "MAJOR"),
        "minor": sum(1 for f in all_findings if f["severity"] == "MINOR"),
    }

    if counts["blocker"] >= 1:
        verdict = "REJECT"
        exit_code = 2
    elif unverified_reasons:
        verdict = "ITERATE"
        exit_code = 3
    elif counts["major"] >= 1:
        verdict = "ITERATE"
        exit_code = 1
    else:
        verdict = "SHIP"
        exit_code = 0

    envelope: dict[str, Any] = {
        "schema_version": "1.3.0",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "repo": str(repo),
        "base_sha": base_sha,
        "head_sha": head_sha,
        "changed_files_count": len(changed_files),
        "changed_files": changed_files,
        "verdict": verdict,
        "exit_code": exit_code,
        "ship_prohibited": verdict != "SHIP",
        "unverified_reasons": unverified_reasons,
        "counts": counts,
        "suites": suite_results,
        "junit_gate": junit_gate,
        "semantic_audit": semantic_result,
        "findings": all_findings,
        "elapsed_ms": round((time.monotonic() - t_start) * 1000.0, 2),
    }
    return exit_code, envelope


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Unified multi-suite PR governance runner (ECOSYSTEM_CONTRACT v1.3.0)."
    )
    parser.add_argument("--repo", type=Path, required=True, help="Target git repository path")
    parser.add_argument("--base", type=str, default="HEAD~1", help="Base git ref (default: HEAD~1)")
    parser.add_argument("--head", type=str, default="HEAD", help="Head git ref (default: HEAD)")
    parser.add_argument(
        "--suites",
        type=str,
        default="auto",
        help="Comma-separated suites or 'auto' (verification-eval,ui-ux,security-governance)",
    )
    parser.add_argument(
        "--suites-root",
        type=Path,
        default=None,
        help="Root directory containing sibling best-* suite repos (default: parent of ecosystem-core)",
    )
    parser.add_argument("--junit", type=Path, default=None, help="Optional JUnit XML report for eval_ingest.py gate")
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="Execute Clean-Room semantic auditor (auditor-test-integrity) on PR diff",
    )
    parser.add_argument(
        "--semantic-cmd",
        type=str,
        default=None,
        help="Optional override command for semantic auditor (reads prompt on stdin, writes JSON on stdout)",
    )
    parser.add_argument("--out", type=Path, default=None, help="Optional path to write JSON governance envelope")
    args = parser.parse_args()

    try:
        rc, envelope = run_pr_governance(
            repo=args.repo,
            base_ref=args.base,
            head_ref=args.head,
            suites_arg=args.suites,
            suites_root=args.suites_root,
            junit_path=args.junit,
            enable_semantic=args.semantic,
            semantic_cmd_override=args.semantic_cmd,
        )
    except Exception as exc:
        err_payload = {"schema_version": "1.3.0", "verdict": "ITERATE", "exit_code": 3, "error": str(exc)}
        print(json.dumps(err_payload, indent=2), file=sys.stderr)
        return 3

    rendered = json.dumps(envelope, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
