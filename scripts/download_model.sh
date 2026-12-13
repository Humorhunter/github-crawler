#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL_DIR="${ROOT}/models"
FILE="Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
DEST="${MODEL_DIR}/${FILE}"
BASE="${HF_ENDPOINT:-https://hf-mirror.com}"

mkdir -p "${MODEL_DIR}"

if [[ -f "${DEST}" ]] && [[ "$(stat -c%s "${DEST}")" -gt 2000000000 ]]; then
  echo "model already present: ${DEST}"
  exit 0
fi

curl -L --fail --retry 3 --continue-at - \
  -o "${DEST}" \
  "${BASE}/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/${FILE}"

ls -lh "${DEST}"
