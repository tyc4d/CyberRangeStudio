#!/bin/sh
# Render poster-a1.html -> poster-a1.pdf (A1, fonts embedded by Chrome/Skia) and poster-a1-preview.png (100 dpi).
set -e
cd "$(dirname "$0")"
CHROME="${CHROME:-$(ls -d "$HOME"/.cache/ms-playwright/chromium-*/chrome-linux*/chrome | tail -1)}"
"$CHROME" --headless --no-sandbox --disable-gpu --no-pdf-header-footer --allow-file-access-from-files \
  --print-to-pdf=poster-a1.pdf "file://$PWD/poster-a1.html"
pdftoppm -r 100 -png -singlefile poster-a1.pdf poster-a1-preview
pdfinfo poster-a1.pdf | grep -E 'Pages|Page size'
pdffonts poster-a1.pdf
