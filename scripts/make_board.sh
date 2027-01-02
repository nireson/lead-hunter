#!/usr/bin/env bash
# Rebuild the HTML lead boards from the committed 2026-12-08 snapshot, and with
# SHOTS=1 the board screenshots in docs/. SHOTS=top skips the rebuild and draws
# only the two close views at the top of the README, from the committed
# docs/demo/index.html.
# Offline: replays recorded model answers; no network, no key.
#   docs/demo/        claude-haiku-5-5 (recorded 2026-12-09), the headline run
#   docs/demo/qwen/   qwen3.5:9b (recorded 2026-12-08), for comparison
# SHOTS needs Google Chrome or Chromium (CHROME=/path), ffmpeg and python3.
set -euo pipefail
cd "$(dirname "$0")/.."
SNAP=snapshots/2026-12-08
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
run() {  # run <config> <board> [extra args]
  local cfg="$1" board="$2"; shift 2
  uv run lead-hunter run -c "examples/$cfg.yaml" --from-snapshot "$SNAP" \
    -o "$tmp/$cfg.xlsx" --html "$board" "$@" > "$tmp/$cfg.txt"
}
if [[ "${SHOTS:-}" != top ]]; then
  mkdir -p docs/demo/qwen
  run site-contractor docs/demo/index.html
  run video-studio docs/demo/video-studio.html
  run site-contractor docs/demo/qwen/index.html --answers qwen3.5-9b
  run video-studio docs/demo/qwen/video-studio.html --answers qwen3.5-9b
fi

if [[ -n "${SHOTS:-}" ]]; then
  CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
  [[ -x "$CHROME" ]] || CHROME="$(command -v chromium || command -v google-chrome)"
  capture() {  # capture <html path> <width> <height> <scale>, into $tmp/s.png
    "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor="$4" \
      --window-size="$2,$3" --screenshot="$tmp/s.png" "file://$1" >/dev/null 2>&1
  }
  palette() {  # palette <in.png> <out.png>
    ffmpeg -loglevel error -y -i "$1" \
      -vf "split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none" "$2"
  }
  shot() {  # shot <html> <png> <width> <height>
    capture "$PWD/$1" "$3" "$4" 1
    palette "$tmp/s.png" "$2"
  }
  trim() {  # trim <png> <width>: keep the left <width> pixels, cut the blank bottom
    local h
    h="$(ffmpeg -loglevel error -i "$tmp/s.png" -vf "crop=$2:ih:0:0,format=gray" -f rawvideo - |
      python3 -c 'import sys
w = int(sys.argv[1])
d = sys.stdin.buffer.read()
rows = len(d) // w
last = max(y for y in range(rows) if len(set(d[y * w:(y + 1) * w])) > 1)
print(min(rows, last + 33))' "$2")"
    ffmpeg -loglevel error -y -i "$tmp/s.png" -vf "crop=$2:$h:0:0" "$tmp/t.png"
    palette "$tmp/t.png" "$1"
  }
  if [[ "$SHOTS" != top ]]; then
    shot docs/demo/index.html docs/board-desktop.png 1400 "${H_DESKTOP:-1900}"
    shot docs/demo/video-studio.html docs/board-video-studio.png 1400 "${H_VIDEO:-1900}"
    shot docs/demo/index.html docs/board-phone.png 585 "${H_PHONE:-1650}"
  fi
  # Close views: a temporary copy of the board showing the title, the run line and
  # the first three leads. The rest is hidden with CSS; no text is changed.
  sed 's|</head>|<style>.summary,.tools,.dropped,footer,.board tbody tr:nth-child(n+4){display:none!important}</style></head>|' \
    docs/demo/index.html > "$tmp/top.html"
  # 800px is above the board's 760px breakpoint, so it stays a table.
  capture "$tmp/top.html" 800 1400 2
  trim docs/board-top.png 1600
  # Headless Chrome will not open a window as narrow as a phone, so the page goes
  # in a 390px iframe and the screenshot is cropped to it.
  printf '%s' '<!doctype html><body style="margin:0"><iframe src="top.html" style="display:block;border:0;width:390px;height:1600px"></iframe>' \
    > "$tmp/phone.html"
  capture "$tmp/phone.html" 600 1600 2
  trim docs/board-top-phone.png 780
fi
