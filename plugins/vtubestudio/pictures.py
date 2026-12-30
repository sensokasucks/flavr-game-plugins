"""
Pictures that aren't in VTube Studio's Items folder, made ready to throw at the model: the emotes in a
chat line, a chatter's profile picture, one of Stream Core's reaction pictures / Stored files, or an
emoji (🍅 → a bundled Twemoji picture).

VTube Studio (VTS) loads such a picture as an item when the plugin sends its bytes (ItemLoadRequest
``customDataBase64``), only after the streamer allowed "load custom images" once (the
LoadCustomImagesAsItems permission, asked by plugin.py). VTS's rules for that data (README "Custom
Data Items"): PNG / JPG / GIF, 64..2048 px on each side, under 5 MB, a GIF's frames all one size.
``prepare`` makes a picture fit those rules (with Pillow, which Stream Core already ships for chatter
pictures); without Pillow a picture that already fits is still sent as it is.

Where pictures may come from (``allowed_url``): only https addresses on the emote / avatar hosts Stream
Core's chat adapters use (ALLOWED_HOSTS), and Core's own picture folders (/media/, /reactions/images/,
read from Core at ``core_url``). Chatters never type an address that gets fetched.

Who calls this: actions.py (the "picture" step and played reactions) through ``Pictures.get``.
The bundled emoji live in emoji/<codepoints>.png (Twemoji by Twitter / jdecked, CC-BY 4.0, see
emoji/LICENSE.md); ``emoji_file`` finds them.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("plugins.vtubestudio.pictures")

EMOJI_DIR = Path(__file__).resolve().parent / "emoji"
MAX_BYTES = 5 * 1024 * 1024 - 1          # VTS: smaller than 5 MB
MIN_SIDE, MAX_SIDE = 64, 2048            # VTS: each side 64..2048 px
SMALL_TARGET = 128                       # a too-small emote is scaled up to this (px, its long side)
FETCH_TIMEOUT_SEC = 6.0
CACHE_SIZE = 120                         # prepared pictures kept in memory (each at most 5 MB, most ~20 KB)
# Hosts Stream Core's adapters take emotes and chatter pictures from (adapters/twitch_emotes.py,
# Kick, YouTube). A subdomain of one counts (yt3.ggpht.com ...).
ALLOWED_HOSTS = ("static-cdn.jtvnw.net", "cdn.betterttv.net", "cdn.frankerfacez.com", "cdn.7tv.app",
                 "files.kick.com", "kick.com", "ggpht.com", "googleusercontent.com", "ytimg.com")
LOCAL_PREFIXES = ("/media/", "/reactions/images/")     # Core's own picture folders (served to overlays)


def _sniff(data: bytes) -> str:
    """png / jpg / gif / webp / "" from the first bytes (never trust a name or a header)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def allowed_url(url: str) -> bool:
    """True for an https address on ALLOWED_HOSTS, or a path in Core's own picture folders."""
    u = str(url or "")
    if u.startswith(LOCAL_PREFIXES) and ".." not in u and "\\" not in u:
        return True
    try:
        parts = urlsplit(u)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password or parts.port not in (None, 443):
        return False
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def bigger_emote_url(url: str) -> str:
    """The largest size of an emote the CDN offers (VTS refuses pictures under 64 px; Twitch "2.0"
    is 56 px): Twitch 2.0 -> 3.0 (112 px), BTTV 2x -> 3x, FFZ /2 -> /4, 7TV 2x.webp -> 4x.png/.gif."""
    u = str(url or "")
    u = re.sub(r"(static-cdn\.jtvnw\.net/emoticons/v2/[^/]+/[^/]+/[^/]+/)[0-9.]+$", r"\g<1>3.0", u)
    u = re.sub(r"(cdn\.betterttv\.net/emote/[^/]+/)[0-9]x$", r"\g<1>3x", u)
    u = re.sub(r"(cdn\.frankerfacez\.com/emote/[0-9]+/)[0-9]$", r"\g<1>4", u)
    u = re.sub(r"(cdn\.7tv\.app/emote/[^/]+/)[0-9]x\.(webp|avif)$", r"\g<1>4x.png", u)
    return u


def emoji_file(text: str) -> Optional[Path]:
    """The bundled picture for an emoji ("🍅" -> emoji/1f345.png), or None when it isn't bundled.
    Variation selectors (U+FE0F) are dropped, like Twemoji's own file names."""
    t = str(text or "").strip()
    if not t or len(t) > 8:
        return None
    code = "-".join(f"{ord(ch):x}" for ch in t if ord(ch) != 0xFE0F)
    p = EMOJI_DIR / f"{code}.png"
    return p if code and p.is_file() else None


def emoji_list() -> list[str]:
    """Every bundled emoji as text, for the page's picker."""
    out = []
    for p in sorted(EMOJI_DIR.glob("*.png")):
        try:
            out.append("".join(chr(int(c, 16)) for c in p.stem.split("-")))
        except ValueError:
            continue
    return out


