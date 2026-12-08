#!/usr/bin/env bash
# Global player control: play-pause | next | previous
# Targets the player shown in the pane, if it is open.
set -u
export PATH="$PATH:/usr/bin:/usr/local/bin:$HOME/.local/bin"
cmd="${1:-play-pause}"
state="${HERDR_PLUGIN_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/herdr-nowplaying}"
args=()
if [[ -s "$state/player" ]]; then
  p="$(<"$state/player")"
  # only if that player still exists
  if playerctl -l 2>/dev/null | grep -qxF "$p"; then args=(-p "$p"); fi
fi
playerctl "${args[@]}" "$cmd" 2>&1 || { echo "No active player"; exit 0; }
