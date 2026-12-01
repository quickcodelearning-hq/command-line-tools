#!/bin/zsh
set -euo pipefail
(( $# == 0 )) || { print -u2 'Usage: ./install.sh'; exit 1; }
root="${0:A:h}"
target="$HOME/.local/bin/atb-match"
[[ -x "$root/atb-match" && -x "$root/.venv/bin/python" ]] || { print -u2 'Run setup.sh first.'; exit 1; }
mkdir -p -- "$HOME/.local/bin"
if [[ -L "$target" && "$(readlink "$target")" == "$root/atb-match" ]]; then
  print 'atb-match is already installed.'
elif [[ -e "$target" || -L "$target" ]]; then
  print -u2 -r -- "Refusing to replace existing path: $target"; exit 1
else
  ln -s -- "$root/atb-match" "$target"
  print -r -- "Installed: $target -> $root/atb-match"
fi
