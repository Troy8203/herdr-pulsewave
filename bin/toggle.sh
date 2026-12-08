#!/usr/bin/env bash
# Turn the player on or off (small pane at the bottom left).
# While on, it follows you across tabs and comes back if closed by mistake.
set -u
source "$(dirname "$0")/lib.sh"
command -v jq >/dev/null || { echo "jq is missing"; exit 1; }
exec 9>"$STATE/follow.lock"
flock -w 3 9 || exit 0

if id="$(player_pane)"; then
  rm -f "$STATE/enabled" "$STATE/pane_id"   # mark off first, so closing does not revive it
  "$HERDR" plugin pane close "$id" >/dev/null
  echo "Player hidden"
  exit 0
fi
rm -f "$STATE/revive.log"
open_player
