#!/usr/bin/env python3
"""Now Playing: a mini player for a herdr pane.

Shows what is playing on any MPRIS player (through playerctl): pixel-art cover,
title, artist, cava bars and progress. Standard library only.
Keys when focused: space/p play-pause, n next, b previous (prefix+m turns it off).
"""
import base64
import fcntl
import hashlib
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import tty
import unicodedata
import urllib.parse
import urllib.request
import zlib

# ---------------------------------------------------------------- config ----
STATE_DIR = os.environ.get("HERDR_PLUGIN_STATE_DIR") or os.path.expanduser(
    "~/.local/state/herdr-nowplaying")
CONFIG_DIR = os.environ.get("HERDR_PLUGIN_CONFIG_DIR", "")
os.makedirs(STATE_DIR, exist_ok=True)


def load_config():
    """Read simple KEY=value lines from config.sh, if present."""
    cfg = {}
    path = os.path.join(CONFIG_DIR, "config.sh") if CONFIG_DIR else ""
    if path and os.path.isfile(path):
        for line in open(path, encoding="utf-8", errors="replace"):
            m = re.match(r'\s*([A-Z_]+)=["\']?([^"\'#]*)["\']?', line)
            if m:
                cfg[m.group(1)] = m.group(2).strip()
    return cfg


CFG = load_config()
ICONS = CFG.get("NOWPLAYING_ICONS", "nerd")  # nerd | text
IMAGE = CFG.get("NOWPLAYING_IMAGE", "auto")  # auto | blocks
try:
    PIXEL = int(CFG.get("NOWPLAYING_PIXEL_SIZE", "3"))  # 1 = no pixel effect
except ValueError:
    PIXEL = 3
IMG_ID = 7341        # image id in the Kitty graphics protocol
FPS = 30
POLL = 0.5  # seconds between playerctl queries

# Only the terminal's own attributes and colours (they follow its theme)
DIM = "\x1b[2m"
NORMAL = "\x1b[22m"   # clears bold/dim

if ICONS == "text":
    I_PREV, I_PLAY, I_PAUSE, I_NEXT, I_NOTE = "⏮", "▶", "⏸", "⏭", "♪"
else:
    I_PREV, I_PLAY, I_PAUSE, I_NEXT, I_NOTE = "󰒮", "󰐊", "󰏤", "󰒭", "󰎈"

PRETTY = {
    "firefox": "Firefox", "chromium": "Chromium", "chrome": "Google Chrome",
    "brave": "Brave", "spotify": "Spotify", "mpv": "mpv", "vlc": "VLC",
    "rhythmbox": "Rhythmbox", "ytmdesktop": "YouTube Music",
    "kdeconnect": "KDE Connect", "elisa": "Elisa", "amberol": "Amberol",
    "cider": "Cider", "tidal-hifi": "TIDAL", "edge": "Microsoft Edge",
}


def fg(c):
    return "\x1b[38;2;%d;%d;%dm" % c


def bg(c):
    return "\x1b[48;2;%d;%d;%dm" % c


RESET = "\x1b[0m"
BOLD = "\x1b[1m"


