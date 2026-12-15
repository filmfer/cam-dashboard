#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required but was not found on PATH." >&2
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "Note: ffmpeg was not found on PATH. RTSP transcoding will be unavailable until ffmpeg is installed (e.g. 'brew install ffmpeg')."
  echo "      HTTP MJPEG, JPEG snapshots, and the test://demo feed still work without ffmpeg."
fi

echo "Starting CamGuard NVR Dashboard..."
echo "Dashboard URL: http://${HOST}:${PORT}"
echo "Press Ctrl+C to stop."

exec python3 "${SCRIPT_DIR}/server.py" --host "${HOST}" --port "${PORT}" "$@"
