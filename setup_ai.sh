#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required but was not found on PATH." >&2
  exit 1
fi

VENV_DIR="${SCRIPT_DIR}/.venv"
MODELS_DIR="${SCRIPT_DIR}/models"

echo "Creating local Python virtual environment at ${VENV_DIR}..."
python3 -m venv "${VENV_DIR}"

echo "Installing optional local AI dependencies (onnxruntime, numpy, Pillow)..."
"${VENV_DIR}/bin/python" -m pip install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${SCRIPT_DIR}/requirements-ai.txt"

mkdir -p "${MODELS_DIR}"

cat <<'EOF'

Local AI setup complete!

Next steps to enable neural-network YOLO vehicle & people detection:
  1. Place a YOLOv8/YOLO11 ONNX model in the models/ folder, for example:
       models/yolov8n.onnx
     (Or drop a specialized vehicle-subtype ONNX model such as
      models/vehicle_types.onnx with an optional models/vehicle_types.json
      class-name mapping file for native car/suv/pickup/truck/bus/motorbike/bicycle/person.)
  2. Start CamGuard using the AI virtual environment:
       ./.venv/bin/python server.py --host 127.0.0.1 --port 8787
  3. Without an ONNX model, CamGuard automatically uses the zero-dependency
     FFmpeg Motion-Blob Fallback engine locally (and Browser AI on Vercel Free).

EOF
