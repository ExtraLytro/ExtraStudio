#!/bin/sh
# Launch ExtraStudio on Linux / macOS (runs setup.sh first on a new computer).
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up..."
  ./setup.sh || exit 1
fi
exec .venv/bin/python -m studio "$@"
