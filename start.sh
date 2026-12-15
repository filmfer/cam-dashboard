#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"

if [[ -x "${SCRIPT_DIR}/.venv/bin/python3" ]]; then
  PYTHON_BIN="${SCRIPT_DIR}/.venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: python3 is required but was not found on PATH." >&2
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "Note: ffmpeg was not found on PATH. RTSP transcoding will be unavailable until ffmpeg is installed (e.g. 'brew install ffmpeg')."
  echo "      HTTP MJPEG, JPEG snapshots, and the test://demo feed still work without ffmpeg."
fi

echo "Starting CamGuard NVR Dashboard..."
echo "Python runtime: ${PYTHON_BIN}"
echo "Dashboard URL: http://${HOST}:${PORT}"
echo "Press Ctrl+C to stop."

exec "${PYTHON_BIN}" "${SCRIPT_DIR}/server.py" --host "${HOST}" --port "${PORT}" "$@"
