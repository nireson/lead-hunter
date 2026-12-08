#!/usr/bin/env bash
# Regenerate the README screenshots and docs/demo.gif from the offline demos.
#
# Needs: uv, ffmpeg, and Google Chrome or Chromium (set CHROME=/path/to/chrome).
# Everything shown comes from the bundled synthetic fixtures; nothing is fetched.
#
# Screenshots are taken at 2x and sized to the sheet (width and height), then
# scaled down, so the text stays readable when GitHub shrinks them to the
# README column and no image carries a band of empty space.
set -euo pipefail

cd "$(dirname "$0")/.."
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
if [[ ! -x "$CHROME" ]]; then
  CHROME="$(command -v chromium || command -v google-chrome || true)"
fi
[[ -n "$CHROME" ]] || { echo "Chrome/Chromium not found; set CHROME=" >&2; exit 1; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
journo="$work/demo-leads.xlsx"
agency="$work/demo-agency-leads.xlsx"

uv run lead-hunter demo --output "$journo" > /dev/null
uv run lead-hunter demo --agency --output "$agency" > "$work/terminal.txt"
# Show the conventional path in the screenshot rather than the temp dir.
sed -i.bak "s#Wrote .*#Wrote output/demo-agency-leads.xlsx#" "$work/terminal.txt"

# The config as a client would write it: profile, criteria and sources, without
# the demo-only header comments and http/state/output settings.
sed -e '1,/^profile:/{/^profile:/!d;}' -e '/^http:/,/^sources:/{/^sources:/!d;}' \
  src/leadhunter/demo_data/agency/config.yaml > "$work/agency.yaml"

render() { uv run python scripts/render_workbook.py "$@"; }
chrome() { "$CHROME" --headless=new --disable-gpu --hide-scrollbars "$@" 2>/dev/null; }

shot() {  # shot <html> <png>: screenshot at 2x, sized to the sheet's width and height
  local dom height width
  dom="$(chrome --window-size=2400,4000 --dump-dom "file://$1")"
  height="$(sed -n 's/.*data-h="\([0-9]*\)".*/\1/p' <<<"$dom" | head -1)"
  width="$(sed -n 's/.*data-w="\([0-9]*\)".*/\1/p' <<<"$dom" | head -1)"
  height=$(( ${height:-900} + 40 ))  # fonts can settle a little taller than measured
  width=$(( ${width:-1180} > 0 ? ${width:-1180} : 1180 ))
  chrome --force-device-scale-factor=2 --window-size="$width,$height" \
    --screenshot="$2" "file://$1" >/dev/null
}

downscale() {  # downscale <in> <out> <width>
  ffmpeg -loglevel error -y -i "$1" -vf "scale=$3:-2:flags=lanczos" "$2"
}

# Row numbers of Overview sections, so the frames follow the sheet if it changes.
overview_row() {  # overview_row <label>: the row whose column A is <label>
  uv run python -c "
import sys
from openpyxl import load_workbook
ws = load_workbook(sys.argv[1])['Overview']
print(next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == sys.argv[2]))
" "$agency" "$1"
}
criteria_row=$(overview_row "Criteria")
funnel_row=$(overview_row "Funnel")
sources_row=$(overview_row "Sources")

# README stills (no captions).
render sheet "$journo" "All leads" "$work/journo-all.html" --cols 9
render sheet "$agency" "All leads" "$work/agency-all.html" --cols 10
render sheet "$agency" "Overview" "$work/agency-overview.html" --rows $((sources_row - 1))
shot "$work/journo-all.html" "$work/journo-all.png"
shot "$work/agency-all.html" "$work/agency-all.png"
shot "$work/agency-overview.html" "$work/agency-overview.png"
mkdir -p docs
downscale "$work/journo-all.png" docs/workbook.png 1600
downscale "$work/agency-all.png" docs/agency-workbook.png 1600
downscale "$work/agency-overview.png" docs/overview.png 1600

# GIF frames: the agency demo told as six captioned steps.
render yaml "$work/agency.yaml" "$work/f1.html" --name agency.yaml \
  --caption "1/6 You write this: the whole setup is one short YAML file"
render terminal "$work/terminal.txt" "lead-hunter demo --agency" "$work/f2.html" \
  --caption "2/6 Run it: collect, let the model read, filter in code, check links"
render sheet "$agency" "All leads" "$work/f3.html" --cols 7 --rows 9 --plain \
  --hide 'Min $/hr,Max $/hr' \
  --caption "3/6 You get an Excel workbook: each lead with its deadline, pay and a checked link"
render sheet "$agency" "Overview" "$work/f4.html" --rows $((criteria_row - 1)) --cols 5 --plain \
  --caption "4/6 The Overview opens first, with the top leads"
render sheet "$agency" "Overview" "$work/f5.html" --rows "${funnel_row}-$((sources_row - 1))" \
  --cols 4 --plain --caption "5/6 ...then how the run narrowed things down, and what the colours mean"
render sheet "$agency" "Filtered out" "$work/f6.html" --plain \
  --caption "6/6 Nothing disappears silently: every dropped post, with the reason"

# One fixed canvas. The config and terminal frames are shot at the canvas's
# shape, so their dark background fills it edge to edge. Sheet frames are
# scaled to the full canvas width and pinned to the top, so the caption bar
# stays put from frame to frame and only the content below it changes.
W=1000 H=600
for i in 1 2; do
  chrome --force-device-scale-factor=2 --window-size="1180,$((1180 * H / W))" \
    --screenshot="$work/f$i.png" "file://$work/f$i.html" >/dev/null
done
for i in 3 4 5 6; do shot "$work/f$i.html" "$work/f$i.png"; done
for i in 1 2 3 4 5 6; do
  pad=0xf3f3f3; [[ $i == 1 || $i == 2 ]] && pad=0x1e2127
  ffmpeg -loglevel error -y -i "$work/f$i.png" -vf \
    "scale=$W:$H:force_original_aspect_ratio=decrease:flags=lanczos,pad=$W:$H:(ow-iw)/2:0:color=$pad" \
    "$work/f$i-frame.png"
done

cat > "$work/frames.txt" <<FRAMES
file '$work/f1-frame.png'
duration 4
file '$work/f2-frame.png'
duration 4
file '$work/f3-frame.png'
duration 7
file '$work/f4-frame.png'
duration 5
file '$work/f5-frame.png'
duration 5
file '$work/f6-frame.png'
duration 5
file '$work/f6-frame.png'
FRAMES
ffmpeg -loglevel error -y -f concat -safe 0 -i "$work/frames.txt" \
  -vf "fps=1,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  -loop 0 docs/demo.gif

if [[ -n "${KEEP_FRAMES:-}" ]]; then cp "$work"/f?-frame.png "$KEEP_FRAMES"/; fi
ls -lh docs/demo.gif docs/*.png
