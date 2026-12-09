#!/usr/bin/env bash
# Regenerate the README screenshots, docs/demo.gif and samples/*.xlsx from real data.
#
# Everything shown comes from the committed public-data snapshot in
# snapshots/2026-12-08 (SAM.gov, Grants.gov, NYC City Record, LA RAMP; see
# SOURCES.md), replayed offline with the claude-haiku-5-5 answers recorded on
# 2026-12-09. Nothing is fetched and no model is called. The qwen3.5:9b answers
# (recorded 2026-12-08) replay with --answers qwen3.5-9b and land in samples/qwen/.
# To refresh the snapshot itself, run scripts/fetch_snapshot.py first.
#
# Needs: uv, ffmpeg, and Google Chrome or Chromium (set CHROME=/path/to/chrome).
#
# Screenshots are taken at 2x and sized to the sheet (width and height), then
# scaled down, so the text stays readable when GitHub shrinks them to the
# README column and no image carries a band of empty space.
set -euo pipefail

cd "$(dirname "$0")/.."
SNAP="${SNAP:-snapshots/2026-12-08}"
DAY="$(basename "$SNAP")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
if [[ ! -x "$CHROME" ]]; then
  CHROME="$(command -v chromium || command -v google-chrome || true)"
fi
[[ -n "$CHROME" ]] || { echo "Chrome/Chromium not found; set CHROME=" >&2; exit 1; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
site="samples/site-contractor-$DAY.xlsx"
video="samples/video-studio-$DAY.xlsx"
mkdir -p samples/qwen docs

# Replay both trade configs from the snapshot (about a second each).
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot "$SNAP" \
  -o "$site" > "$work/terminal.txt"
uv run lead-hunter run -c examples/video-studio.yaml --from-snapshot "$SNAP" \
  -o "$video" > /dev/null
# The same two runs on the local qwen3.5:9b answers, kept beside them for comparison.
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot "$SNAP" \
  --answers qwen3.5-9b -o "samples/qwen/site-contractor-$DAY.xlsx" > /dev/null
uv run lead-hunter run -c examples/video-studio.yaml --from-snapshot "$SNAP" \
  --answers qwen3.5-9b -o "samples/qwen/video-studio-$DAY.xlsx" > /dev/null
# Show the default output path in the screenshot rather than samples/.
sed -i.bak "s#Wrote .*#Wrote output/site-contractor-snapshot-$DAY.xlsx#" "$work/terminal.txt"

# The config as an owner would write it: the profile and the sources, without the
# header notes, comments, criteria and llm/http/output settings (labelled "excerpt").
sed -e '1,/^profile:/{/^profile:/!d;}' -e '/^criteria:/,/^sources:/{/^sources:/!d;}' \
    -e '/^  #/d' examples/site-contractor.yaml > "$work/site-contractor.yaml"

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
overview_row() {  # overview_row <xlsx> <label>: the row whose column A is <label>
  uv run python -c "
import sys
from openpyxl import load_workbook
ws = load_workbook(sys.argv[1])['Overview']
print(next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == sys.argv[2]))
" "$1" "$2"
}
criteria_row=$(overview_row "$site" "Criteria")
funnel_row=$(overview_row "$site" "Funnel")
bytype_row=$(overview_row "$site" "Leads by type")
filtered_last=$(uv run python -c "
import sys
from openpyxl import load_workbook
ws = load_workbook(sys.argv[1])['Filtered out']
rows = [r for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value in ('Closed', 'Repost')]
print(min(max(rows), 11))  # the closed rows and the first re-posts
" "$site")

# README stills (no captions): title, organization, due, days left, type, why.
render sheet "$site" "All leads" "$work/site-all.html" --cols 6
render sheet "$video" "All leads" "$work/video-all.html" --cols 6
render sheet "$site" "Overview" "$work/site-overview.html" --rows $((bytype_row - 2))
shot "$work/site-all.html" "$work/site-all.png"
shot "$work/video-all.html" "$work/video-all.png"
shot "$work/site-overview.html" "$work/site-overview.png"
downscale "$work/site-all.png" docs/site-contractor-leads.png 1600
downscale "$work/video-all.png" docs/video-studio-leads.png 1600
downscale "$work/site-overview.png" docs/overview.png 1600

# GIF frames: the site-contractor run told as six captioned steps.
render yaml "$work/site-contractor.yaml" "$work/f1.html" --name "examples/site-contractor.yaml (excerpt)" \
  --caption "1/6 The setup: who you are, and which public bid sources to read"
render terminal "$work/terminal.txt" \
  "lead-hunter run -c examples/site-contractor.yaml --from-snapshot $SNAP" "$work/f2.html" \
  --caption "2/6 A real run: SAM.gov and LA bids from $DAY, with the Claude answers recorded 2026-12-09"
render sheet "$site" "All leads" "$work/f3.html" --cols 6 --plain \
  --caption "3/6 The workbook: open bids for site work, soonest due first"
render sheet "$site" "Overview" "$work/f4.html" --rows $((criteria_row - 1)) --cols 5 --plain \
  --caption "4/6 The Overview opens first, with the top leads"
render sheet "$site" "Overview" "$work/f5.html" --rows "${funnel_row}-$((bytype_row - 2))" \
  --cols 4 --plain --caption "5/6 How 34 notices became 8 leads, and which source each came from"
render sheet "$site" "Filtered out" "$work/f6.html" --rows "$filtered_last" --cols 3 --plain \
  --caption "6/6 Closed bids and older copies of amended notices are dropped in code, with the reason"

# One fixed canvas. The terminal frame is shot at the canvas's shape, so its
# dark background fills it edge to edge. Sheet frames are
# scaled to the full canvas width and pinned to the top, so the caption bar
# stays put from frame to frame and only the content below it changes.
W=1000 H=600
# The config runs taller than the canvas, so it is shot to its height and scaled to fit.
chrome --force-device-scale-factor=2 --window-size="1180,$((1180 * H / W))" \
  --screenshot="$work/f2.png" "file://$work/f2.html" >/dev/null
for i in 1 3 4 5 6; do shot "$work/f$i.html" "$work/f$i.png"; done
for i in 1 2 3 4 5 6; do
  pad=0xf3f3f3; [[ $i == 1 || $i == 2 ]] && pad=0x1e2127
  ffmpeg -loglevel error -y -i "$work/f$i.png" -vf \
    "scale=$W:$H:force_original_aspect_ratio=decrease:flags=lanczos,pad=$W:$H:(ow-iw)/2:0:color=$pad" \
    "$work/f$i-frame.png"
done

cat > "$work/frames.txt" <<FRAMES
file '$work/f1-frame.png'
duration 5
file '$work/f2-frame.png'
duration 5
file '$work/f3-frame.png'
duration 7
file '$work/f4-frame.png'
duration 5
file '$work/f5-frame.png'
duration 5
file '$work/f6-frame.png'
duration 5
FRAMES
ffmpeg -loglevel error -y -f concat -safe 0 -i "$work/frames.txt" \
  -fps_mode vfr -vf "split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  -loop 0 -final_delay 500 docs/demo.gif

if [[ -n "${KEEP_FRAMES:-}" ]]; then cp "$work"/f?-frame.png "$work"/*.png "$KEEP_FRAMES"/; fi
ls -lh docs/demo.gif docs/*.png samples/*.xlsx
