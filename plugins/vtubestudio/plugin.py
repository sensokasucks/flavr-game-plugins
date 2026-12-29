"""
VTube Studio for Stream Core: chat commands, chat words and stream alerts from every platform Core
listens to (Twitch, YouTube, Kick) set off hotkeys, expressions, model moves, colour tints and item
drops in VTube Studio. VTube Studio's own built-in link only knows Twitch; this goes through Core,
so a YouTube Super Chat or a Kick follow can move the model too.

How it fits together:
  vts.py      the WebSocket link to VTube Studio's plugin API (127.0.0.1:8001), approval token
  rules.py    what a rule is ("when !boop, do hotkey Wave + shake"), matching chat lines / alerts
  actions.py  what each step sends to VTube Studio (moves, tints, items with their timers)
  store.py    rules + token in the plugin's own database
  routes.py   /api/vtubestudio/* for the dashboard page and the Live card
  pages/      index.html (Setup › Stream look › VTube Studio: rules + connection),
              card.html (Live controls card: a button per rule ticked "Live button", only while connected)

Who calls this: Stream Core's plugin loader (core/plugins.py) creates ``VTubeStudio`` when
``vtubestudio.enabled`` is true and calls start() / stop(). Chat lines and alerts arrive from Core's
event bus (``bus.on_chat`` / ``bus.on_alert``, after Core's own handling). Settings:
``vtubestudio.host`` / ``port`` (Settings → Plugins card; a change needs a Core restart), ``announce``
(say rule replies in chat) and ``max_running`` on the plugin's page.

Never for hidden chatters: names on the picture hide list (``avatars.hide``) and red-flagged
chatters set nothing off, the same people Stream Rooms and the overlays leave out.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from core.avatar_store import parse_hide
from core.models import ExecuteRequest, Platform
from core.plugin_api import BasePlugin

from .actions import Actions
from .routes import add_routes
from .rules import clean_rule, fill_reply, rules_for_alert, rules_for_chat
from .store import Store
from .vts import VTSClient, VTSError

log = logging.getLogger("plugins.vtubestudio")

RED_FLAG_REFRESH_SEC = 60     # how often Core's red-flag list is read again
MAX_RUNNING_DEFAULT = 4       # rules running at once; more are dropped with a Stream events note
LIST_REFRESH_MIN_SEC = 2      # the page's Refresh can't hammer VTS (its item list scan can lag VTS)


class VTubeStudio(BasePlugin):
    name = "vtubestudio"

    def __init__(self, config: dict, ctx=None):
        super().__init__(config, ctx)
        self.store: Optional[Store] = None
        self.client: Optional[VTSClient] = None
        self.actions: Optional[Actions] = None
        self.rules: list[dict] = []
        # What VTube Studio has right now, for the page's pickers (refresh_lists)
        self.lists: dict[str, Any] = {"model": "", "hotkeys": [], "expressions": [], "items": [], "at": 0}
        self._last_run: dict[str, float] = {}     # rule id -> time.monotonic() it last ran (cooldowns)
        self._running_rules: set[asyncio.Task] = set()
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._red: set[tuple[str, str]] = set()
        self._red_at = 0.0
        self.last_fired: list[dict] = []         # newest first, for the page ("what happened")

    # ------------------------------------------------------------------ settings

    def _s(self) -> dict:
        return dict(self.config.get("vtubestudio") or {})

    def _max_running(self) -> int:
        try:
            return max(1, min(20, int(self._s().get("max_running") or MAX_RUNNING_DEFAULT)))
        except (TypeError, ValueError):
            return MAX_RUNNING_DEFAULT

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Open the database, load the rules, start the VTube Studio link and listen to chat + alerts."""
        s = self._s()
        self.enabled = bool(s.get("enabled"))
        self.store = Store(self.ctx.db)
        await self.store.setup()
        self.rules = await self.store.rules()
        try:
            port = int(s.get("port") or 8001)
        except (TypeError, ValueError):
            port = 8001
        self.client = VTSClient(str(s.get("host") or "127.0.0.1"), port,
                                load_token=lambda: self.store.get("token"),
                                save_token=lambda t: self.store.put("token", t),
                                on_connected=self._after_connect, on_event=self._on_vts_event)
        self.actions = Actions(self.client)
        self.actions.home = await self.store.home()
        bus = getattr(self.ctx, "bus", None)
        if bus is not None:
            bus.on_chat(self._on_chat)          # the bus has no "off": handlers check _running
            bus.on_alert(self._on_alert)
        self._running = True
        self._task = asyncio.create_task(self.client.run(), name="vtubestudio-link")
        log.info("VTube Studio plugin started (%d rules, VTube Studio at %s)", len(self.rules), self.client.url)

    async def stop(self) -> None:
        self._running = False
        if self.actions is not None:
            self.actions.stop()
        for t in list(self._running_rules):
            t.cancel()
        if self.client is not None:
            self.client.stop()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            except Exception:
                log.exception("VTube Studio link stopped with an error")
            self._task = None

    async def execute(self, req: ExecuteRequest) -> dict:
        """This plugin has no command group: its !commands are its own rules (rules.py), read from
        chat in _on_chat, so Core never sends it a command."""
        return {"success": False, "error": "VTube Studio commands are set up as rules on its page"}

    async def health(self) -> bool:
        return bool(self.client and self.client.connected)

    def status(self) -> dict:
        """Extra fields on Stream Core's Status page."""
        if self.client is None:
            return {}
        snap = self.client.snapshot()
        out = {"detail": snap["detail"]}
        if snap["state"] in ("no_vts", "denied"):
            out["error"] = snap["detail"]
        return out

    # ------------------------------------------------------------------ VTube Studio lists

    async def _after_connect(self) -> None:
        """Right after signing in: read the hotkeys / expressions / items for the page, and ask VTS
        to tell us when another model is loaded (its hotkeys differ)."""
        try:
            await self.client.request("EventSubscriptionRequest", {"eventName": "ModelLoadedEvent", "subscribe": True})
        except VTSError as exc:
            log.info("VTube Studio: no model-change events (%s); the page's Refresh still works", exc)
        await self.refresh_lists(items=True)

    async def _on_vts_event(self, name: str, data: dict) -> None:
        if name == "ModelLoadedEvent":
            await self.refresh_lists(items=False)

    async def refresh_lists(self, items: bool = False) -> dict:
        """Hotkeys and expressions of the loaded model, and (``items``) the item files in VTS's Items
        folder. Kept in ``self.lists`` for the page's pickers. Items are only read when asked: VTS
        reads its whole Items folder for that and may stutter for a moment."""
        if self.client is None or not self.client.connected:
            return self.lists
        if time.monotonic() - float(self.lists.get("_mono") or 0) < LIST_REFRESH_MIN_SEC and not items:
            return self.lists
        try:
            hk = await self.client.request("HotkeysInCurrentModelRequest")
            ex = await self.client.request("ExpressionStateRequest", {"details": False})
            self.lists["model"] = str(hk.get("modelName") or "") if hk.get("modelLoaded") else ""
            self.lists["hotkeys"] = [
                {"id": str(h.get("hotkeyID") or ""), "name": str(h.get("name") or ""), "type": str(h.get("type") or "")}
                for h in hk.get("availableHotkeys") or [] if isinstance(h, dict) and h.get("hotkeyID")]
            self.lists["expressions"] = [
                {"file": str(e.get("file") or ""), "name": str(e.get("name") or ""), "active": bool(e.get("active"))}
                for e in ex.get("expressions") or [] if isinstance(e, dict) and e.get("file")]
            if items:
                it = await self.client.request("ItemListRequest", {
                    "includeAvailableSpots": False, "includeItemInstancesInScene": False,
                    "includeAvailableItemFiles": True})
                self.lists["items"] = [
                    {"file": str(i.get("fileName") or ""), "type": str(i.get("type") or "")}
                    for i in it.get("availableItemFiles") or [] if isinstance(i, dict) and i.get("fileName")]
            self.lists["at"] = time.time()
            self.lists["_mono"] = time.monotonic()
        except VTSError as exc:
            log.info("VTube Studio: lists not read: %s", exc)
        return self.lists

    async def remember_home(self) -> dict:
        """The "Remember where the model is" button: the "home" move goes back here."""
        pos = await self.actions.model_position()
        self.actions.home = pos
        await self.store.put("home", json.dumps(pos))
        return pos

    # ------------------------------------------------------------------ rules (page)

    def rule(self, rule_id: str) -> Optional[dict]:
        return next((r for r in self.rules if r["id"] == rule_id), None)

    async def save_rule(self, raw: dict) -> dict:
        """Add or change a rule from the page (rules.py clean_rule decides what may be kept)."""
        rid = str(raw.get("id") or "")
        rule = clean_rule(raw, rid if self.rule(rid) else "")
        await self.store.save_rule(rule)
        self.rules = await self.store.rules()
        return rule

    async def delete_rule(self, rule_id: str) -> bool:
        ok = await self.store.delete_rule(rule_id)
        self.rules = await self.store.rules()
        return ok

    async def reorder(self, ids: list[str]) -> None:
        await self.store.reorder([i for i in ids if self.rule(i)])
        self.rules = await self.store.rules()

    # ------------------------------------------------------------------ hidden chatters

    async def _refresh_red_flags(self) -> None:
        """Re-read Core's red-flag list every RED_FLAG_REFRESH_SEC (nobody is hidden while red flags are off)."""
        if time.monotonic() - self._red_at < RED_FLAG_REFRESH_SEC:
            return
        self._red_at = time.monotonic()
        red: set[tuple[str, str]] = set()
        store = getattr(self.ctx, "store", None)
        if (self.config.get("red_flags") or {}).get("enabled", True) and store is not None \
                and hasattr(store, "list_red_flagged_sync"):
            try:
                rows = await asyncio.to_thread(store.list_red_flagged_sync)
            except Exception:
                log.exception("VTube Studio: red-flag list not read")
                rows = []
            for r in rows:
                plat = str(r.get("platform") or "")
                if r.get("platform_user_id"):
                    red.add((plat, str(r["platform_user_id"])))
                for n in (r.get("username"), r.get("display_name")):
                    if n:
                        red.add((plat, str(n).lower()))
        self._red = red

    def is_hidden(self, platform: str, user_id: str, username: str, display_name: str = "") -> bool:
        """On the picture hide list (``avatars.hide``) or red-flagged: sets nothing off."""
        plat = str(platform or "").lower()
        names = {str(n or "").lower().lstrip("@") for n in (username, display_name) if n}
        for p, n in parse_hide((self.config.get("avatars") or {}).get("hide") or []):
            if (not p or p == plat) and n in names:
                return True
        if user_id and (plat, str(user_id)) in self._red:
            return True
        return any((plat, n) in self._red for n in names)

    # ------------------------------------------------------------------ chat + alerts

    async def _on_chat(self, event) -> None:
        """Every chat line (Core's event bus): !commands and chat words that match a rule."""
        if not self._running or not self.rules or getattr(event, "from_core", False):
            return
        matched = rules_for_chat(self.rules, event)
        if not matched:
            return
        u = event.user
        plat = getattr(event.platform, "value", str(event.platform))
        await self._refresh_red_flags()
        if self.is_hidden(plat, str(u.id or ""), u.username, u.display_name):
            return
        if not (self.client and self.client.connected):
            return                      # nothing to move: don't take points for it
        who = u.display_name or u.username
        for rule in matched:
            if self._resting(rule):
                continue
            cost = int(rule["when"].get("cost") or 0)
            if cost > 0:
                paid, answer = await self._charge(event, cost, rule["name"])
                if not paid:
                    await self._say(plat, f"@{who} {answer}")
                    continue          # a refused try doesn't start the rest time
            self._last_run[rule["id"]] = time.monotonic()
            self.fire(rule, who=who, platform=plat)

    async def _on_alert(self, payload: dict) -> None:
        """Every stream alert (follows, subs, raids, Super Chats, Kicks ...; the Alerts page's test
        buttons too, so rules can be tried without a real follow)."""
        if not self._running or not self.rules:
            return
        matched = rules_for_alert(self.rules, payload)
        if not matched:
            return
        plat = str(payload.get("platform") or "").lower()
        await self._refresh_red_flags()
        if not payload.get("is_test") and self.is_hidden(plat, "", str(payload.get("username") or ""),
                                                          str(payload.get("display_name") or "")):
            return
        if not (self.client and self.client.connected):
            return
        who = str(payload.get("display_name") or payload.get("username") or "")
        for rule in matched:
            if not self._resting(rule):
                self._last_run[rule["id"]] = time.monotonic()
                self.fire(rule, who=who, platform=plat)

    def _resting(self, rule: dict) -> bool:
        """True while the rule rests after its last run (``cooldown_sec``, for the whole chat).
        Callers set ``_last_run`` when they actually start it."""
        cd = int(rule.get("cooldown_sec") or 0)
        return bool(cd) and time.monotonic() - self._last_run.get(rule["id"], -1e9) < cd

    async def _charge(self, event, cost: int, why: str) -> tuple[bool, str]:
        """Take ``cost`` Stream Core points from the chatter. (paid, answer when not paid)."""
        store = getattr(self.ctx, "store", None)
        if store is None:
            return False, "points aren't available right now"
        u = event.user
        plat = getattr(event.platform, "value", str(event.platform))
        uid = await store.get_or_create_user(plat, u.id, u.username, u.display_name)
        paid, balance = await store.spend_points(uid, cost, 1, f"{why} (VTube Studio)", "vtubestudio")
        if not paid:
            return False, f"that costs {cost} points, you have {balance}"
        return True, ""

    async def _say(self, platform: str, text: str) -> None:
        try:
            plat = Platform(str(platform).lower())
        except ValueError:
            return
        if self.ctx is not None:
            await self.ctx.reply(plat, text)

    # ------------------------------------------------------------------ running a rule

    def fire(self, rule: dict, who: str = "", platform: str = "", from_button: bool = False) -> bool:
        """Start the rule's steps in the background. False when too many rules are running already
        (``max_running``): it is dropped with a note in the Live page's Stream events, never queued
        for later (a model reacting a minute late looks broken)."""
        self._running_rules = {t for t in self._running_rules if not t.done()}
        if len(self._running_rules) >= self._max_running():
            if self.ctx is not None:
                self.ctx.activity(f"too busy, skipped \"{rule['name']}\"", "game")
            return False
        task = asyncio.create_task(self._run_rule(rule, who, platform, from_button), name=f"vtubestudio-{rule['id']}")
        self._running_rules.add(task)
        return True

    async def _run_rule(self, rule: dict, who: str, platform: str, from_button: bool) -> list[str]:
        problems = await self.actions.run(rule["steps"])
        by = "Live button" if from_button else (who or "someone")
        line = f"{rule['name']} ({by})" + (f": {'; '.join(problems)}" if problems else "")
        if self.ctx is not None:
            self.ctx.activity(line, "error" if problems else "game")
        self.last_fired.insert(0, {"rule": rule["id"], "name": rule["name"], "by": by, "at": time.time(),
                                   "problems": problems})
        del self.last_fired[20:]
        if rule.get("reply") and platform and not from_button and self._s().get("announce", True):
            await self._say(platform, fill_reply(rule["reply"], who))
        return problems

    async def try_rule(self, rule: dict) -> list[str]:
        """The page's Try button and the Live card: run now, no cooldown, no points, no chat line."""
        if not (self.client and self.client.connected):
            raise VTSError("not connected to VTube Studio")
        self._last_run[rule["id"]] = time.monotonic()
        return await self._run_rule(rule, "", "", True)

    # ------------------------------------------------------------------ routes

    @classmethod
    def routes(cls, router, get_running):
        add_routes(router, get_running)