def prepare(data: bytes) -> tuple[bytes, str]:
    """Make picture bytes fit VTS's rules. Returns (bytes, "png" | "jpg" | "gif"); raises ValueError
    when it can't be made to fit. WebP becomes PNG (its first frame), a too-small picture is scaled up to
    SMALL_TARGET, a too-big one down to MAX_SIDE; a GIF that already fits stays animated."""
    kind = _sniff(data)
    if not kind:
        raise ValueError("not a picture VTube Studio can show")
    try:
        from PIL import Image
    except ImportError:          # no Pillow: only what already fits
        if kind == "webp" or len(data) > MAX_BYTES:
            raise ValueError("this picture needs Pillow to be converted") from None
        return data, kind
    try:
        im = Image.open(io.BytesIO(data))
        w, h = im.size
    except Exception as exc:
        raise ValueError(f"picture not readable: {exc}") from None
    fits = MIN_SIDE <= w <= MAX_SIDE and MIN_SIDE <= h <= MAX_SIDE and len(data) <= MAX_BYTES
    if fits and kind in ("png", "jpg", "gif"):
        return data, kind
    if kind == "gif" and getattr(im, "is_animated", False) and len(data) <= MAX_BYTES:
        frames = _resize_gif(im)
        if frames is not None:
            return frames, "gif"
    im.seek(0)
    im = im.convert("RGBA")
    scale = 1.0
    if max(w, h) > MAX_SIDE:
        scale = MAX_SIDE / max(w, h)
    elif min(w, h) < MIN_SIDE:
        scale = max(SMALL_TARGET / max(w, h), MIN_SIDE / min(w, h))
    if scale != 1.0:
        im = im.resize((max(MIN_SIDE, min(MAX_SIDE, round(w * scale))),
                        max(MIN_SIDE, min(MAX_SIDE, round(h * scale)))), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    blob = out.getvalue()
    if len(blob) > MAX_BYTES:
        raise ValueError("picture too big for VTube Studio")
    return blob, "png"


def _resize_gif(im) -> Optional[bytes]:
    """An animated GIF scaled so each side is 64..2048 px, frames and timing kept; None on failure."""
    try:
        from PIL import Image, ImageSequence
        w, h = im.size
        scale = MAX_SIDE / max(w, h) if max(w, h) > MAX_SIDE else max(SMALL_TARGET / max(w, h), MIN_SIDE / min(w, h))
        size = (max(MIN_SIDE, min(MAX_SIDE, round(w * scale))), max(MIN_SIDE, min(MAX_SIDE, round(h * scale))))
        frames = [f.convert("RGBA").resize(size, Image.NEAREST) for f in ImageSequence.Iterator(im)][:1024]
        out = io.BytesIO()
        frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], loop=0,
                       duration=im.info.get("duration", 60), disposal=2)
        blob = out.getvalue()
        return blob if len(blob) <= MAX_BYTES else None
    except Exception:
        log.debug("GIF resize failed", exc_info=True)
        return None


def vts_name(data: bytes, kind: str) -> str:
    """The file name VTS wants with custom data: letters / digits / hyphens, 8..32 characters, ending in
    the picture's type. Same picture = same name."""
    return "sc-" + hashlib.sha256(data).hexdigest()[:20] + "." + kind


class Pictures:
    """Fetches and prepares pictures, keeping the last CACHE_SIZE in memory (an emote thrown a hundred
    times is fetched once). ``core_url`` gives Stream Core's own address for /media/ pictures."""

    def __init__(self, core_url: Callable[[], str]):
        self._core_url = core_url
        self._cache: "OrderedDict[str, tuple[bytes, str]]" = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}

    def _remember(self, key: str, value: tuple[bytes, str]) -> None:
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)

    async def get(self, *, url: str = "", emoji: str = "") -> tuple[bytes, str]:
        """(bytes, kind) of a picture ready for VTS: an emoji (bundled), or an address (allowed_url).
        Raises ValueError with a plain reason when there is none."""
        if emoji:
            p = emoji_file(emoji)
            if p is None:
                raise ValueError(f"no picture for {emoji}")
            key = "emoji:" + p.name
            if key not in self._cache:
                self._remember(key, prepare(await asyncio.to_thread(p.read_bytes)))
            return self._cache[key]
        if not allowed_url(url):
            raise ValueError("that picture's address isn't one Stream Core fetches from")
        key = "url:" + url
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:                   # ten throws of one new emote: one download
            if key not in self._cache:
                data = await self._fetch(url)
                self._remember(key, await asyncio.to_thread(prepare, data))
        self._locks.pop(key, None)
        return self._cache[key]

    async def _fetch(self, url: str) -> bytes:
        full = (self._core_url().rstrip("/") + url) if url.startswith("/") else bigger_emote_url(url)
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SEC, follow_redirects=False) as client:
            got = await self._get(client, full)
            if got is None and full != url and not url.startswith("/"):
                got = await self._get(client, url)          # the bigger size doesn't exist: the original
        if got is None:
            raise ValueError("picture couldn't be fetched")
        return got

    @staticmethod
    async def _get(client, url: str) -> Optional[bytes]:
        """The body of one GET, at most MAX_BYTES + 1 (then too big), None on any failure."""
        try:
            async with client.stream("GET", url) as r:
                if r.status_code != 200:
                    return None
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES * 3:          # WebP / huge GIF are shrunk later; past this: give up
                        return None
                return bytes(buf)
        except httpx.HTTPError:
            return None
