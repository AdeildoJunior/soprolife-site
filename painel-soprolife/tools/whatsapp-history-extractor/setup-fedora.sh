#!/usr/bin/env bash
# Instala o extrator num ambiente isolado (.venv nesta pasta). Não usa sudo e não toca no sistema.
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
echo "Pronto. Uso: .venv/bin/python extract.py --backup \"<pasta do backup>\" --saida ~/historico-whatsapp.json"
