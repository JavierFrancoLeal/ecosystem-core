#!/usr/bin/env bash
# Single-command propagator & immutability verifier for ecosystem-core (v1.2.0).
# Usage:
#   ./sync_core.sh           # Rehash pin, sync contract + frozen validator to all local suites & hubs, run CI checks
#   ./sync_core.sh --check   # Verify zero drift / zero tampering across all synced suites & hubs (CI mode)
set -euo pipefail

CORE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUITES_ROOT="$(dirname "$CORE_DIR")"
PROJECTS_ROOT="$HOME/Projects"
CORE_CONTRACT="$CORE_DIR/ECOSYSTEM_CONTRACT.md"
CORE_VALIDATOR="$CORE_DIR/validators/ecosystem_core_validator.py"
CORE_PIN="$CORE_DIR/validators/CORE_VALIDATOR.sha256"
PYTHON="${PYTHON:-$([[ -x "$CORE_DIR/.venv/bin/python3" ]] && echo "$CORE_DIR/.venv/bin/python3" || echo python3)}"

MODE="sync"
if [[ "${1:-}" == "--check" ]]; then
  MODE="check"
fi

compute_sha256() {
  shasum -a 256 "$1" | awk '{print $1}'
}

if [[ "$MODE" == "sync" ]]; then
  NEW_HASH="$(compute_sha256 "$CORE_VALIDATOR")"
  printf '%s  ecosystem_core_validator.py\n' "$NEW_HASH" > "$CORE_PIN"
  echo "[ecosystem-core] Pinned CORE_VALIDATOR.sha256 = ${NEW_HASH:0:12}..."
fi

PINNED_HASH="$(awk '{print $1}' "$CORE_PIN")"
ACTUAL_CORE_HASH="$(compute_sha256 "$CORE_VALIDATOR")"
if [[ "$ACTUAL_CORE_HASH" != "$PINNED_HASH" ]]; then
  echo "[FAIL] Core validator hash mismatch inside ecosystem-core ($ACTUAL_CORE_HASH != $PINNED_HASH)" >&2
  exit 1
fi

FAILURES=0

# 1. Sync/check compiled suite repositories under ~/dev/suites/best-*
for suite_dir in "$SUITES_ROOT"/best-*; do
  [[ -d "$suite_dir" && -f "$suite_dir/suite.yaml" ]] || continue
  sname="$(basename "$suite_dir")"
  if [[ "$MODE" == "sync" ]]; then
    mkdir -p "$suite_dir/validators"
    cp "$CORE_VALIDATOR" "$suite_dir/validators/ecosystem_core_validator.py"
    cp "$CORE_PIN" "$suite_dir/validators/CORE_VALIDATOR.sha256"
    chmod +x "$suite_dir/validators/ecosystem_core_validator.py"
    if [[ -f "$suite_dir/docs/ECOSYSTEM_CONTRACT.md" ]]; then
      cp "$CORE_CONTRACT" "$suite_dir/docs/ECOSYSTEM_CONTRACT.md"
    fi
    echo "[SYNC] $sname -> updated validators/ecosystem_core_validator.py + CORE_VALIDATOR.sha256"
  else
    if ! cmp -s "$CORE_VALIDATOR" "$suite_dir/validators/ecosystem_core_validator.py"; then
      echo "[DRIFT] $sname: validators/ecosystem_core_validator.py differs from ecosystem-core" >&2
      FAILURES=$((FAILURES + 1))
    elif ! cmp -s "$CORE_PIN" "$suite_dir/validators/CORE_VALIDATOR.sha256"; then
      echo "[DRIFT] $sname: validators/CORE_VALIDATOR.sha256 differs from ecosystem-core" >&2
      FAILURES=$((FAILURES + 1))
    elif [[ -f "$suite_dir/docs/ECOSYSTEM_CONTRACT.md" ]] && ! cmp -s "$CORE_CONTRACT" "$suite_dir/docs/ECOSYSTEM_CONTRACT.md"; then
      echo "[DRIFT] $sname: docs/ECOSYSTEM_CONTRACT.md differs from ecosystem-core" >&2
      FAILURES=$((FAILURES + 1))
    else
      echo "[OK]   $sname: pinned validator & contract match ecosystem-core (${PINNED_HASH:0:12})"
    fi
  fi

  if [[ -f "$suite_dir/validators/validate_repo.py" ]]; then
    echo "[TEST] Running $sname/validators/validate_repo.py..."
    if ! "$PYTHON" "$suite_dir/validators/validate_repo.py"; then
      FAILURES=$((FAILURES + 1))
    fi
  fi
done

# 2. Sync/check research hubs under ~/Projects/best-*-hub
for hub_dir in "$PROJECTS_ROOT"/best-*-hub; do
  [[ -d "$hub_dir" && -f "$hub_dir/ECOSYSTEM_CONTRACT.md" ]] || continue
  hname="$(basename "$hub_dir")"
  if [[ "$MODE" == "sync" ]]; then
    cp "$CORE_CONTRACT" "$hub_dir/ECOSYSTEM_CONTRACT.md"
    echo "[SYNC] $hname -> updated ECOSYSTEM_CONTRACT.md"
  else
    if ! cmp -s "$CORE_CONTRACT" "$hub_dir/ECOSYSTEM_CONTRACT.md"; then
      echo "[DRIFT] $hname: ECOSYSTEM_CONTRACT.md differs from ecosystem-core" >&2
      FAILURES=$((FAILURES + 1))
    else
      echo "[OK]   $hname: ECOSYSTEM_CONTRACT.md matches ecosystem-core"
    fi
  fi
done

if [[ "$FAILURES" -gt 0 ]]; then
  echo "[FAIL] ecosystem-core $MODE finished with $FAILURES failure(s)." >&2
  exit 1
fi
echo "[PASS] ecosystem-core $MODE completed cleanly (0 drift, all suite validators PASS)."
