"""
VTube Studio plugin web addresses, used by its dashboard page (pages/index.html + vts.js) and its
Live controls card (pages/card.html + card.js). All need Stream Core's admin token (the dashboard
sends X-Admin-Token: ctx.require_admin); while the plugin is off they answer 503.

  GET  /api/vtubestudio/status          link state + rules + what VTS has (hotkeys, expressions, items)
  POST /api/vtubestudio/refresh         read the lists from VTS again {"items": true} also re-reads the Items folder
  POST /api/vtubestudio/ask             "Ask VTube Studio again" after Deny (vts.py ask_again)
  POST /api/vtubestudio/home            remember where the model is now (the "home" move)
  POST /api/vtubestudio/rules           add / change one rule (rules.py clean_rule)
  POST /api/vtubestudio/rules/delete    {"id"}
  POST /api/vtubestudio/rules/order     {"ids": [...]}
  POST /api/vtubestudio/fire            {"id"} run a saved rule now (Try / Live button)
  POST /api/vtubestudio/try-step        {"step": {...}} run one unsaved step (the editor's ▶ button)
  POST /api/vtubestudio/allow-pictures  show VTS's "load custom images" Allow window (plugin.py check_pictures)
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import Body, Header, HTTPException

from .actions import RunContext
from .pictures import emoji_list
from .rules import (ALERT_KINDS, CLICK_BUTTONS, EFFECTS, FACES, ITEM_PLACES, MOVES, PICTURE_PLACES, PICTURE_SOURCES,
                    clean_step)
from .vts import VTSError

OFF = "VTube Studio is off (Settings → Plugins)"
TRY_WAIT_SEC = 12     # Try waits this long for the steps to finish before answering "still running"


def add_routes(router, get_running) -> None:
    """Register the routes on Core's router; get_running() is the live VTubeStudio plugin or None."""

    def admin(token: Optional[str]):
        inst = get_running()
        if inst is None or inst.client is None:
            raise HTTPException(503, OFF)
        inst.ctx.require_admin(token)
        return inst

    def connected(inst):
        if not inst.client.connected:
            raise HTTPException(409, inst.client.detail or "Not connected to VTube Studio")

    @router.get("/api/vtubestudio/status")
    async def vts_status(x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        lists = {k: v for k, v in inst.lists.items() if not k.startswith("_")}
        return {
            **inst.client.snapshot(),
            "rules": inst.rules,
            "lists": lists,
            "home": inst.actions.home,
            "last_fired": inst.last_fired,
            # the page's pickers: the same lists rules.py checks against
            "choices": {"alert_kinds": list(ALERT_KINDS), "moves": list(MOVES), "places": list(ITEM_PLACES),
                        "picture_places": list(PICTURE_PLACES), "picture_sources": list(PICTURE_SOURCES),
                        "faces": list(FACES), "effects": list(EFFECTS), "click_buttons": list(CLICK_BUTTONS),
                        "emoji": emoji_list()},
            "settings": inst.page_settings(),
            "pictures_ok": inst.pictures_ok,
            "live": {"values": inst.live.values() if inst.live else {}, "face_found": inst.live.face_found if inst.live else True},
        }

    @router.post("/api/vtubestudio/refresh")
    async def vts_refresh(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        connected(inst)
        inst.lists["_mono"] = 0
        lists = await inst.refresh_lists(items=bool(payload.get("items")))
        return {k: v for k, v in lists.items() if not k.startswith("_")}

    @router.post("/api/vtubestudio/ask")
    async def vts_ask(x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        inst.client.ask_again()
        return {"ok": True}

    @router.post("/api/vtubestudio/home")
    async def vts_home(x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        connected(inst)
        try:
            return {"ok": True, "home": await inst.remember_home()}
        except VTSError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/vtubestudio/rules")
    async def vts_rule_save(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        try:
            rule = await inst.save_rule(payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "rule": rule}

    @router.post("/api/vtubestudio/rules/delete")
    async def vts_rule_delete(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        return {"ok": await inst.delete_rule(str(payload.get("id") or ""))}

    @router.post("/api/vtubestudio/rules/order")
    async def vts_rule_order(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        ids = payload.get("ids") if isinstance(payload.get("ids"), list) else []
        await inst.reorder([str(i) for i in ids[:200]])
        return {"ok": True}

    async def _wait(coro) -> dict:
        """Run the steps; answer when done, or after TRY_WAIT_SEC with "still running" (they go on)."""
        task = asyncio.ensure_future(coro)
        try:
            problems = await asyncio.wait_for(asyncio.shield(task), timeout=TRY_WAIT_SEC)
        except asyncio.TimeoutError:
            return {"ok": True, "problems": [], "still_running": True}
        except VTSError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": not problems, "problems": problems}

    @router.post("/api/vtubestudio/fire")
    async def vts_fire(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        connected(inst)
        rule = inst.rule(str(payload.get("id") or ""))
        if rule is None:
            raise HTTPException(404, "No such rule (deleted?)")
        return await _wait(inst.try_rule(rule))

    @router.post("/api/vtubestudio/try-step")
    async def vts_try_step(payload: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        connected(inst)
        step = clean_step(payload.get("step"))
        if step is None:
            raise HTTPException(400, "Pick what this step should do first")
        return await _wait(inst.actions.run([step], _try_context()))

    @router.post("/api/vtubestudio/allow-pictures")
    async def vts_allow_pictures(x_admin_token: Optional[str] = Header(default=None)):
        inst = admin(x_admin_token)
        connected(inst)
        try:
            ok = await inst.check_pictures(ask=True)
        except VTSError as exc:
            raise HTTPException(409, f"{exc}. Close VTube Studio's settings windows and try again.") from exc
        return {"ok": bool(ok), "pictures_ok": ok}


def _try_context() -> RunContext:
    """What a Try from the page pretends set the step off: a tomato stands in for the chat line's emotes,
    the chatter's picture or a reaction's picture, and a tint "from chat" gets "pink"."""
    return RunContext(who="Try", words="pink", sample_emoji="🍅")
