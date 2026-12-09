#!/usr/bin/env bash
# Rebuild the HTML lead boards in docs/demo/ from the committed 2026-12-08 snapshot.
# Offline: replays the recorded qwen3.5:9b answers; no network, no key.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08 \
  -o "$tmp/site.xlsx" --html docs/demo/index.html
uv run lead-hunter run -c examples/video-studio.yaml --from-snapshot snapshots/2026-12-08 \
  -o "$tmp/video.xlsx" --html docs/demo/video-studio.html
