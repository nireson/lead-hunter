#!/usr/bin/env bash
# Regenerate the README screenshots and docs/demo.gif from the offline demo.
#
# Needs: uv, ffmpeg, and Google Chrome or Chromium (set CHROME=/path/to/chrome).
# Everything shown comes from the bundled synthetic fixtures; nothing is fetched.
set -euo pipefail

cd "$(dirname "$0")/.."
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
if [[ ! -x "$CHROME" ]]; then
  CHROME="$(command -v chromium || command -v google-chrome || true)"
fi
[[ -n "$CHROME" ]] || { echo "Chrome/Chromium not found; set CHROME=" >&2; exit 1; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
xlsx="$work/demo-leads.xlsx"

uv run lead-hunter demo --output "$xlsx" > "$work/terminal.txt"
# Show the conventional path in the screenshot rather than the temp dir.
sed -i.bak "s#Wrote .*#Wrote output/demo-leads.xlsx#" "$work/terminal.txt"

render() { uv run python scripts/render_workbook.py "$@"; }
shot() {  # shot <html> <png> <width> <height>
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1 \
    --window-size="$3,$4" --screenshot="$2" "file://$1" >/dev/null 2>&1
}

render --terminal "$work/terminal.txt" "uv run lead-hunter demo" "$work/terminal.html"
render "$xlsx" "All leads" "$work/all.html"
render "$xlsx" "Overview" "$work/overview.html"
render "$xlsx" "Filtered out" "$work/filtered.html"

shot "$work/terminal.html" "$work/terminal.png" 1600 860
shot "$work/all.html" "$work/all.png" 1600 860
shot "$work/overview.html" "$work/overview.png" 1600 860
shot "$work/filtered.html" "$work/filtered.png" 1600 860

mkdir -p docs
cp "$work/all.png" docs/workbook.png
cp "$work/overview.png" docs/overview.png

# Slideshow GIF: terminal run, then the workbook's main sheets.
cat > "$work/frames.txt" <<EOF
file '$work/terminal.png'
duration 4
file '$work/all.png'
duration 5
file '$work/overview.png'
duration 4
file '$work/filtered.png'
duration 4
file '$work/filtered.png'
EOF
ffmpeg -loglevel error -y -f concat -safe 0 -i "$work/frames.txt" \
  -vf "fps=1,scale=1200:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  -loop 0 docs/demo.gif

ls -lh docs/demo.gif docs/workbook.png docs/overview.png