# ------------------------------------------------------------ text width ----
def cw(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def swidth(s):
    return sum(cw(c) for c in s)


def fit(s, width):
    """Cut to `width` columns (with …) and pad with spaces."""
    if width <= 0:
        return ""
    if swidth(s) <= width:
        return s + " " * (width - swidth(s))
    out, w = "", 0
    for c in s:
        if w + cw(c) > width - 1:
            break
        out += c
        w += cw(c)
    return out + "…" + " " * (width - w - 1)


def window(s, start, width):
    """A `width`-column window over s (for the marquee)."""
    out, w = "", 0
    for c in s[start:] + s[:start]:
        if w + cw(c) > width:
            break
        out += c
        w += cw(c)
    return out + " " * (width - w)


def fmt_time(us):
    if us is None or us < 0:
        return "-:--"
    s = int(us // 1_000_000)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------- player ----
FMT = "\t".join(["{{playerInstance}}", "{{playerName}}", "{{status}}",
                 "{{artist}}", "{{title}}", "{{mpris:length}}",
                 "{{mpris:artUrl}}", "{{position}}", "{{album}}"])


class Track:
    def __init__(self):
        self.instance = ""
        self.name = ""
        self.status = ""
        self.artist = ""
        self.title = ""
        self.length = None
        self.art = ""
        self.pos = None
        self.pos_at = 0.0
        self.album = ""

    def position(self):
        if self.pos is None:
            return None
        p = self.pos
        if self.status == "Playing":
            p += (time.monotonic() - self.pos_at) * 1_000_000
        if self.length:
            p = min(p, self.length)
        return p


def to_int(s):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def poll_players(prev_instance):
    """Pick a player like GNOME does: the one playing; otherwise the last one
    shown; otherwise the first paused one."""
    try:
        out = subprocess.run(["playerctl", "-a", "metadata", "--format", FMT],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = []
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) >= 9 and f[0]:
            rows.append(f)
    if not rows:
        return None
    playing = [r for r in rows if r[2] == "Playing"]
    pick = None
    if playing:
        pick = next((r for r in playing if r[0] == prev_instance), playing[0])
    else:
        pick = next((r for r in rows if r[0] == prev_instance), None)
        pick = pick or next((r for r in rows if r[2] == "Paused"), rows[0])
    t = Track()
    (t.instance, t.name, t.status, t.artist, t.title, ln, t.art, pos,
     t.album) = pick[:9]
    t.length = to_int(ln) or None
    t.pos = to_int(pos)
    t.pos_at = time.monotonic()
    return t


def control(instance, cmd):
    args = ["playerctl"] + (["-p", instance] if instance else []) + [cmd]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------- album art ----
def png_pixels(data):
    """Minimal PNG decoder (8 bit, not interlaced). -> (w, h, rows, pixel)"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, plte = 8, [], None
    w = h = depth = ctype = interlace = 0
    while pos < len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"PLTE":
            plte = chunk
        elif typ == b"IDAT":
            idat.append(chunk)
        elif typ == b"IEND":
            break
    if depth != 8 or interlace or ctype not in (0, 2, 3, 4, 6):
        return None
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    prev = bytearray(stride)
    rows = []
    i = 0
    for _ in range(h):
        ft = raw[i]
        line = bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        if ft == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 255
        elif ft == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 255
        elif ft == 3:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + ((a + prev[x]) >> 1)) & 255
        elif ft == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[x] = (line[x] + pr) & 255
        rows.append(line)
        prev = line

    def px(row, x):
        o = x * bpp
        if ctype == 2 or ctype == 6:
            return row[o], row[o + 1], row[o + 2]
        if ctype == 3:
            k = row[o] * 3
            return plte[k], plte[k + 1], plte[k + 2]
        return row[o], row[o], row[o]

    return w, h, rows, px


# sRGB <-> linear light (averaging colours without darkening or muddying them)
_TO_LIN = [((v / 255) / 12.92 if v <= 10 else ((v / 255 + 0.055) / 1.055) ** 2.4)
           for v in range(256)]


def _to_srgb(x):
    x = max(0.0, min(1.0, x))
    v = x * 12.92 if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055
    return int(round(v * 255))


# character per quadrant mask (bits 1=↖ 2=↗ 4=↙ 8=↘ use the foreground colour)
QUAD = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
SATURATION = 1.15


def _saturate(c, k=SATURATION):
    r, g, b = c
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return tuple(max(0, min(255, int(y + (v - y) * k))) for v in (r, g, b))


def sample_grid(dec, tw, th):
    """Centre square crop, area-averaged (in linear light) down to tw x th."""
    w, h, data, px = dec
    # each sample covers 1/tw of the width and 1/th of the height
    side = min(w, h)
    x0, y0 = (w - side) / 2, (h - side) / 2
    grid = []
    for ty in range(th):
        ya = y0 + ty * side / th
        yb = y0 + (ty + 1) * side / th
        line = []
        for tx in range(tw):
            xa = x0 + tx * side / tw
            xb = x0 + (tx + 1) * side / tw
            # up to 8x8 evenly spaced samples per area
            ny = max(1, min(8, int(yb - ya)))
            nx = max(1, min(8, int(xb - xa)))
            r = g = b = 0.0
            for iy in range(ny):
                yy = min(h - 1, int(ya + (iy + 0.5) * (yb - ya) / ny))
                row = data[yy]
                for ix in range(nx):
                    xx = min(w - 1, int(xa + (ix + 0.5) * (xb - xa) / nx))
                    pr, pg, pb = px(row, xx)
                    r += _TO_LIN[pr]
                    g += _TO_LIN[pg]
                    b += _TO_LIN[pb]
            n = nx * ny
            line.append(_saturate((_to_srgb(r / n), _to_srgb(g / n), _to_srgb(b / n))))
        grid.append(line)
    return grid


def _mean(cs):
    n = len(cs)
    return (sum(c[0] for c in cs) // n, sum(c[1] for c in cs) // n, sum(c[2] for c in cs) // n)


def art_halfblocks(path, cols, rows, out_rows=None):
    """Cover drawn with quadrant blocks: 4 sub-pixels per cell (2x2).

    Each cell tries all 15 patterns, splitting its 4 sub-pixels between the
    foreground and background colour, and keeps the one with the least error.
    """
    try:
        with open(path, "rb") as f:
            dec = png_pixels(f.read())
    except (OSError, zlib.error, struct.error, ValueError):
        return None
    if not dec:
        return None
    # a cell is about 1:2, so cols*2 x rows*2 samples cover a square
    img = sample_grid(dec, cols * 2, rows * 2)
    # centre vertically in half rows: empty (None) sub-rows above and below
    out_rows = max(rows, out_rows or rows)
    total = out_rows * 2
    pad = (total - rows * 2) // 2
    empty = [None] * (cols * 2)
    grid = [empty] * pad + img + [empty] * (total - pad - rows * 2)
    out = []
    for cy in range(out_rows):
        s = ""
        for cx in range(cols):
            q = [grid[cy * 2][cx * 2], grid[cy * 2][cx * 2 + 1],
                 grid[cy * 2 + 1][cx * 2], grid[cy * 2 + 1][cx * 2 + 1]]
            if None in q:  # edge cell: the empty part keeps the terminal's background
                mask = sum(1 << i for i in range(4) if q[i] is not None)
                if mask == 0:
                    s += RESET + " "
                else:
                    s += RESET + fg(_mean([c for c in q if c is not None])) + QUAD[mask]
                continue
            best = None
            for mask in range(1, 16):
                fgs = [q[i] for i in range(4) if mask >> i & 1]
                bgs = [q[i] for i in range(4) if not mask >> i & 1]
                fc = _mean(fgs)
                bc = _mean(bgs) if bgs else fc
                err = 0
                for i in range(4):
                    c = fc if mask >> i & 1 else bc
                    err += ((q[i][0] - c[0]) ** 2 * 3 + (q[i][1] - c[1]) ** 2 * 4
                            + (q[i][2] - c[2]) ** 2 * 2)
                if best is None or err < best[0]:
                    best = (err, mask, fc, bc)
            _, mask, fc, bc = best
            s += fg(fc) + bg(bc) + QUAD[mask]
        out.append(s + RESET)
    return out


def art_chafa(path, cols, rows):
    if not shutil.which("chafa"):
        return None
    try:
        out = subprocess.run(
            ["chafa", "--format", "symbols", "--symbols", "block",
             "--size", f"{cols}x{rows}", "--stretch", "--polite", "on",
             "--animate", "off", path],
            capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [ln for ln in out.split("\n") if ln.strip()]
    lines = [re.sub(r"\x1b\[\?25[hl]", "", ln) + RESET for ln in lines]
    return lines[:rows] if lines else None


# ------------------------------------------ images (Kitty graphics protocol) --
def supports_graphics(fd, out):
    """Ask the terminal (herdr) whether it takes images. DA1 marks the end."""
    out.write("\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c")
    out.flush()
    buf, end = b"", time.monotonic() + 0.7
    while time.monotonic() < end and not re.search(rb"\x1b\[\?[0-9;]*c", buf):
        if select.select([fd], [], [], 0.1)[0]:
            buf += os.read(fd, 1024)
    return b"_Gi=31;OK" in buf


def cell_pixels():
    """(width, height) of a cell, in pixels."""
    try:
        rows, cols, xp, yp = struct.unpack(
            "HHHH", fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, bytes(8)))
        if rows and cols and xp and yp:
            return xp / cols, yp / rows
    except OSError:
        pass
    return 9.0, 18.0


def art_png(path, cols, rows, out_rows, cell):
    """Pixel-art cover as a PNG: the square art is reduced to a small grid and
    each cell of the grid is painted as a PIXEL x PIXEL block of screen pixels,
    centred on a transparent canvas the exact size of cols x out_rows cells."""
    try:
        with open(path, "rb") as f:
            dec = png_pixels(f.read())
        if not dec:
            return None
        pw, ph = cell
        shown = int(min(cols * pw, rows * ph))      # side on screen, in pixels
        block = max(1, min(PIXEL, shown))
        n = shown // block
        grid = sample_grid(dec, n, n)
    except (OSError, zlib.error, struct.error, ValueError, IndexError, TypeError):
        return None
    side = n * block
    width = max(side, round(cols * pw))
    height = max(side, round(out_rows * ph))
    left, top = (width - side) // 2, (height - side) // 2
    pad_l, pad_r = bytes(left * 4), bytes((width - side - left) * 4)
    empty = bytes(width * 4)
    art = []
    for line in grid:
        row = b"".join(bytes((*colour, 255)) * block for colour in line)
        art += [pad_l + row + pad_r] * block
    full = [empty] * top + art + [empty] * (height - side - top)
    raw = b"".join(b"\x00" + r for r in full)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


DELETE_IMAGE = f"\x1b_Ga=d,d=I,i={IMG_ID},q=2\x1b\\"


def show_image(png, cols, rows):
    """Escape sequence that places the image in the top left corner."""
    data = base64.b64encode(png).decode()
    parts = [data[i:i + 4096] for i in range(0, len(data), 4096)]
    out = ["\x1b[1;1H"]
    for n, part in enumerate(parts):
        keys = f"a=T,f=100,i={IMG_ID},c={cols},r={rows},C=1,q=2," if n == 0 else ""
        out.append(f"\x1b_G{keys}m={int(n < len(parts) - 1)};{part}\x1b\\")
    return "".join(out)


class ArtLoader:
    """Fetch and render the cover in a thread, so drawing never blocks."""

    def __init__(self, cols, rows, out_rows=None, cell=None):
        self.cell = cell       # pixels per cell; None = draw with blocks
        self.image = None
        self.cols, self.rows = cols, rows
        self.out_rows = max(rows, out_rows or rows)
        self.url = None
        self.lines = None
        self.lock = threading.Lock()

    def request(self, url):
        if url == self.url:
            return
        self.url = url
        with self.lock:
            self.lines = self.image = None
        if url:
            threading.Thread(target=self._load, args=(url,), daemon=True).start()

    def _load(self, url):
        path = None
        if url.startswith("file://"):
            path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
        elif url.startswith(("http://", "https://")):
            cache = os.path.join(STATE_DIR, "art")
            os.makedirs(cache, exist_ok=True)
            path = os.path.join(cache, hashlib.sha1(url.encode()).hexdigest())
            if not os.path.exists(path):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "nowplaying"})
                    with urllib.request.urlopen(req, timeout=5) as r:
                        data = r.read(5_000_000)
                    with open(path + ".tmp", "wb") as f:
                        f.write(data)
                    os.replace(path + ".tmp", path)
                except (OSError, ValueError):
                    return
        if not path or not os.path.exists(path):
            return
        if self.cell:
            png = art_png(path, self.cols, self.rows, self.out_rows, self.cell)
            if png:
                with self.lock:
                    if self.url == url:
                        self.image = png
                return
        lines = art_halfblocks(path, self.cols, self.rows, self.out_rows)
        if not lines:
            lines = art_chafa(path, self.cols, self.rows)
            if lines:  # chafa: centred by whole rows
                top = (self.out_rows - len(lines)) // 2
                lines = [" " * self.cols] * top + lines
        with self.lock:
            if self.url == url:
                self.lines = lines

    def get(self):
        with self.lock:
            return self.lines


# ------------------------------------------------------------------ cava ----
BLOCKS = " ▁▂▃▄▅▆▇█"


class Cava:
    def __init__(self):
        self.proc = None
        self.bars = 0
        self.rows = 0
        self.buf = b""
        self.values = []   # latest cava frame
        self.shown = []    # what is drawn (with decay)

    def start(self, bars, rows):
        if self.proc and bars == self.bars and rows == self.rows:
            return
        self.stop()
        self.bars, self.rows, self.values = bars, rows, []
        self.shown = [0.0] * bars
        if bars <= 0 or rows <= 0 or not shutil.which("cava"):
            return
        conf = os.path.join(STATE_DIR, "cava.conf")
        with open(conf, "w") as f:
            f.write(f"""[general]
framerate = {FPS}
bars = {bars}
autosens = 1

[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = {rows * 8}
bar_delimiter = 59
frame_delimiter = 10
channels = mono

[smoothing]
noise_reduction = 77
""")
        try:
            self.proc = subprocess.Popen(["cava", "-p", conf], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL,
                                         stdin=subprocess.DEVNULL)
            os.set_blocking(self.proc.stdout.fileno(), False)
        except OSError:
            self.proc = None

    def fileno(self):
        return self.proc.stdout.fileno() if self.proc else None

    def read(self):
        if not self.proc:
            return
        try:
            chunk = os.read(self.proc.stdout.fileno(), 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:  # cava exited
            self.stop()
            return
        self.buf += chunk
        if b"\n" in self.buf:
            *frames, self.buf = self.buf.split(b"\n")
            last = frames[-1].strip(b";").split(b";")
            try:
                self.values = [int(v) for v in last if v]
            except ValueError:
                pass

    def stop(self):
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                try:
                    self.proc.kill()
                except OSError:
                    pass
            self.proc = None

    def tick(self, playing):
        """Follow cava while playing; otherwise let the bars fall."""
        if len(self.shown) != self.bars:
            self.shown = [0.0] * self.bars
        for i in range(self.bars):
            if playing and i < len(self.values):
                self.shown[i] = float(self.values[i])
            else:
                self.shown[i] *= 0.8
                if self.shown[i] < 0.5:
                    self.shown[i] = 0.0

    def render(self):
        """Rows, top to bottom: one bar per column, terminal colour."""
        rows = self.rows
        lines = []
        for r in range(rows):
            level = (rows - 1 - r) * 8
            s = ""
            for v in self.shown:
                k = max(0, min(8, int(v) - level))
                if r == rows - 1 and k == 0:
                    s += DIM + "▁" + NORMAL   # faint baseline
                else:
                    s += BLOCKS[k]
            lines.append(s)
        return lines


# ------------------------------------------------------------------- app ----
def progress_bar(frac, width):
    """Two states: █ played, ░ remaining."""
    full = int(max(0.0, min(1.0, frac)) * width)
    return "█" * full + "░" * (width - full)


class App:
    def __init__(self):
        self.track = None
        self.instance = ""
        self.cava = Cava()
        self.art = None
        self.art_rows = self.art_cols = self.out_rows = 0
        self.graphics = False
        self.cell = None
        self.sent = None       # image currently on screen
        self.size = (0, 0)
        self.geo = {}
        self.marquee = 0
        self.marquee_at = 0.0
        self.last_frame = None

    def resize(self):
        try:
            W, H = os.get_terminal_size(sys.stdout.fileno())
        except OSError:
            W, H = 60, 4
        self.size = (W, H)
        art_rows = max(1, min(4, H))
        art_cols = art_rows * 2
        x0 = art_cols + 2
        cw = max(8, W - x0)
        cava_rows = max(0, min(2, H - 4))
        self.geo = dict(x0=x0, cw=cw, cava_rows=cava_rows)
        out_rows = max(art_rows, min(H, 5))   # height of the text column
        cell = cell_pixels() if self.graphics else None
        if (art_rows, art_cols, out_rows, cell) != (self.art_rows, self.art_cols,
                                                    self.out_rows, self.cell):
            self.cell = cell
            self.art_rows, self.art_cols, self.out_rows = art_rows, art_cols, out_rows
            self.art = ArtLoader(art_cols, art_rows, out_rows, cell)
            if self.track:
                self.art.request(self.track.art)
        self.cava.start(cw, cava_rows)
        self.last_frame = None
        if self.sent is not None:   # place the image again after a resize
            sys.stdout.write(DELETE_IMAGE)
            self.sent = None

    def poll(self):
        t = poll_players(self.instance)
        old = self.track
        self.track = t
        new_inst = t.instance if t else ""
        if new_inst != self.instance:
            self.instance = new_inst
            try:
                with open(os.path.join(STATE_DIR, "player"), "w") as f:
                    f.write(new_inst)
            except OSError:
                pass
        if not old or not t or (old.title, old.artist) != (t.title, t.artist):
            self.marquee = 0
            self.marquee_at = time.monotonic()
        if self.art:
            self.art.request(t.art if t else None)

    def act(self, what):
        cmd = {"prev": "previous", "next": "next", "toggle": "play-pause"}[what]
        control(self.instance, cmd)
        if what == "toggle" and self.track:
            self.track.pos = self.track.position()
            self.track.pos_at = time.monotonic()
            self.track.status = "Paused" if self.track.status == "Playing" else "Playing"

    def frame(self):
        W, H = self.size
        x0, cw, crows = self.geo["x0"], self.geo["cw"], self.geo["cava_rows"]
        t = self.track
        playing = bool(t and t.status == "Playing")
        now = time.monotonic()
        self.cava.tick(playing)

        # row order depends on height: title, artist, cava..., progress
        order = ["title"]
        if H >= 3:
            order.append("artist")
        order += ["cava"] * crows
        if H >= 5:
            order.append("gap")      # empty row between cava and the bar
        if H >= 2:
            order.append("progress")
        order = order[:H]

        title = (t.title or "Untitled") if t else "Nothing playing"
        if swidth(title) > cw:
            loop = title + "     "
            if playing:
                hold = 1.5 if self.marquee == 0 else 0.25
                if now - self.marquee_at > hold:
                    self.marquee = (self.marquee + 1) % len(loop)
                    self.marquee_at = now
            title_s = window(loop, self.marquee, cw)
        else:
            title_s = fit(title, cw)
        artist = (t.artist or t.album) if t else ""

        cava_lines = self.cava.render()
        col, ci = [], 0
        for i, kind in enumerate(order):
            if kind == "title":
                col.append(BOLD + title_s + RESET)
            elif kind == "artist":
                col.append(DIM + fit(artist, cw) + RESET)
            elif kind == "gap":
                col.append(" " * cw)
            elif kind == "cava":
                col.append(cava_lines[ci] if ci < len(cava_lines) else " " * cw)
                ci += 1
            else:  # full-width progress
                if t and t.length and cw >= 16:
                    p = t.position() or 0
                    a, b = fmt_time(p), fmt_time(t.length)
                    bar = progress_bar(p / t.length, cw - len(a) - len(b) - 2)
                    col.append(f"{DIM}{a}{RESET} {bar} {DIM}{b}{RESET}")
                else:
                    col.append(" " * cw)

        art = self.art.get() if (t and self.art) else None
        ac, ar = self.art_cols, self.art_rows

        def art_line(i):
            if art and i < len(art):
                return art[i]
            if i == self.out_rows // 2 and ar:
                return " " * (ac // 2 - 1) + DIM + I_NOTE + RESET + " " * (ac - ac // 2)
            return " " * ac

        image = self.art.image if (t and self.art) else None
        out = []
        for i in range(len(col)):
            if image:   # leave the image columns alone
                out.append(f"\x1b[{i + 1};{ac + 1}H\x1b[K  {col[i]}{RESET}")
            else:
                out.append(f"\x1b[{i + 1};1H\x1b[2K{art_line(i)}  {col[i]}{RESET}")
        return "".join(out), image

    def draw(self, out):
        f, image = self.frame()
        prefix = ""
        if image is not self.sent:
            if self.sent is not None:
                prefix += DELETE_IMAGE
            if image:   # clear the columns, then place the image
                prefix += "".join(f"\x1b[{i + 1};1H" + " " * self.art_cols
                                  for i in range(self.out_rows))
                prefix += show_image(image, self.art_cols, self.out_rows)
            self.sent = image
        if prefix or f != self.last_frame:
            out.write(prefix + f)
            out.flush()
            self.last_frame = f


def log_error():
    import traceback
    try:
        with open(os.path.join(STATE_DIR, "error.log"), "a") as f:
            f.write(time.strftime("%F %T ") + traceback.format_exc() + "\n")
    except OSError:
        pass


MOUSE_RE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")


def main():
    if not shutil.which("playerctl"):
        print("playerctl is missing; please install it")
        time.sleep(5)
        return 1
    stdin = sys.stdin.fileno()
    out = sys.stdout
    old = termios.tcgetattr(stdin)
    app = App()
    stop = {"flag": False}

    def on_signal(sig, _frm):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGHUP, on_signal)
    winch = {"flag": False}
    signal.signal(signal.SIGWINCH, lambda *_: winch.__setitem__("flag", True))

    try:
        tty.setcbreak(stdin)
        out.write("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[2J")
        out.flush()
        app.graphics = IMAGE != "blocks" and supports_graphics(stdin, out)
        app.resize()
        app.poll()
        next_poll = time.monotonic() + POLL
        inbuf = b""
        while not stop["flag"]:
            if winch["flag"]:
                winch["flag"] = False
                app.resize()
            fds = [stdin]
            if app.cava.fileno() is not None:
                fds.append(app.cava.fileno())
            try:
                r, _, _ = select.select(fds, [], [], 1 / FPS)
            except InterruptedError:
                r = []
            cfd = app.cava.fileno()
            if cfd is not None and cfd in r:
                app.cava.read()
            if stdin in r:
                data = os.read(stdin, 1024)
                if not data:
                    break
                inbuf += data
                keys = MOUSE_RE.sub(b"", inbuf)
                inbuf = b""
                if keys.startswith(b"\x1b") and len(keys) > 1:
                    keys = b""  # ignore other escape sequences
                for k in keys.decode(errors="ignore"):
                    if k in " p":
                        app.act("toggle")
                    elif k == "n":
                        app.act("next")
                    elif k == "b":
                        app.act("prev")

            now = time.monotonic()
            try:
                if now >= next_poll:
                    next_poll = now + POLL
                    app.poll()
                app.draw(out)
            except OSError:  # the terminal went away
                break
            except Exception:  # a drawing bug must never close the player
                log_error()
                app.last_frame = None
    finally:
        app.cava.stop()
        try:
            out.write(DELETE_IMAGE + "\x1b[?7h\x1b[?25h\x1b[?1049l")
            out.flush()
            termios.tcsetattr(stdin, termios.TCSADRAIN, old)
        except (OSError, termios.error):
            pass
    return 0


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
    except OSError:
        pass
    os._exit(code or 0)  # skip the final flush: the terminal may be gone
