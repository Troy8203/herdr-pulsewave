#!/usr/bin/env bash
# tab.focused / workspace.focused event: move the player to the current tab.
set -u
source "$(dirname "$0")/lib.sh"
# tab.focused and workspace.focused arrive together: one at a time
exec 9>"$STATE/follow.lock"
flock -w 3 9 || exit 0
id="$(player_pane)" || { revive_player; exit 0; }
layout="$("$HERDR" pane layout ${HERDR_PANE_ID:+--pane "$HERDR_PANE_ID"})" || exit 0
cur_tab="$(jq -r '.result.layout.tab_id' <<<"$layout")"
pane_tab="$("$HERDR" pane get "$id" | jq -r '.result.pane.tab_id')"
[[ "$cur_tab" == "$pane_tab" ]] && exit 0
read -r target target_h < <(bottom_left "$layout" "$id")
[[ -n "${target:-}" ]] || exit 0
focused="$(jq -r '.result.layout.focused_pane_id // empty' <<<"$layout")"
ratio="$(awk -v t="$target_h" -v h="$NOWPLAYING_HEIGHT" 'BEGIN{r=(t-h)/t; if(r<0.1)r=0.1; printf "%.4f", r}')"
# leave zoomed tabs alone: the player would not be visible
[[ "$(jq -r '.result.layout.zoomed' <<<"$layout")" == true ]] && exit 0
moved="$("$HERDR" pane move "$id" --tab "$cur_tab" --target-pane "$target" --split down \
  --ratio "$ratio" --no-focus | jq -r '.result.move_result.changed')"
if [[ "$moved" == true ]]; then
  [[ -n "$focused" ]] && focus_pane "$focused" 2>/dev/null
  echo "Player moved to $cur_tab"
else
  # herdr cannot move a pane out of a zoomed tab: open a new one here
  rm -f "$STATE/pane_id"
  "$HERDR" plugin pane close "$id" >/dev/null
  open_player
fi
