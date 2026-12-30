"""
What a rule's steps do to the model: each step becomes one or more VTube Studio API requests.

Who calls this: plugin.py ``VTubeStudio.fire`` runs a rule's steps in order with ``Actions.run``.
The step dicts come from rules.py ``clean_step`` (keep STEP_TYPES there, ``run_step`` here and
STEP_LABELS in pages/vts.js in step).

Coordinates are VTube Studio's (README "The VTS Coordinate System"): x and y run -1..1 across the
window (0, 0 = middle), rotation in degrees, model size -100..100, item size 0..1 (0.32 = VTS's own
default). Times are seconds.

Things that switch back by themselves (an expression for 10 s, a red tint for 5 s, an item that
stays 4 s) are timers, not waits, so the next step and the next rule never wait for them. A second
trigger of the same expression / tint restarts its timer instead of stacking.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Optional

from .vts import VTSClient, VTSError

log = logging.getLogger("plugins.vtubestudio.actions")

# Model moves: (x, y, rotation, size) offsets from where the model is when the move starts, and the
# time each part takes. The model always goes back to that start at the end, so moves never drift.
# Read by run_move; the names are rules.py MOVES (and the move picker in pages/vts.js).
MOVE_SCRIPTS: dict[str, list[tuple[float, float, float, float, float]]] = {
    #        dx     dy    drot  dsize  seconds
    "shake": [(0.04, 0, 0, 0, 0), (-0.04, 0, 0, 0, 0), (0.035, 0.01, 0, 0, 0), (-0.035, -0.01, 0, 0, 0),
              (0.03, 0, 0, 0, 0), (-0.03, 0, 0, 0, 0), (0.02, 0, 0, 0, 0), (-0.02, 0, 0, 0, 0)],
    "hop": [(0, 0.12, 0, 0, 0.15), (0, 0, 0, 0, 0.25), (0, 0.06, 0, 0, 0.12), (0, 0, 0, 0, 0.18)],
    "spin": [(0, 0, -360, 0, 1.0)],
    "zoom": [(0, 0, 0, 15, 0.3), (0, 0, 0, 15, 1.2), (0, 0, 0, 0, 0.3)],
    "wobble": [(0, 0, 8, 0, 0.12), (0, 0, -8, 0, 0.2), (0, 0, 6, 0, 0.18), (0, 0, -4, 0, 0.15), (0, 0, 0, 0, 0.12)],
}
SHAKE_GAP_SEC = 0.045       # between the instant jumps of a 0-second part (shake)
WHITE = {"colorR": 255, "colorG": 255, "colorB": 255, "colorA": 255}


class Actions:
    """Runs steps against one VTSClient. ``home`` is the model position the "home" move goes back to
    (plugin.py loads / saves it: Remember position on the page)."""

    def __init__(self, client: VTSClient):
        self.client = client
        self.home: Optional[dict] = None
        self._move_lock = asyncio.Lock()               # one model move at a time (they'd fight)
        self._expr_timers: dict[str, asyncio.Task] = {}
        self._tint_timer: Optional[asyncio.Task] = None
        self._tasks: set[asyncio.Task] = set()         # item timers and other background bits

    # ------------------------------------------------------------------ running

    async def run(self, steps: list[dict]) -> list[str]:
        """Do every step in order. Returns the problems (empty = all fine); one failed step doesn't
        stop the others (a missing hotkey shouldn't cancel the tint after it)."""
        problems = []
        for step in steps:
            try:
                await self.run_step(step)
            except VTSError as exc:
                problems.append(f"{step.get('do')}: {exc}")
            except Exception as exc:          # never let one odd step kill the rule
                log.exception("VTube Studio step failed: %s", step)
                problems.append(f"{step.get('do')}: {exc}")
        return problems

    async def run_step(self, step: dict) -> None:
        do = step.get("do")
        if do == "hotkey":
            await self.client.request("HotkeyTriggerRequest", {"hotkeyID": step["hotkey"]})
        elif do == "expression":
            await self.expression(step["file"], bool(step.get("on", True)), float(step.get("seconds") or 0))
        elif do == "move":
            await self.run_move(step.get("move") or "shake")
        elif do == "tint":
            await self.tint(step["color"], float(step.get("seconds") or 5))
        elif do == "item":
            await self.drop_item(step["file"], step.get("place") or "throw", float(step.get("size") or 0.32),
                                 float(step.get("seconds") or 4))
        elif do == "wait":
            await asyncio.sleep(max(0.0, float(step.get("seconds") or 0)))

    def stop(self) -> None:
        """Cancel every pending switch-back (plugin.py stop()). VTS itself resets tints and unloads our
        items when the connection closes (unloadWhenPluginDisconnects)."""
        for t in list(self._expr_timers.values()) + list(self._tasks) + ([self._tint_timer] if self._tint_timer else []):
            t.cancel()
        self._expr_timers.clear()
        self._tasks.clear()
        self._tint_timer = None

    def _later(self, coro) -> asyncio.Task:
        """Run ``coro`` in the background (item timers, the throw's fall); a VTS refusal there is
        only logged, since the rule that started it has already finished."""
        async def guarded():
            try:
                await coro
            except VTSError as exc:
                log.info("VTube Studio: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("VTube Studio background step failed")
        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ------------------------------------------------------------------ expressions

    async def expression(self, file: str, on: bool, seconds: float) -> None:
        """Switch an expression on (or off); with ``seconds`` > 0 switch it back after that long."""
        await self.client.request("ExpressionActivationRequest", {"expressionFile": file, "active": on, "fadeTime": 0.25})
        old = self._expr_timers.pop(file, None)
        if old is not None:
            old.cancel()
        if seconds > 0:
            async def back():
                await asyncio.sleep(seconds)
                self._expr_timers.pop(file, None)
                try:
                    await self.client.request("ExpressionActivationRequest", {"expressionFile": file, "active": not on})
                except VTSError as exc:
                    log.info("VTube Studio: expression %s not switched back: %s", file, exc)
            self._expr_timers[file] = asyncio.create_task(back())

    # ------------------------------------------------------------------ moves

    async def model_position(self) -> dict:
        """{positionX, positionY, rotation, size} of the model now (CurrentModelRequest)."""
        got = await self.client.request("CurrentModelRequest")
        if not got.get("modelLoaded"):
            raise VTSError("no model is loaded in VTube Studio")
        pos = got.get("modelPosition") or {}
        return {k: float(pos.get(k) or 0) for k in ("positionX", "positionY", "rotation", "size")}

    async def _move_to(self, pos: dict, seconds: float) -> None:
        await self.client.request("MoveModelRequest", {
            "timeInSeconds": max(0.0, min(2.0, seconds)), "valuesAreRelativeToModel": False,
            "positionX": max(-1000.0, min(1000.0, pos["positionX"])),
            "positionY": max(-1000.0, min(1000.0, pos["positionY"])),
            "rotation": max(-360.0, min(360.0, pos["rotation"])),
            "size": max(-100.0, min(100.0, pos["size"])),
        })

    async def run_move(self, name: str) -> None:
        """One of MOVE_SCRIPTS, or "home" (back to the remembered position). A move asked for while
        another one is running is skipped: two at once would fight over the model."""
        if self._move_lock.locked():
            return
        async with self._move_lock:
            if name == "home":
                if self.home:
                    await self._move_to(self.home, 0.6)
                return
            script = MOVE_SCRIPTS.get(name)
            if not script:
                return
            start = await self.model_position()
            try:
                for dx, dy, drot, dsize, secs in script:
                    # spin: from a positive angle, -360 more is the same angle one full turn later
                    rot = start["rotation"] + drot
                    if drot <= -360 and rot < -360:
                        rot += 360
                    await self._move_to({"positionX": start["positionX"] + dx, "positionY": start["positionY"] + dy,
                                         "rotation": rot, "size": start["size"] + dsize}, secs)
                    await asyncio.sleep(secs if secs > 0 else SHAKE_GAP_SEC)
            finally:
                await self._move_to(start, 0)

    # ------------------------------------------------------------------ tint

    async def tint(self, color: str, seconds: float) -> None:
        """Colour the whole model (#rrggbb) and take it off again after ``seconds``. VTS can only
        darken (white = no tint)."""
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        await self.client.request("ColorTintRequest", {
            "colorTint": {"colorR": r, "colorG": g, "colorB": b, "colorA": 255},
            "artMeshMatcher": {"tintAll": True},
        })
        if self._tint_timer is not None:
            self._tint_timer.cancel()

        async def back():
            await asyncio.sleep(seconds)
            self._tint_timer = None
            try:
                await self.client.request("ColorTintRequest", {"colorTint": dict(WHITE), "artMeshMatcher": {"tintAll": True}})
            except VTSError as exc:
                log.info("VTube Studio: tint not taken off: %s", exc)
        self._tint_timer = asyncio.create_task(back())

    # ------------------------------------------------------------------ items

    async def drop_item(self, file: str, place: str, size: float, seconds: float) -> None:
        """Put one of the streamer's VTS items (their VTS "Items" folder) in the scene, then take it
        away again. ``place``: throw (flies in from the side, hits the model, falls off), random,
        top (along the top edge) or center."""
        if place == "throw":
            await self._throw(file, size)
            return
        if place == "center":
            x, y = 0.0, 0.0
        elif place == "top":
            x, y = random.uniform(-0.8, 0.8), 0.8
        else:
            x, y = random.uniform(-0.8, 0.8), random.uniform(-0.6, 0.7)
        iid = await self._load_item(file, x, y, size, random.uniform(-20, 20), fade=0.3)
        self._later(self._unload_after(iid, seconds))

    async def _load_item(self, file: str, x: float, y: float, size: float, rotation: float, fade: float) -> str:
        got = await self.client.request("ItemLoadRequest", {
            "fileName": file, "positionX": x, "positionY": y, "size": max(0.0, min(1.0, size)),
            "rotation": rotation, "fadeTime": fade, "order": random.randint(5, 25), "failIfOrderTaken": False,
            "smoothing": 0, "censored": False, "flipped": False, "locked": False,
            # VTS removes it itself if Stream Core closes before our timer does
            "unloadWhenPluginDisconnects": True,
        })
        return str(got.get("instanceID") or "")

    async def _unload_after(self, instance_id: str, seconds: float) -> None:
        await asyncio.sleep(seconds)
        await self._unload(instance_id)

    async def _unload(self, instance_id: str) -> None:
        if not instance_id:
            return
        try:
            await self.client.request("ItemUnloadRequest", {
                "unloadAllInScene": False, "unloadAllLoadedByThisPlugin": False,
                "allowUnloadingItemsLoadedByUserOrOtherPlugins": False, "instanceIDs": [instance_id],
            })
        except VTSError as exc:
            log.info("VTube Studio: item not taken away: %s", exc)

    async def _throw(self, file: str, size: float) -> None:
        """Fly in from a random side to the model's head, a little shake, then fall off the bottom."""
        try:
            target = await self.model_position()
        except VTSError:
            target = {"positionX": 0.0, "positionY": 0.0, "rotation": 0.0, "size": 0.0}
        side = random.choice((-1.0, 1.0))
        tx = max(-0.9, min(0.9, target["positionX"]))
        ty = max(-0.6, min(0.8, target["positionY"] + 0.25))      # about where the head is
        iid = await self._load_item(file, side * 1.3, ty + random.uniform(-0.2, 0.3), size, 0, fade=0)
        if not iid:
            return
        await self.client.request("ItemMoveRequest", {"itemsToMove": [{
            "itemInstanceID": iid, "timeInSeconds": 0.35, "fadeMode": "easeIn",
            "positionX": tx, "positionY": ty, "size": -1000, "rotation": side * -180,
            "order": -1000, "setFlip": False, "flip": False, "userCanStop": False}]})
        await asyncio.sleep(0.35)
        self._later(self.run_move("shake"))                       # the hit

        async def fall():
            await self.client.request("ItemMoveRequest", {"itemsToMove": [{
                "itemInstanceID": iid, "timeInSeconds": 1.0, "fadeMode": "easeIn",
                "positionX": tx - side * 0.4, "positionY": -1.5, "size": -1000, "rotation": side * -540,
                "order": -1000, "setFlip": False, "flip": False, "userCanStop": False}]})
            await asyncio.sleep(1.1)
            await self._unload(iid)
        self._later(fall())
