#!/usr/bin/env bash
# Regenerate the README screenshots and docs/demo.gif from the offline demo.
#
# Needs: uv, ffmpeg, and Google Chrome or Chromium (set CHROME=/path/to/chrome).
# Everything shown comes from the bundled synthetic fixtures; nothing is fetched.
#
# Screenshots are taken at 2x and sized to their content, then scaled down, so
# the text stays readable when GitHub shrinks them to the README column.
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
chrome() { "$CHROME" --headless=new --disable-gpu --hide-scrollbars "$@" 2>/dev/null; }

shot() {  # shot <html> <png> <width>: screenshot at 2x, as tall as the content
  local height
  height="$(chrome --window-size="$3,4000" --dump-dom "file://$1" \
    | sed -n 's/.*data-h="\([0-9]*\)".*/\1/p' | head -1)"
  height=$(( ${height:-900} + 40 ))  # fonts can settle a little taller than measured
  chrome --force-device-scale-factor=2 --window-size="$3,$height" \
    --screenshot="$2" "file://$1" >/dev/null
}

downscale() {  # downscale <in> <out> <width>
  ffmpeg -loglevel error -y -i "$1" -vf "scale=$3:-2:flags=lanczos" "$2"
}

render --terminal "$work/terminal.txt" "uv run lead-hunter demo" "$work/terminal.html"
render "$xlsx" "All leads" "$work/all.html" 8      # Title through Pay as stated
render "$xlsx" "Overview" "$work/overview.html"
render "$xlsx" "Filtered out" "$work/filtered.html"

shot "$work/terminal.html" "$work/terminal.png" 1000
shot "$work/all.html" "$work/all.png" 1180
shot "$work/overview.html" "$work/overview.png" 1180
shot "$work/filtered.html" "$work/filtered.png" 1180

mkdir -p docs
downscale "$work/all.png" docs/workbook.png 1600
downscale "$work/overview.png" docs/overview.png 1600

# Slideshow GIF: terminal run, then the workbook's main sheets. Every frame is
# scaled to one width and padded to one height in its own background color.
W=1000
frames=(terminal all overview filtered)
H=0
for f in "${frames[@]}"; do
  size="$(ffprobe -v error -select_streams v:0 -show_entries stream=width,height \
    -of csv=p=0 "$work/$f.png")"
  h=$(( ${size#*,} * W / ${size%,*} ))
  (( h > H )) && H=$h
done
H=$(( (H + 1) / 2 * 2 ))
for f in "${frames[@]}"; do
  pad=white; [[ $f == terminal ]] && pad=0x1e2127
  ffmpeg -loglevel error -y -i "$work/$f.png" \
    -vf "scale=$W:-2:flags=lanczos,pad=$W:$H:0:0:color=$pad" "$work/$f-frame.png"
done

cat > "$work/frames.txt" <<FRAMES
file '$work/terminal-frame.png'
duration 5
file '$work/all-frame.png'
duration 5
file '$work/overview-frame.png'
duration 4
file '$work/filtered-frame.png'
duration 4
file '$work/filtered-frame.png'
FRAMES
ffmpeg -loglevel error -y -f concat -safe 0 -i "$work/frames.txt" \
  -vf "fps=1,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  -loop 0 docs/demo.gif

ls -lh docs/demo.gif docs/workbook.png docs/overview.png
