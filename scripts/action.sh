#!/usr/bin/env bash
# Entry point for the Pare GitHub Action. All inputs arrive as environment
# variables (never interpolated into this script) so nothing a pull request
# controls can inject shell.
set -euo pipefail

ACTION_PATH="${GITHUB_ACTION_PATH:-$(cd "$(dirname "$0")/.." && pwd)}"
VENV="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/pare-venv"

if [ ! -x "$VENV/bin/pare" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check "$ACTION_PATH"
fi

export GITHUB_TOKEN="${PARE_INPUT_TOKEN:-${GITHUB_TOKEN:-}}"
if [ -n "${PARE_INPUT_LICENSE:-}" ]; then export PARE_LICENSE="$PARE_INPUT_LICENSE"; fi

# Extra arguments: split on whitespace (newlines too, for a multi-line `args: |`), no globbing, no
# evaluation. `read` returns 1 because it stops at the end of the input, not at the NUL it looks for.
set -f
read -r -d '' -a EXTRA <<< "${PARE_INPUT_ARGS:-}" || true
set +f

case "${PARE_INPUT_COMMAND:-scan}" in
  scan)
    ARGS=(scan . --days "${PARE_INPUT_DAYS:-30}" --summary --html pare-report.html --json pare-report.json)
    if [ -n "${PARE_INPUT_FAIL_OVER:-}" ]; then ARGS+=(--fail-over "$PARE_INPUT_FAIL_OVER"); fi
    exec "$VENV/bin/pare" "${ARGS[@]}" ${EXTRA[@]+"${EXTRA[@]}"}
    ;;
  guard)
    BASE="${PARE_INPUT_BASE:-}"
    if [ -z "$BASE" ]; then
      if [ -z "${GITHUB_BASE_REF:-}" ]; then
        echo "pare: guard needs a pull_request event or a 'base' input" >&2
        exit 2
      fi
      git fetch --quiet --depth=1 origin "$GITHUB_BASE_REF"
      BASE="FETCH_HEAD"
    fi
    exec "$VENV/bin/pare" guard . --base "$BASE" --comment-file pare-guard.md ${EXTRA[@]+"${EXTRA[@]}"}
    ;;
  *)
    echo "pare: unknown command '${PARE_INPUT_COMMAND}' (use scan or guard)" >&2
    exit 2
    ;;
esac
