#!/bin/bash
# Arranca ClipViral en Mac/Linux. En Mac puedes hacer doble clic en este archivo.
cd "$(dirname "$0")" || exit 1

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo ""
  echo "  [!] No se encontró ffmpeg. Instálalo con:  brew install ffmpeg"
  echo ""
fi

PY=python3
command -v $PY >/dev/null 2>&1 || PY=python
if ! command -v $PY >/dev/null 2>&1; then
  echo "  [!] No se encontró Python 3. Instálalo con:  brew install python   (o desde python.org)"
  read -r -p "Pulsa Enter para salir"
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Preparando la app por primera vez (puede tardar unos minutos)..."
  $PY -m venv .venv || exit 1
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt || { echo "[!] Falló la instalación"; exit 1; }
  cp requirements.txt .venv/installed.txt
elif ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Actualizando dependencias..."
  .venv/bin/python -m pip install -r requirements.txt && cp requirements.txt .venv/installed.txt
fi

exec .venv/bin/python run.py
