#!/bin/zsh
set -euo pipefail
root="${0:A:h}"
destination="$HOME/Documents/code/command-line-tools/atb-match-tool"
if [[ "$root" != "$destination" ]]; then
  python3 - "$root" "$destination" <<'PY'
from pathlib import Path
import shutil, sys
source, destination = map(Path, sys.argv[1:])
if destination.exists():
    raise SystemExit(f'Refusing existing directory: {destination}')
shutil.copytree(source, destination, ignore=shutil.ignore_patterns('.venv', '__pycache__'))
PY
fi
"$destination/setup.sh"
"$destination/install.sh"
"$destination/atb-match" doctor
print 'Ready. Run: atb-match help or mycommands atb'
