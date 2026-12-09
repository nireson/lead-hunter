#!/usr/bin/env bash
# Rebuild the HTML lead boards from the committed 2026-12-08 snapshot, and with
# SHOTS=1 the board screenshots in docs/.
# Offline: replays recorded model answers; no network, no key.
#   docs/demo/        claude-haiku-5-5 (recorded 2026-12-09), the headline run
#   docs/demo/qwen/   qwen3.5:9b (recorded 2026-12-08), for comparison
# SHOTS=1 needs Google Chrome or Chromium (CHROME=/path) and ffmpeg.
set -euo pipefail
cd "$(dirname "$0")/.."
SNAP=snapshots/2026-12-08
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p docs/demo/qwen
run() {  # run <config> <board> [extra args]
  local cfg="$1" board="$2"; shift 2
  uv run lead-hunter run -c "examples/$cfg.yaml" --from-snapshot "$SNAP" \
    -o "$tmp/$cfg.xlsx" --html "$board" "$@" > "$tmp/$cfg.txt"
}
run site-contractor docs/demo/index.html
run video-studio docs/demo/video-studio.html
run site-contractor docs/demo/qwen/index.html --answers qwen3.5-9b
run video-studio docs/demo/qwen/video-studio.html --answers qwen3.5-9b

if [[ -n "${SHOTS:-}" ]]; then
  CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
  [[ -x "$CHROME" ]] || CHROME="$(command -v chromium || command -v google-chrome)"
  shot() {  # shot <html> <png> <width> <height>
    "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1 \
      --window-size="$3,$4" --screenshot="$tmp/s.png" "file://$PWD/$1" >/dev/null 2>&1
    ffmpeg -loglevel error -y -i "$tmp/s.png" \
      -vf "split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none" "$2"
  }
  shot docs/demo/index.html docs/board-desktop.png 1400 "${H_DESKTOP:-1900}"
  shot docs/demo/video-studio.html docs/board-video-studio.png 1400 "${H_VIDEO:-1900}"
  shot docs/demo/index.html docs/board-phone.png 585 "${H_PHONE:-1650}"
fi
