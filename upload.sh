#!/usr/bin/env bash
# Compila y sube el firmware al ESP32.
#
# Uso:
#   ./upload.sh                      -> ESP32-C3 Super Mini, detecta el puerto
#   ./upload.sh /dev/ttyACM0         -> puerto concreto
#   FQBN=esp32:esp32:esp32 ./upload.sh                    -> ESP32 clasico
#   FQBN=esp32:esp32:esp32s3:CDCOnBoot=cdc ./upload.sh
#
# Por defecto compila para ESP32-C3 con USB nativo (CDCOnBoot=cdc),
# que es lo que usa la placa ESP32-C3 Super Mini.

set -euo pipefail
cd "$(dirname "$0")"

FQBN="${FQBN:-esp32:esp32:esp32c3:CDCOnBoot=cdc}"

PORT="${1:-}"
if [ -z "$PORT" ]; then
  PORT="$(arduino-cli board list 2>/dev/null \
          | awk '/\/dev\/ttyUSB|\/dev\/ttyACM|\/dev\/cu\.|COM[0-9]/ {print $1; exit}')"
fi

if [ -z "${PORT:-}" ]; then
  echo "No detecto ninguna placa conectada por USB."
  echo "Conecta el ESP32 con un cable de DATOS y vuelve a intentarlo,"
  echo "o indica el puerto:  ./upload.sh /dev/ttyUSB0"
  echo
  echo "Puertos que ve arduino-cli:"
  arduino-cli board list || true
  exit 1
fi

echo "Placa : $FQBN"
echo "Puerto: $PORT"
echo

arduino-cli compile --fqbn "$FQBN" firmware/lyrics_oled
arduino-cli upload -p "$PORT" --fqbn "$FQBN" firmware/lyrics_oled

echo
echo "Firmware subido. Para ver mensajes del ESP32:"
echo "  arduino-cli monitor -p $PORT -c baudrate=115200"
