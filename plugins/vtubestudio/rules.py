"""
Rules: "when THIS happens on stream, do THAT to the VTube Studio model".

A rule is a plain dict, kept as JSON in the plugin's own database (store.py). The dashboard page
(pages/vts.js) builds them; everything it sends goes through ``clean_rule`` first, so a rule in the
database only ever holds values from the lists below or short checked text.

    {
      "id": "r1a2b3c4",            made here (new_id), never typed
      "name": "Boop",              shown on the page and on the Live card button
      "enabled": true,
      "button": true,              a quick button on the Live controls card
      "when": {
        "type": "command",         one of WHEN_TYPES
        "word": "boop",            command: !boop (no "!"); chat: words anywhere in a message
        "kinds": ["follow"],       alert: which alert kinds (core/alerts.py KINDS); empty = any
        "min_amount": 0,           alert: only paid alerts at least this big (bits, $ ...); 0 = any
        "who": "everyone",         command / chat: everyone / subs / mods (WHO)
        "platforms": [],           empty = every platform; else twitch / youtube / kick
        "cost": 0                  command / chat: Stream Core points the chatter pays (0 = free)
      },
      "cooldown_sec": 10,          whole chat: the rule rests this long after it ran
      "reply": "",                 optional chat line, {name} = who set it off
      "steps": [ {...}, ... ]      what happens, in order (STEP_TYPES; actions.py runs them)
    }

Who calls this: plugin.py (matching chat lines and alerts), routes.py (saving from the page),
store.py (reading back). The step types must stay in step with actions.py ``run_step`` and with the
step editor in pages/vts.js (STEP_LABELS there).
"""

from __future__ import annotations

import re
import secrets
from typing import Any, Optional

WHEN_TYPES = ("command", "alert", "chat", "button")   # button = only from the Live card / dashboard
WHO = ("everyone", "subs", "mods")
PLATFORMS = ("twitch", "youtube", "kick")
# Alert kinds the rule picker offers; the same names as Stream Core's core/alerts.py KINDS
# ("flag" is left out: it is a moderation note, not something to celebrate on the model).
ALERT_KINDS = ("follow", "subscribe", "resub", "gift", "raid", "host", "bits", "superchat", "donation",
               "supersticker", "jewels", "kicks", "powerup", "celebration", "charity", "hypetrain",
               "member", "member_milestone", "member_gift")
STEP_TYPES = ("hotkey", "expression", "move", "tint", "item", "wait")
MOVES = ("shake", "hop", "spin", "zoom", "wobble", "home")      # actions.py MOVE_SCRIPTS
ITEM_PLACES = ("throw", "random", "top", "center")              # actions.py drop_item

MAX_RULES = 100
MAX_STEPS = 8
MAX_SECONDS = 300          # longest "for N seconds" / wait / cooldown we keep (cooldown: MAX_COOLDOWN)
MAX_COOLDOWN = 3600
MAX_COST = 1_000_000

WORD_RE = re.compile(r"[a-z0-9_]{1,30}\Z")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\Z")
ID_RE = re.compile(r"r[0-9a-f]{8}\Z")


def new_id() -> str:
    """A fresh rule id ("r" + 8 hex)."""
    return "r" + secrets.token_hex(4)


def _text(v: Any, limit: int) -> str:
    """Short one-line text: control characters dropped, trimmed, cut to ``limit``."""
    s = "".join(ch for ch in str(v or "") if ch >= " " and ch != "\x7f")
    return s.strip()[:limit]


def _num(v: Any, lo: float, hi: float, default: float) -> float:
    """A number clamped to lo..hi (default when it isn't one)."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    if n != n:            # NaN
        return default
    return max(lo, min(hi, n))


def _pick(v: Any, allowed: tuple, default: str) -> str:
    s = str(v or "").strip().lower()
    return s if s in allowed else default


def clean_step(raw: Any) -> Optional[dict]:
    """One step as actions.py expects it, or None when it can't be one. Names of hotkeys,
    expressions and items are VTS's own ids / file names: kept as text, checked by VTS when run."""
    if not isinstance(raw, dict):
        return None
    do = _pick(raw.get("do"), STEP_TYPES, "")
    if do == "hotkey":
        hk = _text(raw.get("hotkey"), 100)
        return {"do": do, "hotkey": hk, "label": _text(raw.get("label"), 60) or hk} if hk else None
    if do == "expression":
        f = _text(raw.get("file"), 120)
        if not f.lower().endswith(".exp3.json"):
            return None
        # seconds: 0 = leave it on (or off); else switch it back after that long
        return {"do": do, "file": f, "on": bool(raw.get("on", True)),
                "seconds": round(_num(raw.get("seconds"), 0, MAX_SECONDS, 5), 1)}
    if do == "move":
        return {"do": do, "move": _pick(raw.get("move"), MOVES, "shake")}
    if do == "tint":
        color = str(raw.get("color") or "")
        if not COLOR_RE.match(color):
            return None
        return {"do": do, "color": color.lower(), "seconds": round(_num(raw.get("seconds"), 0.5, MAX_SECONDS, 5), 1)}
    if do == "item":
        f = _text(raw.get("file"), 120)
        if not f or "/" in f or "\\" in f:
            return None
        return {"do": do, "file": f, "place": _pick(raw.get("place"), ITEM_PLACES, "throw"),
                "size": round(_num(raw.get("size"), 0.05, 1.0, 0.32), 2),
                "seconds": round(_num(raw.get("seconds"), 0.5, MAX_SECONDS, 4), 1)}
    if do == "wait":
        return {"do": do, "seconds": round(_num(raw.get("seconds"), 0.1, 30, 1), 1)}
    return None


