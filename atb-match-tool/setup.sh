#!/bin/zsh
set -euo pipefail
root="${0:A:h}"
python3 -m venv "$root/.venv"
"$root/.venv/bin/python" -m pip install -r "$root/requirements.txt"
