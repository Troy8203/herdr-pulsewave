#!/usr/bin/env bash
# On herdr startup: reopen the player if it was left on.
set -u
source "$(dirname "$0")/lib.sh"
rm -f "$STATE/pane_id" "$STATE/revive.log"
[[ -f "$STATE/enabled" ]] || exit 0
exec 9>"$STATE/follow.lock"
flock -w 5 9 || exit 0
open_player
