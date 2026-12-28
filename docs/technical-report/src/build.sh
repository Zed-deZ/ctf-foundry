#!/bin/sh
# Rebuild solely from the files in the report directory.
set -eu
cd "$(dirname "$0")/.."
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
mkdir -p .build figures
if [ "$#" -ge 1 ] && [ "$1" = "--redraw" ]; then
    nice -n 18 python3 -B src/figures.py
    nice -n 18 python3.8 -BW ignore src/render.py
fi
for pass in 1 2; do
    nice -n 18 xelatex -no-shell-escape -output-directory=.build -interaction=nonstopmode -halt-on-error -file-line-error report.tex > .build/tex-$pass.log 2>&1 || { tail -40 .build/tex-$pass.log; exit 1; }
done
cp .build/report.pdf CTF-Foundry-Technical-Report.pdf
grep -E 'BODY-PAGE|Overfull|Underfull|Output written|Missing character|LaTeX Warning' .build/tex-2.log || true

