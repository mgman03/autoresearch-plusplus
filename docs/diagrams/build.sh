#!/usr/bin/env bash
# Build every diagram in light and dark variants into ../img/. Needs lualatex, plus
# pdftocairo (poppler) or, on macOS, swift. Usage: ./build.sh [name ...]
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build ../img
names=("$@")
[ ${#names[@]} -eq 0 ] && names=($(ls *.tex | grep -v '^style.tex$' | sed 's/\.tex$//'))
for n in "${names[@]}"; do
  for mode in light dark; do
    pre=""; [ "$mode" = dark ] && pre='\def\darkmode{}'
    lualatex -interaction=nonstopmode -halt-on-error -output-directory=build -jobname="$n-$mode" \
      "$pre\input{$n.tex}" >/dev/null || { echo "LaTeX failed: build/$n-$mode.log"; exit 1; }
    if command -v pdftocairo >/dev/null; then
      pdftocairo -png -singlefile -transp -r 216 "build/$n-$mode.pdf" "../img/$n-$mode"
    else
      swift render.swift "build/$n-$mode.pdf" "../img/$n-$mode.png" 3
    fi
    echo "docs/img/$n-$mode.png"
  done
done
