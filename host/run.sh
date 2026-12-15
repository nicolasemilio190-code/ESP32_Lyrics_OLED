#!/usr/bin/env bash
# Arranca el programa del PC (crea el entorno la primera vez si hace falta).
#
#   ./run.sh                 -> uso normal
#   ./run.sh --demo          -> sin reproductor, letra de ejemplo
#   ./run.sh --list-ports    -> ver puertos USB
#   ./run.sh --simulate      -> sin ESP32 (imprime las ordenes)

set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "Creando entorno de Python..."
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi

exec .venv/bin/python lyrics_bridge.py "$@"
