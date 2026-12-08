# Now Playing: a mini player for herdr

Shows what is playing on any media player (Firefox/YouTube, Spotify, mpv, VLC...)
at the bottom left of herdr: pixel-art cover, title, artist, cava bars and
progress. It follows you across tabs and workspaces.

```
▄▄▄▄▄▄▄▄  Song title
▓▓▓▓▓▓▓▓  Artist
▓▓▓▓▓▓▓▓  ▁▃▅▇█▆▄▂▁▃▅▇▆▄▃▂▁▂▄▆█▇▅▃▂▁▃▅▇█▆▄▂
▓▓▓▓▓▓▓▓
▀▀▀▀▀▀▀▀  1:15 ███████████░░░░░░░░░░░░░░░░ 6:04
```

## Requirements
- Linux and [herdr](https://herdr.dev) 0.9.5 or newer
- A terminal with 24-bit colour and a Nerd Font
- For the pixel-art image: a terminal with the Kitty graphics protocol (Ghostty,
  Kitty...). Other terminals get a cover drawn with colour blocks.

## Installation

### 1. Dependencies
```sh
# Fedora
sudo dnf install playerctl cava jq python3 util-linux
# Debian / Ubuntu
sudo apt install playerctl cava jq python3 util-linux
# Arch
sudo pacman -S playerctl cava jq python util-linux
```
Optional: `chafa`, for non-PNG covers (Spotify, for example).

### 2. Install the plugin (from inside herdr)

**From GitHub** (replace `USER` with the repository owner):
```sh
herdr plugin install USER/herdr-nowplaying
```
Update later with `herdr plugin update`.

**From the `.tar.gz` file:**
```sh
tar -xzf herdr-nowplaying.tar.gz -C ~
herdr plugin link ~/herdr-nowplaying
```
In this case keep the folder where it is: herdr runs the plugin from there.

### 3. Turn it on
```sh
herdr plugin action invoke troy.nowplaying.toggle
```

### 4. Keybindings (optional)
Append to `~/.config/herdr/config.toml`:
```toml
[[keys.command]]
key = "prefix+m"
type = "plugin_action"
command = "troy.nowplaying.toggle"
description = "music: on/off"

[[keys.command]]
key = "prefix+space"
type = "plugin_action"
command = "troy.nowplaying.play-pause"
description = "music: play/pause"

[[keys.command]]
key = "prefix+."
type = "plugin_action"
command = "troy.nowplaying.next"
description = "music: next"

[[keys.command]]
key = "prefix+shift+m"
type = "plugin_action"
command = "troy.nowplaying.prev"
description = "music: previous"
```
Then run `herdr server reload-config`. Change any key you already use; the
default prefix is `Ctrl+b`.

## Usage
- `prefix+m` turns it on and off.
- While on, it follows you across tabs and workspaces, comes back if closed and
  reopens when herdr restarts. If it closes more than 3 times in a minute it
  turns itself off.
- It is not shown in a tab that has a zoomed pane.
- With the player focused: `space` or `p` play/pause, `n` next, `b` previous.
- With several players, it shows the one that is playing.

## Configuration (optional)
Create `config.sh` in the folder printed by `herdr plugin config-dir troy.nowplaying`,
then turn the player off and on:
```sh
NOWPLAYING_PIXEL_SIZE=3  # pixel-art block size: 1 sharp, 2 fine, 4 chunky
NOWPLAYING_IMAGE=auto    # auto | blocks (colour blocks instead of an image)
NOWPLAYING_HEIGHT=7      # pane rows
NOWPLAYING_ICONS=nerd    # nerd | text (icon shown when there is no cover)
```

## Troubleshooting
- Logs: `herdr plugin log list --plugin troy.nowplaying`
- Drawing errors: `~/.local/state/herdr/plugins/troy.nowplaying/error.log`
- Not visible: unzoom (`prefix+z`) or run the `toggle` action twice.
- "Nothing playing": check that `playerctl status` answers.
- Empty gap where the cover should be: your terminal does not show images; set
  `NOWPLAYING_IMAGE=blocks`.
- Flat bars while music plays: check that `cava` works on its own.

## Uninstall
Turn it off first (`prefix+m`). If installed from GitHub:
```sh
herdr plugin uninstall troy.nowplaying
```
If linked from the `.tar.gz`:
```sh
herdr plugin unlink troy.nowplaying
rm -rf ~/herdr-nowplaying
```
Remove the keybindings from `config.toml` as well.
