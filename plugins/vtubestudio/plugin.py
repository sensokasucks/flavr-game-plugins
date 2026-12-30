"""
VTube Studio for Stream Core: chat commands, chat words, emotes in chat, stream alerts and Stream Core's
chat reactions from every platform Core listens to (Twitch, YouTube, Kick) set off hotkeys,
expressions, model moves, face reactions, colour tints, thrown / stuck / raining items and pictures
(emotes, profile pictures), wind and screen effects in VTube Studio. VTube Studio's own built-in link
only knows Twitch; this goes through Core, so a YouTube Super Chat or a Kick follow can move the model too.

Round 2 (Sen 2026-12-30) also: Stream Core's reactions (🍅, !tomato, roses, FLASHBANG ...) play on the
model (``reactions`` setting: always / only when nothing else shows them / off), a click on the model
and the face being lost come back from VTS (click rules; ``brb_after_sec`` closes Stream Rooms' curtain
while the face is gone), and live numbers (viewers, chat speed, hype, hits) go into VTS as custom
parameters the streamer can wire their model to (``live_numbers``; ``hype_wind`` blows the hair harder
as chat gets busy).

How it fits together:
  vts.py      the WebSocket link to VTube Studio's plugin API (127.0.0.1:8001), approval token
  rules.py    what a rule is ("when !boop, do hotkey Wave + shake"), matching chat lines / alerts
  actions.py  what each step sends to VTube Studio (moves, tints, items, faces, effects, reactions)
  pictures.py emotes / profile pictures / reaction pictures / emoji made ready for VTS
  live.py     live numbers -> custom parameters, hype wind, the face-lost curtain
  store.py    rules + token in the plugin's own database
  routes.py   /api/vtubestudio/* for the dashboard page and the Live card
  pages/      index.html (Setup › Stream look › VTube Studio: rules + connection),
              card.html (Live controls card: a button per rule ticked "Live button", only while connected)

Who calls this: Stream Core's plugin loader (core/plugins.py) creates ``VTubeStudio`` when
``vtubestudio.enabled`` is true and calls start() / stop(). Chat lines and alerts arrive from Core's
event bus (``bus.on_chat`` / ``bus.on_alert``, after Core's own handling); reactions from
``bus.on_reaction`` (core/reactions.py). Settings: ``vtubestudio.host`` / ``port`` (Settings → Plugins
card; a change needs a Core restart), and on the plugin's page ``announce`` (say rule replies in chat),
``max_running``, ``reactions``, ``reaction_size``, ``brb_after_sec``, ``brb_line``, ``live_numbers``,
``hype_wind`` (plugin.json "settings"; saved through Core, read live with ``_s()``).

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

from .actions import Actions, RunContext
from .live import Live
from .pictures import Pictures
from .routes import add_routes
from .rules import (clean_rule, fill_reply, line_emotes, rules_for_alert, rules_for_chat, rules_for_click,
                    rules_for_reaction)
from .store import Store
from .vts import VTSClient, VTSError

log = logging.getLogger("plugins.vtubestudio")

RED_FLAG_REFRESH_SEC = 60     # how often Core's red-flag list is read again
MAX_RUNNING_DEFAULT = 4       # rules running at once; more are dropped with a Stream events note
LIST_REFRESH_MIN_SEC = 2      # the page's Refresh can't hammer VTS (its item list scan can lag VTS)
REACTION_MODES = ("always", "fallback", "off")   # the "reactions" setting (plugin.json)
PICTURES_PERMISSION = "LoadCustomImagesAsItems"


class VTubeStudio(BasePlugin):
    name = "vtubestudio"

    def __init__(self, config: dict, ctx=None):
        super().__init__(config, ctx)
        self.store: Optional[Store] = None
        self.client: Optional[VTSClient] = None
        self.actions: Optional[Actions] = None
        self.rules: list[dict] = []
        # What VTube Studio has right now, for the page's pickers (refresh_lists)
        self.lists: dict[str, Any] = {"model": "", "hotkeys": [], "expressions": [], "items": [], "models": [],
                                      "presets": [], "effects_ok": False, "at": 0}
        # VTS's "load custom images" permission: None = not known yet, True / False = what VTS said.
        # Only the page's "Allow pictures" button asks (VTS's popup blocks every item load while open).
        self.pictures_ok: Optional[bool] = None
        self.pictures: Optional[Pictures] = None
        self.live: Optional[Live] = None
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
        self.pictures = Pictures(self.ctx.core_url if self.ctx is not None else (lambda: "http://127.0.0.1:3850"))
        self.live = Live(self)
        self.actions = Actions(self.client, self.pictures, pictures_allowed=lambda: self.pictures_ok is True,
                               on_hit=self.live.hit)
        self.actions.home = await self.store.home()
        bus = getattr(self.ctx, "bus", None)
        if bus is not None:
            bus.on_chat(self._on_chat)          # the bus has no "off": handlers check _running
            bus.on_alert(self._on_alert)
            if hasattr(bus, "on_reaction"):      # Stream Core with plugin reactions (FL round 2)
                bus.on_reaction(self._on_reaction, ready=self._can_play_reactions)
        self._running = True
        self._task = asyncio.create_task(self.client.run(), name="vtubestudio-link")
        self.live.start()
        log.info("VTube Studio plugin started (%d rules, VTube Studio at %s)", len(self.rules), self.client.url)

    async def stop(self) -> None:
        self._running = False
        if self.live is not None:
            self.live.stop()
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
        """Right after signing in: read the hotkeys / expressions / items for the page, ask VTS to
        tell us when another model is loaded (its hotkeys differ), when the model is clicked and when
        the face is lost / found, and read (never ask: see pictures_ok) the pictures permission."""
        for name, config in (("ModelLoadedEvent", {}), ("ModelClickedEvent", {"onlyClicksOnModel": True}),
                             ("TrackingStatusChangedEvent", {})):
            try:
                await self.client.request("EventSubscriptionRequest", {"eventName": name, "subscribe": True,
                                                                       "config": config})
            except VTSError as exc:
                log.info("VTube Studio: no %s (%s)", name, exc)
        await self.check_pictures(ask=False)
        await self.refresh_lists(items=True)
        if self.live is not None:
            self.live.connected()

    async def _on_vts_event(self, name: str, data: dict) -> None:
        """Events VTS sends (subscribed in _after_connect)."""
        if name == "ModelLoadedEvent":
            await self.refresh_lists(items=False)
            if self.live is not None:
                self.live.model_changed()
        elif name == "ModelClickedEvent":
            if data.get("modelWasClicked", True):
                self._on_click(int(data.get("mouseButtonID") or 0))
        elif name == "TrackingStatusChangedEvent":
            if self.live is not None and "faceFound" in data:
                self.live.face(bool(data.get("faceFound")))

    async def check_pictures(self, ask: bool) -> Optional[bool]:
        """Read whether VTS lets us load pictures as items; ``ask`` = show VTS's Allow window (only from
        the page's "Allow pictures" button: while that window is open VTS refuses every item load)."""
        if not (self.client and self.client.connected):
            return self.pictures_ok
        try:
            got = await self.client.request("PermissionRequest",
                                            {"requestedPermission": PICTURES_PERMISSION if ask else ""},
                                            timeout=120 if ask else 6)
        except VTSError as exc:
            log.info("VTube Studio: pictures permission not read: %s", exc)
            if ask:
                raise
            return self.pictures_ok
        perms = {str(p.get("name")): bool(p.get("granted")) for p in got.get("permissions") or [] if isinstance(p, dict)}
        self.pictures_ok = bool(got.get("grantSuccess")) if ask else perms.get(PICTURES_PERMISSION, False)
        if ask and not self.pictures_ok:
            self.pictures_ok = perms.get(PICTURES_PERMISSION, False)
        return self.pictures_ok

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
            try:
                mo = await self.client.request("AvailableModelsRequest")
                self.lists["models"] = [{"id": str(m.get("modelID") or ""), "name": str(m.get("modelName") or "")}
                                        for m in mo.get("availableModels") or [] if isinstance(m, dict) and m.get("modelID")]
                pp = await self.client.request("PostProcessingListRequest", {
                    "fillPostProcessingPresetsArray": True, "fillPostProcessingEffectsArray": False, "effectIDFilter": []})
                self.lists["presets"] = [str(p) for p in pp.get("postProcessingPresets") or [] if isinstance(p, str)][:100]
                self.lists["effects_ok"] = bool(pp.get("postProcessingSupported"))
            except VTSError as exc:          # older VTS without these requests: the pickers stay empty
                log.info("VTube Studio: models / effect presets not read: %s", exc)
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
        if not self._running or getattr(event, "from_core", False):
            return
        if self.live is not None:       # where the face-lost chat line goes (live.py)
            self.live.seen_platform(getattr(event.platform, "value", str(event.platform)))
        if not self.rules:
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
        ctx = RunContext(who=who, words=" ".join(getattr(event, "args", None) or []) or _after_command(event.message),
                         emotes=line_emotes(event), avatar=str(u.profile_image_url or ""))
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
            self.fire(rule, who=who, platform=plat, ctx=ctx)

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
        avatar = str(payload.get("avatar") or payload.get("profile_image_url") or "")
        if self.live is not None:
            self.live.alert()
        for rule in matched:
            if not self._resting(rule):
                self._last_run[rule["id"]] = time.monotonic()
                self.fire(rule, who=who, platform=plat, ctx=RunContext(who=who, avatar=avatar))

    # ------------------------------------------------------------------ Stream Core reactions

    def _reaction_mode(self) -> str:
        mode = str(self._s().get("reactions") or "always").lower()
        return mode if mode in REACTION_MODES else "always"

    def _can_play_reactions(self) -> bool:
        """Core asks this (bus.on_reaction ``ready``) before sending a reaction nothing else can show."""
        return bool(self._running and self.client and self.client.connected and self._reaction_mode() != "off")

    async def _on_reaction(self, data: dict) -> bool:
        """One of Stream Core's chat reactions was sent (core/reactions.py). A reaction rule for it runs
        instead of the automatic look; else ``reactions`` decides: always play it on the model too,
        only when nothing else shows it (route "plugin"), or never. Never waits for the model: Core's
        chat handling awaits this. True = it plays here."""
        if not (self._running and self.client and self.client.connected):
            return False
        frm = data.get("from") if isinstance(data.get("from"), dict) else {}
        await self._refresh_red_flags()
        if not data.get("system") and self.is_hidden(str(frm.get("platform") or ""), str(frm.get("id") or ""),
                                                      str(frm.get("username") or ""), str(frm.get("display_name") or "")):
            return False
        who = str(frm.get("display_name") or frm.get("username") or "")
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        img = params.get("object_image") if isinstance(params.get("object_image"), dict) else None
        picture = {"url": str(img["url"])} if img and img.get("url") else (
            {"emoji": str(params.get("object"))} if params.get("object") else None)
        matched = [r for r in rules_for_reaction(self.rules, str(data.get("reaction") or "")) if not self._resting(r)]
        if matched:
            for rule in matched:
                self._last_run[rule["id"]] = time.monotonic()
                self.fire(rule, who=who, platform="", ctx=RunContext(who=who, avatar=str(frm.get("profile_image_url") or ""),
                                                                     picture=picture))
            return True
        mode = self._reaction_mode()
        if mode == "off" or (mode == "fallback" and data.get("route") != "plugin"):
            return False
        if not self.actions.can_play_reaction(data):
            return False
        self._spawn(self._play_reaction(data, who))
        return True

    async def _play_reaction(self, data: dict, who: str) -> None:
        try:
            size = float(self._s().get("reaction_size") or 0.35)
        except (TypeError, ValueError):
            size = 0.35
        label = str(data.get("label") or data.get("reaction") or "reaction")
        try:
            await self.actions.play_reaction(data, size=max(0.05, min(1.0, size)))
            problem = ""
        except (VTSError, ValueError) as exc:
            problem = str(exc)
        self._log_fired(f"Reaction: {label}", who or "chat", [problem] if problem else [])

    def _spawn(self, coro) -> Optional[asyncio.Task]:
        """Run in the background, counted against ``max_running`` like rules (dropped when too busy)."""
        self._running_rules = {t for t in self._running_rules if not t.done()}
        if len(self._running_rules) >= self._max_running():
            coro.close()
            if self.ctx is not None:
                self.ctx.activity("too busy, skipped a reaction on the model", "game")
            return None
        task = asyncio.create_task(coro)
        self._running_rules.add(task)
        return task

    # ------------------------------------------------------------------ clicks on the model

    def _on_click(self, mouse_button: int) -> None:
        """The streamer (or whoever is at the PC) clicked the model in VTS: run the click rules."""
        for rule in rules_for_click(self.rules, mouse_button):
            if not self._resting(rule):
                self._last_run[rule["id"]] = time.monotonic()
                self.fire(rule, who="model click", platform="", from_button=True)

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

    def fire(self, rule: dict, who: str = "", platform: str = "", from_button: bool = False,
             ctx: Optional[RunContext] = None) -> bool:
        """Start the rule's steps in the background. False when too many rules are running already
        (``max_running``): it is dropped with a note in the Live page's Stream events, never queued
        for later (a model reacting a minute late looks broken)."""
        self._running_rules = {t for t in self._running_rules if not t.done()}
        if len(self._running_rules) >= self._max_running():
            if self.ctx is not None:
                self.ctx.activity(f"too busy, skipped \"{rule['name']}\"", "game")
            return False
        task = asyncio.create_task(self._run_rule(rule, who, platform, from_button, ctx), name=f"vtubestudio-{rule['id']}")
        self._running_rules.add(task)
        return True

    async def _run_rule(self, rule: dict, who: str, platform: str, from_button: bool,
                        ctx: Optional[RunContext] = None) -> list[str]:
        problems = await self.actions.run(rule["steps"], ctx or RunContext(who=who))
        by = (who if who == "model click" else "Live button") if from_button else (who or "someone")
        self._log_fired(rule["name"], by, problems, rule["id"])
        if rule.get("reply") and platform and not from_button and self._s().get("announce", True):
            await self._say(platform, fill_reply(rule["reply"], who))
        return problems

    def _log_fired(self, name: str, by: str, problems: list[str], rule_id: str = "") -> None:
        """A line in the Live page's Stream events and in the page's "What happened lately"."""
        line = f"{name} ({by})" + (f": {'; '.join(problems)}" if problems else "")
        if self.ctx is not None:
            self.ctx.activity(line, "error" if problems else "game")
        self.last_fired.insert(0, {"rule": rule_id, "name": name, "by": by, "at": time.time(), "problems": problems})
        del self.last_fired[20:]

    async def on_metrics(self, snap) -> None:
        """Core's live numbers about every 2 s (viewers, chat per minute, power level): live.py."""
        if self.live is not None:
            self.live.metrics(snap)

    async def try_rule(self, rule: dict) -> list[str]:
        """The page's Try button and the Live card: run now, no cooldown, no points, no chat line."""
        if not (self.client and self.client.connected):
            raise VTSError("not connected to VTube Studio")
        self._last_run[rule["id"]] = time.monotonic()
        return await self._run_rule(rule, "", "", True, RunContext(who="Try", words="pink", sample_emoji="🍅"))

    # ------------------------------------------------------------------ routes

    def page_settings(self) -> dict:
        """The page's own settings (plugin.json "settings" with page: true), as the page shows them."""
        s = self._s()

        def num(key, default, lo, hi):
            try:
                return max(lo, min(hi, float(s.get(key, default))))
            except (TypeError, ValueError):
                return default
        return {"announce": bool(s.get("announce", True)), "max_running": self._max_running(),
                "reactions": self._reaction_mode(), "reaction_size": num("reaction_size", 0.35, 0.05, 1),
                "brb_after_sec": int(num("brb_after_sec", 0, 0, 600)), "brb_line": str(s.get("brb_line") or "")[:200],
                "live_numbers": bool(s.get("live_numbers", False)), "hype_wind": bool(s.get("hype_wind", False))}

    @classmethod
    def routes(cls, router, get_running):
        add_routes(router, get_running)


def _after_command(message: str) -> str:
    """What follows "!word" in a chat line ("!hair pink please" -> "pink please"); "" otherwise."""
    parts = (message or "").strip().split(None, 1)
    return parts[1] if len(parts) == 2 and parts[0].startswith("!") else ""
