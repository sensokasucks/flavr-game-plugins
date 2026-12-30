"""
Live things that run all stream long, beside the rules: stream numbers fed into VTube Studio as custom
parameters, hair blowing harder as chat gets busy, and Stream Rooms' curtain closing while the
streamer's face is lost.

  Live numbers (setting ``live_numbers``, off by default): VTS lets a plugin make its own tracking
  parameters, which the streamer (or whoever rigs the model) can then pick as inputs in VTS's model
  settings, e.g. a blush that grows with the hype. Made once per connection (ParameterCreationRequest;
  making one again is fine) and sent twice a second (VTS drops a parameter not sent for 1 s):
      StreamCoreViewers    viewers on every platform together (0..1000 as the suggested range)
      StreamCoreChatSpeed  chat lines per minute (0..300)
      StreamCoreHype       Stream Core's power level, 0..15 (the Chat Dynamo scale)
      StreamCoreHit        1 the moment something hits the model, fading to 0 in HIT_FADE_SEC
      StreamCoreAlert      1 when an alert comes in (follow, sub, raid ...), fading to 0 in ALERT_FADE_SEC
  PARAMS lists them; keep the README's table in step.

  Hype wind (setting ``hype_wind``, off by default): with the power level above 0, the model's wind goes
  up to WIND_MAX (power 15) and is sent again every WIND_EVERY_SEC. A model without physics answers
  "no physics setup": then it rests until another model is loaded (Sen's Dwarf model, 2026-12-30).

  Face lost (setting ``brb_after_sec``, 0 = off): VTS's TrackingStatusChangedEvent says the face is
  gone; after that many seconds Stream Rooms' curtain closes (ctx.stage, when Stream Rooms is connected)
  and ``brb_line`` goes to the chats that spoke in the last half hour; the face coming back
  opens the curtain again (only if this closed it).

Who calls this: plugin.py VTubeStudio owns one Live (start / stop, connected / model_changed after
VTS events, metrics from on_metrics, hit from actions.py, alert from _on_alert, face from the event,
seen_platform from chat).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from core.models import Platform

from .vts import VTSError

log = logging.getLogger("plugins.vtubestudio.live")

TICK_SEC = 0.5               # numbers are sent this often (VTS forgets a parameter after 1 s)
HIT_FADE_SEC = 1.5
ALERT_FADE_SEC = 3.0
WIND_EVERY_SEC = 4.0         # VTS keeps a physics override at most 5 s
WIND_MAX = 90                # wind at power level 15 (VTS's slider is 0..100)
CHAT_PLATFORMS_FOR_SEC = 1800   # brb_line goes to platforms that had chat in the last 30 minutes

# (name, explanation shown in VTS, suggested min, max, default)
PARAMS = (
    ("StreamCoreViewers", "Stream Core: viewers on all platforms together", 0, 1000, 0),
    ("StreamCoreChatSpeed", "Stream Core: chat lines per minute", 0, 300, 0),
    ("StreamCoreHype", "Stream Core: hype / power level, 0 to 15", 0, 15, 0),
    ("StreamCoreHit", "Stream Core: 1 when something hits the model, fading to 0", 0, 1, 0),
    ("StreamCoreAlert", "Stream Core: 1 when an alert comes in, fading to 0", 0, 1, 0),
)


class Live:
    def __init__(self, plugin):
        self.p = plugin
        self.viewers = 0
        self.cpm = 0.0
        self.power = 0
        self._hit_at = 0.0
        self._alert_at = 0.0
        self._made_for = -1                 # connection_number the parameters were made for
        self._wind_at = 0.0
        self._wind_off = False              # the model has no physics: rest until another model
        self._task: Optional[asyncio.Task] = None
        self._face_task: Optional[asyncio.Task] = None
        self.face_found = True
        self.curtain_closed_by_us = False
        self._platforms: dict[str, float] = {}

    # ------------------------------------------------------------------ plugin.py hooks

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="vtubestudio-live")

    def stop(self) -> None:
        for t in (self._task, self._face_task):
            if t is not None:
                t.cancel()
        self._task = self._face_task = None

    def connected(self) -> None:
        self._wind_off = False

    def model_changed(self) -> None:
        self._wind_off = False

    def metrics(self, snap: Any) -> None:
        self.viewers = int(getattr(snap, "viewers", 0) or 0)
        self.cpm = float(getattr(snap, "cpm", 0) or 0)
        self.power = int(getattr(snap, "power_level", 0) or 0)

    def hit(self) -> None:
        self._hit_at = time.monotonic()

    def alert(self) -> None:
        self._alert_at = time.monotonic()

    def seen_platform(self, platform: str) -> None:
        self._platforms[str(platform).lower()] = time.monotonic()

    # ------------------------------------------------------------------ numbers + wind

    def values(self) -> dict[str, float]:
        """The parameter values right now (also shown on the page)."""
        now = time.monotonic()
        return {
            "StreamCoreViewers": float(self.viewers),
            "StreamCoreChatSpeed": round(self.cpm, 1),
            "StreamCoreHype": float(self.power),
            "StreamCoreHit": round(max(0.0, 1 - (now - self._hit_at) / HIT_FADE_SEC), 3),
            "StreamCoreAlert": round(max(0.0, 1 - (now - self._alert_at) / ALERT_FADE_SEC), 3),
        }

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_SEC)
            client = self.p.client
            if not (self.p._running and client is not None and client.connected):
                continue
            s = self.p._s()
            try:
                if s.get("live_numbers"):
                    await self._send_numbers(client)
                if s.get("hype_wind") and not self._wind_off and self.power > 0 \
                        and time.monotonic() - self._wind_at >= WIND_EVERY_SEC:
                    self._wind_at = time.monotonic()
                    await self._send_wind(client)
            except VTSError as exc:
                log.info("VTube Studio live numbers: %s", exc)
            except Exception:
                log.exception("VTube Studio live loop error")

    async def _send_numbers(self, client) -> None:
        if self._made_for != client.connection_number:
            for name, explanation, lo, hi, default in PARAMS:
                await client.request("ParameterCreationRequest", {"parameterName": name, "explanation": explanation,
                                                                  "min": lo, "max": hi, "defaultValue": default})
            self._made_for = client.connection_number
        await client.request("InjectParameterDataRequest", {
            "mode": "set", "parameterValues": [{"id": k, "value": v} for k, v in self.values().items()]})

    async def _send_wind(self, client) -> None:
        strength = round(WIND_MAX * min(15, self.power) / 15)
        try:
            await client.request("SetCurrentModelPhysicsRequest", {"strengthOverrides": [], "windOverrides": [
                {"id": "", "value": strength, "setBaseValue": True, "overrideSeconds": WIND_EVERY_SEC + 1}]})
        except VTSError as exc:
            # no physics in this model, or another plugin holds the physics: rest until a model change
            self._wind_off = True
            if self.p.ctx is not None:
                self.p.ctx.activity(f"hype wind is resting: {exc}", "game")

    # ------------------------------------------------------------------ face lost -> curtain

    def face(self, found: bool) -> None:
        """VTS says the face was found / lost (TrackingStatusChangedEvent)."""
        if found == self.face_found:
            return
        self.face_found = found
        if self._face_task is not None:
            self._face_task.cancel()
            self._face_task = None
        try:
            after = float(self.p._s().get("brb_after_sec") or 0)
        except (TypeError, ValueError):
            after = 0.0
        if found:
            if self.curtain_closed_by_us:
                self._face_task = asyncio.create_task(self._back())
        elif after > 0:
            self._face_task = asyncio.create_task(self._away(after))

    async def _away(self, after: float) -> None:
        await asyncio.sleep(after)
        ctx = self.p.ctx
        if ctx is None or self.face_found:
            return
        closed = await ctx.stage("curtain", "close") if hasattr(ctx, "stage") else False
        self.curtain_closed_by_us = bool(closed)
        ctx.activity("face lost in VTube Studio" + (": curtain closed" if closed else ""), "game")
        line = str(self.p._s().get("brb_line") or "").strip()[:200]
        if line:
            now = time.monotonic()
            for plat, at in list(self._platforms.items()):
                if now - at <= CHAT_PLATFORMS_FOR_SEC:
                    try:
                        await ctx.reply(Platform(plat), line)
                    except ValueError:
                        continue

    async def _back(self) -> None:
        ctx = self.p.ctx
        self.curtain_closed_by_us = False
        if ctx is None:
            return
        opened = await ctx.stage("curtain", "open") if hasattr(ctx, "stage") else False
        ctx.activity("face back in VTube Studio" + (": curtain open" if opened else ""), "game")
