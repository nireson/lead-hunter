#!/usr/bin/env bash
# Regenerate the README screenshots and docs/demo.gif from the offline demos.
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

# README stills (no captions).
render sheet "$journo" "All leads" "$work/journo-all.html" --cols 8
render sheet "$agency" "All leads" "$work/agency-all.html" --cols 8
render sheet "$agency" "Overview" "$work/agency-overview.html" --rows 30
shot "$work/journo-all.html" "$work/journo-all.png" 1180
shot "$work/agency-all.html" "$work/agency-all.png" 1180
shot "$work/agency-overview.html" "$work/agency-overview.png" 1180
mkdir -p docs
downscale "$work/journo-all.png" docs/workbook.png 1600
downscale "$work/agency-all.png" docs/agency-workbook.png 1600
downscale "$work/agency-overview.png" docs/overview.png 1600

# GIF frames: the agency demo told as five captioned steps.
render yaml "$work/agency.yaml" "$work/f1.html" --name agency.yaml \
  --caption "1/5 You write this: the whole setup is one short YAML file"
render terminal "$work/terminal.txt" "lead-hunter demo --agency" "$work/f2.html" \
  --caption "2/5 Run it: collect, let the model read, filter in code, check links"
render sheet "$agency" "All leads" "$work/f3.html" --cols 8 --rows 9 \
  --caption "3/5 You get an Excel workbook: every lead with pay, deadline and a checked link"
render sheet "$agency" "Overview" "$work/f4.html" --rows 30 \
  --caption "4/5 The Overview opens first: top leads, then how the run narrowed things down"
render sheet "$agency" "Filtered out" "$work/f5.html" \
  --caption "5/5 Nothing disappears silently: every dropped post, with the reason"
for i in 1 2 3 4 5; do shot "$work/f$i.html" "$work/f$i.png" 1180; done

# One fixed canvas: each frame is scaled to fit inside it and padded in its
# own background color, so no frame is mostly empty space.
W=1000 H=620
for i in 1 2 3 4 5; do
  pad=white; [[ $i == 1 || $i == 2 ]] && pad=0x1e2127
  ffmpeg -loglevel error -y -i "$work/f$i.png" -vf \
    "scale=$W:$H:force_original_aspect_ratio=decrease:flags=lanczos,pad=$W:$H:0:0:color=$pad" \
    "$work/f$i-frame.png"
done

cat > "$work/frames.txt" <<FRAMES
file '$work/f1-frame.png'
duration 5
file '$work/f2-frame.png'
duration 5
file '$work/f3-frame.png'
duration 6
file '$work/f4-frame.png'
duration 5
file '$work/f5-frame.png'
duration 5
file '$work/f5-frame.png'
FRAMES
ffmpeg -loglevel error -y -f concat -safe 0 -i "$work/frames.txt" \
  -vf "fps=1,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  -loop 0 docs/demo.gif

if [[ -n "${KEEP_FRAMES:-}" ]]; then cp "$work"/f?-frame.png "$KEEP_FRAMES"/; fi
ls -lh docs/demo.gif docs/*.png
