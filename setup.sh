#!/bin/sh
# One-time setup on Linux / macOS: creates .venv and installs everything,
# picking the AI back-end that matches this computer (CUDA / ROCm / XPU / Apple GPU / CPU).
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  for py in python3.12 python3 python; do
    if command -v "$py" >/dev/null 2>&1 && "$py" -m venv .venv; then
      break
    fi
  done
fi
if [ ! -x .venv/bin/python ]; then
  echo "Could not create a Python environment. Install Python 3.12 first"
  echo "(Linux: your package manager, e.g. python3.12-venv; macOS: python.org)."
  exit 1
fi
exec .venv/bin/python tools/install_deps.py "$@"
