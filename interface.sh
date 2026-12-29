#!/usr/bin/env bash
# Raio-X 360 · sobe a interface em http://127.0.0.1:8360 e abre o navegador.
# Na primeira vez cria o ambiente .venv, instala as dependências e o .env.
# Se a interface já estiver rodando, só abre o navegador nela.
#
#   ./interface.sh                # porta 8360
#   ./interface.sh --porta 9000   # outra porta
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "Preparando o ambiente .venv (só na primeira vez)..."
  if command -v uv >/dev/null 2>&1; then
    uv venv -q .venv
    uv pip install -q --python .venv/bin/python -r requirements.txt
  else
    python3 -m venv .venv
    .venv/bin/python -m pip install -q -r requirements.txt
  fi
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Criei o .env a partir do .env.example: preencha ANTHROPIC_API_KEY nele para ligar a extração com o Claude."
fi

exec .venv/bin/python -m raiox.web --abrir "$@"
