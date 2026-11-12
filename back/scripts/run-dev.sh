#!/usr/bin/env bash
# Demarre l'application Streamlit en mode developpement sous Linux/macOS.
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -d .venv ]]; then
  echo "Environnement .venv absent. Creez-le :"
  echo "    python3.12 -m venv .venv"
  echo "    source .venv/bin/activate"
  echo "    pip install -e ."
  exit 1
fi

# shellcheck disable=SC1091
source .venv/bin/activate

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Attention : .env cree depuis .env.example. Editez-le puis relancez."
  exit 1
fi

exec streamlit run app.py
