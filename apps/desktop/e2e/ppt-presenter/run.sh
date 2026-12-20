#!/usr/bin/env bash
# PPT presenter E2E: the built desktop app (npm run build) under Xvfb against a running stack.
#   apps/desktop/e2e/ppt-presenter/run.sh <output dir> <deck.pptx> [timeout seconds]
# Env: XVFB (Xvfb binary, default on PATH), DA_E2E_ORCHESTRATOR (default http://127.0.0.1:8100),
#      DA_E2E_TOKEN (client access token; default: read from the orchestrator container).
#      DA_E2E_REQUEST / DA_E2E_SCENARIO=timed: type a request and let the talk run to its end (see run.mjs).
#      DA_E2E_SCENARIO=webpage: check the independent AKOOL Chrome window on slide 4, pause, and resume.
#      DA_E2E_SCENARIO=webpage-fallback: repeat with a simulated DNS failure for main.akool.com.
#      DA_E2E_SCENARIO=webpage-through: verify Chrome scrolling and narration before returning to slide 5.
#      Website scenarios need Google Chrome (override: DA_PRESENTATION_CHROME_PATH).
#      DA_E2E_WINDOW_MANAGER: optional X11 window manager executable (e.g. openbox) for foreground assertions.
#      DA_E2E_SCENARIO=video-through: bind DA_E2E_VIDEO_FIRST and DA_E2E_VIDEO_SECOND to slides 1 and 2.
#      Use local MP4s and a deck with at least three slides for this scenario.
set -euo pipefail
out="${1:?output dir}"; deck="$(realpath -e -- "${2:?deck .pptx}")"; secs="${3:-480}"
mkdir -p -m 700 -- "$out"; out="$(realpath -e -- "$out")"
harness="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
electron="$harness/../../../../node_modules/electron/dist/electron"
display_no=114
while [[ -S "/tmp/.X11-unix/X$display_no" || -e "/tmp/.X$display_no-lock" ]]; do ((++display_no)); done
display=":$display_no"; xauth_file="$out/.xauth"; profile="$(mktemp -d "$out/.profile.XXXXXX")"
touch -- "$xauth_file"; chmod 600 -- "$xauth_file"
xauth -f "$xauth_file" add "$display" . "$(mcookie)"
"${XVFB:-Xvfb}" "$display" -screen 0 1440x900x24 -nolisten tcp -auth "$xauth_file" >"$out/xvfb.log" 2>&1 &
xvfb_pid=$!; wm_pid=
cleanup() {
  if [[ -n "$wm_pid" ]]; then kill "$wm_pid" 2>/dev/null || true; fi
  kill "$xvfb_pid" 2>/dev/null || true
}
trap cleanup EXIT
for _ in {1..25}; do [[ -S "/tmp/.X11-unix/X$display_no" ]] && break; sleep 0.2; done
if [[ -n "${DA_E2E_WINDOW_MANAGER:-}" ]]; then
  command -v -- "$DA_E2E_WINDOW_MANAGER" >/dev/null
  DISPLAY="$display" XAUTHORITY="$xauth_file" "$DA_E2E_WINDOW_MANAGER" >"$out/window-manager.log" 2>&1 &
  wm_pid=$!
fi
# --no-sandbox only for local debugging without a setuid chrome-sandbox (see apps/desktop/README.md).
env -u DA_DESKTOP_DEV_URL DISPLAY="$display" XAUTHORITY="$xauth_file" DA_E2E_OUTPUT="$out" DA_E2E_DECK="$deck" \
  timeout "${secs}s" "$electron" --no-sandbox --disable-gpu --disable-background-networking \
  --autoplay-policy=no-user-gesture-required --user-data-dir="$profile" "$harness/run.mjs"
