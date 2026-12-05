#!/usr/bin/env bash
set -euo pipefail

MAIN_REPO="/home/ubuntu/.t3/projects/project-3"
UNIT_DIR="${HOME}/.config/systemd/user"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -d "${MAIN_REPO}" ]]; then
  echo "ERROR: Main repository not found at ${MAIN_REPO}" >&2
  exit 1
fi

if [[ ! -x "${MAIN_REPO}/.venv/bin/python" ]]; then
  echo "ERROR: Python venv not found at ${MAIN_REPO}/.venv/bin/python" >&2
  exit 1
fi

if [[ ! -f "${MAIN_REPO}/scripts/decision_loop.py" ]]; then
  echo "ERROR: ${MAIN_REPO}/scripts/decision_loop.py not found. Merge branch to main first." >&2
  exit 1
fi

mkdir -p "${UNIT_DIR}"
install -m 0644 "${SCRIPT_DIR}/trading-desk-daily.service" "${UNIT_DIR}/trading-desk-daily.service"
install -m 0644 "${SCRIPT_DIR}/trading-desk-daily.timer" "${UNIT_DIR}/trading-desk-daily.timer"
install -m 0644 "${SCRIPT_DIR}/t3-decision-verify.service" "${UNIT_DIR}/t3-decision-verify.service"
install -m 0644 "${SCRIPT_DIR}/t3-decision-verify.timer" "${UNIT_DIR}/t3-decision-verify.timer"

systemctl --user daemon-reload
systemctl --user enable --now trading-desk-daily.timer t3-decision-verify.timer
systemctl --user list-timers --all trading-desk-daily.timer t3-decision-verify.timer