def clean_rule(raw: Any, rule_id: str = "") -> dict:
    """The rule as it may be stored: every value picked from our lists or checked. Raises ValueError
    with a message for the page when it can't work (a command without a word, no steps ...)."""
    if not isinstance(raw, dict):
        raise ValueError("a rule must be an object")
    when_raw = raw.get("when") if isinstance(raw.get("when"), dict) else {}
    kind = _pick(when_raw.get("type"), WHEN_TYPES, "button")
    when: dict = {"type": kind}
    if kind == "command":
        word = str(when_raw.get("word") or "").strip().lower().lstrip("!")
        if not WORD_RE.match(word):
            raise ValueError("The command needs a word of letters, digits or _ (like boop for !boop)")
        when["word"] = word
    elif kind == "chat":
        phrase = _text(when_raw.get("word"), 60).lower()
        if len(phrase) < 2:
            raise ValueError("Type the word or words to listen for (at least 2 letters)")
        when["word"] = phrase
    if kind in ("command", "chat"):
        when["who"] = _pick(when_raw.get("who"), WHO, "everyone")
        when["cost"] = int(_num(when_raw.get("cost"), 0, MAX_COST, 0))
    if kind == "alert":
        kinds = when_raw.get("kinds") if isinstance(when_raw.get("kinds"), list) else []
        when["kinds"] = [k for k in ALERT_KINDS if k in {str(x).strip().lower() for x in kinds}]
        when["min_amount"] = round(_num(when_raw.get("min_amount"), 0, 1_000_000, 0), 2)
    if kind != "button":
        plats = when_raw.get("platforms") if isinstance(when_raw.get("platforms"), list) else []
        when["platforms"] = [p for p in PLATFORMS if p in {str(x).strip().lower() for x in plats}]
    steps_raw = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    steps = [s for s in (clean_step(x) for x in steps_raw[:MAX_STEPS]) if s]
    if not steps:
        raise ValueError("Add at least one thing for the model to do")
    rid = rule_id if ID_RE.match(rule_id or "") else new_id()
    return {
        "id": rid,
        "name": _text(raw.get("name"), 60) or (("!" + when["word"]) if kind == "command" else "Rule"),
        "enabled": bool(raw.get("enabled", True)),
        "button": bool(raw.get("button", kind == "button")),
        "when": when,
        "cooldown_sec": int(_num(raw.get("cooldown_sec"), 0, MAX_COOLDOWN, 0)),
        "reply": _text(raw.get("reply"), 200),
        "steps": steps,
    }


# ---------------------------------------------------------------------- matching

def platform_ok(rule: dict, platform: str) -> bool:
    plats = rule["when"].get("platforms") or []
    return not plats or str(platform or "").lower() in plats


def who_ok(rule: dict, user) -> bool:
    """everyone / subs (subscribers, members, mods count too) / mods (mods and the broadcaster)."""
    who = rule["when"].get("who") or "everyone"
    if who == "everyone":
        return True
    # the streamer's own account carries the "broadcaster" badge (Twitch / Kick; YouTube "owner")
    badges = {str(b).lower() for b in (getattr(user, "badges", None) or [])}
    is_mod = bool(getattr(user, "is_mod", False)) or bool(badges & {"broadcaster", "owner"})
    if who == "mods":
        return is_mod
    return is_mod or bool(getattr(user, "is_subscriber", False))


def command_word(message: str) -> str:
    """"!Boop hi" -> "boop"; "" when the line isn't a !command."""
    m = re.match(r"\s*!([A-Za-z0-9_]{1,30})(?:\s|\Z)", message or "")
    return m.group(1).lower() if m else ""


def chat_hits(rule: dict, message: str) -> bool:
    """A chat rule's words appear in the message as whole words (any case): "hi" matches "hi chat",
    not "this"."""
    phrase = rule["when"].get("word") or ""
    if not phrase:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", (message or "").lower()) is not None


def rules_for_chat(rules: list[dict], event) -> list[dict]:
    """The enabled command / chat rules a chat line sets off (who and platform checked here;
    cooldowns and points in plugin.py)."""
    plat = getattr(event.platform, "value", str(event.platform or ""))
    word = command_word(event.message)
    out = []
    for r in rules:
        if not r.get("enabled"):
            continue
        kind = r["when"]["type"]
        if kind == "command":
            hit = bool(word) and word == r["when"].get("word")
        elif kind == "chat":
            hit = not word and chat_hits(r, event.message)     # a !command line is never a chat word hit
        else:
            continue
        if hit and platform_ok(r, plat) and who_ok(r, event.user):
            out.append(r)
    return out


def rules_for_alert(rules: list[dict], payload: dict) -> list[dict]:
    """The enabled alert rules a Stream Core alert sets off (core/alerts.py build_alert payload)."""
    kind = str(payload.get("kind") or "").lower()
    plat = str(payload.get("platform") or "").lower()
    try:
        amount = float(payload.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    out = []
    for r in rules:
        if not r.get("enabled") or r["when"]["type"] != "alert":
            continue
        kinds = r["when"].get("kinds") or []
        if kinds and kind not in kinds:
            continue
        if not kinds and kind not in ALERT_KINDS:
            continue
        if r["when"].get("min_amount") and amount < float(r["when"]["min_amount"]):
            continue
        if platform_ok(r, plat):
            out.append(r)
    return out


def fill_reply(text: str, name: str) -> str:
    """The rule's chat line with {name} filled in (nothing else is replaced)."""
    return (text or "").replace("{name}", name or "someone")
