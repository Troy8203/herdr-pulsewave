# Functions shared by the plugin scripts
export PATH="$PATH:/usr/bin:/usr/local/bin:$HOME/.local/bin"
HERDR="${HERDR_BIN_PATH:-herdr}"
PLUGIN="${HERDR_PLUGIN_ID:-troy.nowplaying}"
STATE="${HERDR_PLUGIN_STATE_DIR:-$HOME/.local/state/herdr/plugins/troy.nowplaying}"
CFG="${HERDR_PLUGIN_CONFIG_DIR:-$HOME/.config/herdr/plugins/troy.nowplaying}/config.sh"
mkdir -p "$STATE"
NOWPLAYING_HEIGHT=7   # total pane rows (5 visible)
[[ -f "$CFG" ]] && source "$CFG"

# saved pane id if that pane is still alive
player_pane() {
  local id real
  [[ -s "$STATE/pane_id" ]] || return 1
  id="$(<"$STATE/pane_id")"
  # herdr assigns a new id across workspaces: always store the current one
  real="$("$HERDR" pane get "$id" 2>/dev/null | jq -r '.result.pane.pane_id // empty')"
  if [[ -n "$real" ]]; then
    [[ "$real" == "$id" ]] || echo "$real" >"$STATE/pane_id"
    echo "$real"
  else
    rm -f "$STATE/pane_id"; return 1
  fi
}

# "pane_id height" of the bottom-left pane in layout $1 (skipping $2)
bottom_left() {
  jq -r --arg skip "${2:-}" '.result.layout.panes | map(select(.pane_id != $skip))
    | sort_by(.rect.x, -.rect.y) | .[0] // empty | "\(.pane_id) \(.rect.height)"' <<<"$1"
}

# Shrink pane $1 to NOWPLAYING_HEIGHT rows; $2 = parent split height
shrink() {
  local id="$1" parent_h="$2" h amount
  for _ in 1 2; do
    h="$("$HERDR" pane layout --pane "$id" | jq -r --arg p "$id" \
          '.result.layout.panes[] | select(.pane_id==$p) | .rect.height')"
    [[ -n "$h" && "$h" -gt "$NOWPLAYING_HEIGHT" ]] || break
    amount="$(awk -v h="$h" -v t="$NOWPLAYING_HEIGHT" -v p="$parent_h" 'BEGIN{printf "%.4f", (h-t)/p}')"
    "$HERDR" pane resize --pane "$id" --direction down --amount "$amount" >/dev/null
  done
}

# Focus a pane by id (pane.focus only exists in the socket API)
focus_pane() {
  python3 - "$1" <<'PY'
import json, os, socket, sys
p = os.environ.get("HERDR_SOCKET_PATH") or os.path.expanduser("~/.config/herdr/herdr.sock")
s = socket.socket(socket.AF_UNIX); s.connect(p)
s.sendall(json.dumps({"id": "np", "method": "pane.focus", "params": {"pane_id": sys.argv[1]}}).encode() + b"\n")
s.recv(65536)
PY
}

# Open the player at the bottom left of the current tab and mark it as on.
open_player() {
  local layout focused target target_h out new
  # HERDR_PANE_ID may be the pane just closed: fall back to the focused tab
  layout="$("$HERDR" pane layout ${HERDR_PANE_ID:+--pane "$HERDR_PANE_ID"} 2>/dev/null)" \
    || layout="$("$HERDR" pane layout)" || return 1
  focused="$(jq -r '.result.layout.focused_pane_id // empty' <<<"$layout")"
  read -r target target_h < <(bottom_left "$layout")
  [[ -n "${target:-}" ]] || { echo "No pane found"; return 1; }
  out="$("$HERDR" plugin pane open --plugin "$PLUGIN" --entrypoint player \
          --placement split --target-pane "$target" --direction down)" || return 1
  new="$(jq -r '.result.plugin_pane.pane.pane_id // empty' <<<"$out")"
  [[ -n "$new" ]] || { echo "Could not open: $out"; return 1; }
  echo "$new" >"$STATE/pane_id"
  touch "$STATE/enabled"
  shrink "$new" "$target_h"
  [[ -n "$focused" ]] && focus_pane "$focused" 2>/dev/null
  echo "Player opened ($new)"
}

# On but without a live pane: reopen it (with a brake against crash loops).
revive_player() {
  [[ -f "$STATE/enabled" ]] || return 0
  player_pane >/dev/null && return 0
  local now log="$STATE/revive.log" recent
  now="$(date +%s)"
  echo "$now" >>"$log"
  recent="$(awk -v n="$now" '$1 > n-60' "$log" | wc -l)"
  tail -n 10 "$log" >"$log.tmp" && mv "$log.tmp" "$log"
  if (( recent > 3 )); then
    rm -f "$STATE/enabled"
    "$HERDR" notification show "Now Playing" \
      --body "The player closed several times in a row, so it was turned off. Toggle it to open it again." \
      --position bottom-left >/dev/null 2>&1
    echo "Closed too many times in a row: player turned off"
    return 0
  fi
  open_player
}
