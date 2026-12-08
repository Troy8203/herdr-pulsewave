#!/usr/bin/env bash
# pane.closed / pane.exited event: reopen the player if it was on and its pane is gone.
set -u
source "$(dirname "$0")/lib.sh"
[[ -f "$STATE/enabled" ]] || exit 0
exec 9>"$STATE/follow.lock"
flock -w 3 9 || exit 0
# pane.exited fires before herdr removes the pane: wait for it to disappear
for _ in $(seq 1 20); do
  player_pane >/dev/null || break
  sleep 0.1
done
revive_player
