"""
What a rule's steps do to the model: each step becomes one or more VTube Studio API requests.

Who calls this: plugin.py ``VTubeStudio.fire`` runs a rule's steps in order with ``Actions.run``, and
plays Stream Core's chat reactions with ``Actions.play_reaction``. The step dicts come from rules.py
``clean_step`` (keep STEP_TYPES there, ``run_step`` here and STEP_LABELS in pages/vts.js in step).

Coordinates are VTube Studio's (README "The VTS Coordinate System"): x and y run -1..1 across the
window (0, 0 = middle), rotation in degrees, model size -100..100, item size 0..1 (0.32 = VTS's own
default). Times are seconds.

Things that switch back by themselves (an expression for 10 s, a red tint for 5 s, an item that
stays 4 s, a white-out for 2 s) are timers, not waits, so the next step and the next rule never wait
for them. A second trigger of the same expression / tint restarts its timer instead of stacking.

A step can use what set its rule off (``RunContext``): the emotes in the chat line, the chatter's
profile picture, the words after the command (a colour for "!hair pink"), the picture of a reaction.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .pictures import SPLAT_FRAMES, Pictures, emoji_file, vts_name
from .rules import colour_from_words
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

# Face reactions: VTS's own tracking parameters, ADDED on top of the streamer's tracking for a moment
# (InjectParameterDataRequest mode "add", so other plugins and the face tracker keep working).
# Each entry: parameter -> amount at the peak; the shape over time is FACE_SHAPES[name].
# FaceAngleX = turn left/right (-30..30), FaceAngleY = up/down, FaceAngleZ = tilt, EyeOpen 0..1,
# MouthSmile / MouthOpen 0..1, Brows 0..1. Names are rules.py FACES.
FACE_SCRIPTS: dict[str, tuple[float, dict[str, float]]] = {
    #              seconds  {parameter: peak amount}
    "flinch":    (0.9, {"FaceAngleX": 22, "FaceAngleZ": 12, "EyeOpenLeft": -1, "EyeOpenRight": -1, "Brows": -0.6}),
    "headpat":   (1.6, {"FaceAngleY": -10, "FaceAngleZ": 6, "EyeOpenLeft": -0.7, "EyeOpenRight": -0.7, "MouthSmile": 0.9}),
    "boop":      (0.45, {"EyeOpenLeft": -1, "EyeOpenRight": -1, "FaceAngleY": 6}),
    "nod":       (1.2, {"FaceAngleY": -14}),
    "no":        (1.2, {"FaceAngleX": 16}),
    "surprised": (1.4, {"EyeOpenLeft": 0.5, "EyeOpenRight": 0.5, "MouthOpen": 0.8, "Brows": 1}),
}
# How the amount moves from 0 to the peak and back (t = 0..1 through the reaction): a quick hit that
# fades (flinch), a soft swell (headpat), back-and-forth (nod / no)
FACE_SHAPES: dict[str, Callable[[float], float]] = {
    "flinch": lambda t: (t / 0.15) if t < 0.15 else max(0.0, 1 - (t - 0.15) / 0.85) ** 2,
    "headpat": lambda t: math.sin(math.pi * t),
    "boop": lambda t: math.sin(math.pi * t),
    "nod": lambda t: math.sin(3 * math.pi * t) * (1 - t),
    "no": lambda t: math.sin(4 * math.pi * t) * (1 - t),
    "surprised": lambda t: min(1.0, t / 0.15) * (1 - max(0.0, t - 0.6) / 0.4),
}
FACE_TICK_SEC = 0.05        # 20 updates a second while a face reaction plays (VTS wants >= 1 a second)

# Screen effects (VTS post-processing): the config values each kind sets (EffectConfigs.cs ids); the
# streamer's own values are read first and put back afterwards. Names are rules.py EFFECTS.
EFFECT_VALUES: dict[str, dict[str, str]] = {
    "flash": {"ColorGrading_Strength": "1", "ColorGrading_Brightness": "100", "ColorGrading_Contrast": "-60",
              "Bloom_Strength": "1", "Bloom_MainIntensity": "1", "Bloom_MainThreshold": "0"},
    "glitch": {"AnalogGlitch_Strength": "1", "AnalogGlitch_ScanlineJitter": "0.6", "AnalogGlitch_ColorDrift": "0.5",
               "AnalogGlitch_HorizontalShake": "0.3", "DigitalGlitch_Strength": "0.4"},
}
STICK_ACTIVE_MAX = 30       # pictures / items stuck on the model at once; older ones come off first
RAIN_MAX = 20               # items falling at once from one step
ARC_HEIGHT = 0.45           # how far above the straight line a lob's high point is (VTS scene units, -1..1)
ARC_SECONDS = 0.55          # a whole lob, from off-screen to the face
ARC_STEPS = 10              # straight ItemMoveRequests a lob is made of (looked smooth on Sen's PC)
SPLAT_FPS = 9               # frames per second of the splat's drips (pictures.SPLAT_FRAMES frames)
FADE_STEPS = 10             # opacity steps of a splat's fade-out, FADE_STEP_SEC apart
FADE_STEP_SEC = 0.1


@dataclass
class RunContext:
    """What set a rule off, for steps that use it. All optional."""
    who: str = ""                                 # display name ("" for a Live button)
    words: str = ""                               # what they typed after the command
    emotes: list[dict] = field(default_factory=list)     # {name, url, animated} of the chat line (rules.line_emotes)
    avatar: str = ""                              # the chatter's profile picture address
    picture: Optional[dict] = None                # a reaction's picture: {"url"} or {"emoji"}
    sample_emoji: str = ""                        # Try / Live button: throw this emoji where emotes / a
                                                  # profile picture / a reaction's picture would go


class Actions:
    """Runs steps against one VTSClient. ``home`` is the model position the "home" move goes back to
    (plugin.py loads / saves it: Remember position on the page). ``pictures`` fetches emotes and
    avatars (pictures.py); ``pictures_allowed`` says whether VTS lets us load them (plugin.py asks)."""

    def __init__(self, client: VTSClient, pictures: Optional[Pictures] = None,
                 pictures_allowed: Callable[[], bool] = lambda: False,
                 on_hit: Optional[Callable[[], None]] = None):
        self.client = client
        self.pictures = pictures
        self.pictures_allowed = pictures_allowed
        self.on_hit = on_hit                          # plugin.py: a thing hit the model (StreamCoreHits number)
        self.home: Optional[dict] = None
        self._move_lock = asyncio.Lock()               # one model move at a time (they'd fight)
        self._face_lock = asyncio.Lock()               # one face reaction at a time
        self._effect_lock = asyncio.Lock()             # one screen effect at a time (each restores the last)
        self._expr_timers: dict[str, asyncio.Task] = {}
        self._tint_timers: dict[str, asyncio.Task] = {}    # "" = whole model, else the parts' key
        self._tasks: set[asyncio.Task] = set()         # item timers and other background bits
        self._stuck: list[str] = []                    # instance ids pinned to the model, oldest first
        self._vts_files: dict[str, str] = {}           # our picture name -> VTS's name for it (this connection)
        self._vts_files_conn = -1
        self._wind_until = 0.0

    # ------------------------------------------------------------------ running

    async def run(self, steps: list[dict], ctx: Optional[RunContext] = None) -> list[str]:
        """Do every step in order. Returns the problems (empty = all fine); one failed step doesn't
        stop the others (a missing hotkey shouldn't cancel the tint after it)."""
        ctx = ctx or RunContext()
        problems = []
        for step in steps:
            try:
                await self.run_step(step, ctx)
            except (VTSError, ValueError) as exc:
                problems.append(f"{step.get('do')}: {exc}")
            except Exception as exc:          # never let one odd step kill the rule
                log.exception("VTube Studio step failed: %s", step)
                problems.append(f"{step.get('do')}: {exc}")
        return problems

    async def run_step(self, step: dict, ctx: Optional[RunContext] = None) -> None:
        ctx = ctx or RunContext()
        do = step.get("do")
        if do == "hotkey":
            await self.client.request("HotkeyTriggerRequest", {"hotkeyID": step["hotkey"]})
        elif do == "expression":
            await self.expression(step["file"], bool(step.get("on", True)), float(step.get("seconds") or 0))
        elif do == "move":
            await self.run_move(step.get("move") or "shake")
        elif do == "tint":
            color = (colour_from_words(ctx.words) if step.get("from_chat") else "") or step["color"]
            await self.tint(color, float(step.get("seconds") or 5), step.get("parts") or [])
        elif do == "item":
            loader = self._item_loader(step["file"])
            await self.place_thing(loader, step.get("place") or "throw", float(step.get("size") or 0.32),
                                   float(step.get("seconds") or 4), parts=step.get("parts") or [])
        elif do == "picture":
            await self.picture_step(step, ctx)
        elif do == "face":
            await self.face(step.get("face") or "flinch")
        elif do == "wind":
            await self.wind(int(step.get("strength") or 80), float(step.get("seconds") or 5))
        elif do == "effect":
            await self.effect(step.get("effect") or "flash", float(step.get("seconds") or 2), step.get("preset") or "")
        elif do == "model":
            await self.client.request("ModelLoadRequest", {"modelID": step["model"]}, timeout=15)
        elif do == "clear":
            await self.clear_stuck()
        elif do == "wait":
            await asyncio.sleep(max(0.0, float(step.get("seconds") or 0)))

    def stop(self) -> None:
        """Cancel every pending switch-back (plugin.py stop()). VTS itself resets tints and unloads our
        items when the connection closes (unloadWhenPluginDisconnects)."""
        for t in list(self._expr_timers.values()) + list(self._tasks) + list(self._tint_timers.values()):
            t.cancel()
        self._expr_timers.clear()
        self._tasks.clear()
        self._tint_timers.clear()
        self._stuck.clear()

    def _later(self, coro) -> asyncio.Task:
        """Run ``coro`` in the background (item timers, the throw's fall); a VTS refusal there is
        only logged, since the rule that started it has already finished."""
        async def guarded():
            try:
                await coro
            except (VTSError, ValueError) as exc:
                log.info("VTube Studio: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("VTube Studio background step failed")
        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _hit(self) -> None:
        if self.on_hit is not None:
            try:
                self.on_hit()
            except Exception:
                log.exception("hit callback failed")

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

    # ------------------------------------------------------------------ face reactions

    async def face(self, name: str) -> None:
        """A short face reaction over the streamer's own tracking (FACE_SCRIPTS). Skipped while
        another one plays. Parameters the model doesn't use are simply ignored by VTS."""
        script = FACE_SCRIPTS.get(name)
        if script is None or self._face_lock.locked():
            return
        seconds, peaks = script
        shape = FACE_SHAPES.get(name, FACE_SHAPES["headpat"])
        side = random.choice((-1.0, 1.0))           # flinch / tilt away to a random side
        async with self._face_lock:
            start = time.monotonic()
            while True:
                t = (time.monotonic() - start) / seconds
                if t >= 1:
                    break
                k = shape(t)
                values = [{"id": pid, "value": round(amount * k * (side if pid in ("FaceAngleX", "FaceAngleZ") else 1), 3)}
                          for pid, amount in peaks.items()]
                await self.client.request("InjectParameterDataRequest", {"mode": "add", "parameterValues": values})
                await asyncio.sleep(FACE_TICK_SEC)

    # ------------------------------------------------------------------ hair / physics

    async def wind(self, strength: int, seconds: float) -> None:
        """Blow the model's hair and clothes: VTS's physics wind at ``strength`` (0..100) for ``seconds``.
        VTS keeps an override at most 5 s, so it is sent again every 4 s in the background. Needs a
        model with physics (VTS answers "no physics setup" otherwise)."""
        await self._send_wind(strength, min(5.0, seconds))
        self._wind_until = time.monotonic() + seconds
        if seconds > 5:
            async def keep():
                while time.monotonic() < self._wind_until - 0.5:
                    await asyncio.sleep(4)
                    left = self._wind_until - time.monotonic()
                    if left <= 0.5:
                        break
                    await self._send_wind(strength, min(5.0, left))
            self._later(keep())

    async def _send_wind(self, strength: int, seconds: float) -> None:
        # the whole model's base wind (0..100, like VTS's own slider); VTS clamps the timer to 0.5..5 s
        await self.client.request("SetCurrentModelPhysicsRequest", {
            "strengthOverrides": [],
            "windOverrides": [{"id": "", "value": max(0, min(100, strength)), "setBaseValue": True,
                               "overrideSeconds": max(0.5, min(5.0, seconds))}]})

    # ------------------------------------------------------------------ screen effects

    async def effect(self, kind: str, seconds: float, preset: str = "") -> None:
        """A screen effect for ``seconds`` (VTS post-processing, Windows / macOS): a white-out flash,
        a glitch, random chaos or one of the streamer's own presets; then everything goes back the way
        it was (the active preset, or every value that wasn't at its default, and post-processing
        on / off). Skipped while another effect plays."""
        if self._effect_lock.locked():
            return
        async with self._effect_lock:
            before = await self.client.request("PostProcessingListRequest", {
                "fillPostProcessingPresetsArray": False, "fillPostProcessingEffectsArray": True, "effectIDFilter": []})
            if not before.get("postProcessingSupported", True):
                raise VTSError("VTube Studio has no screen effects on this computer")
            body = {"postProcessingOn": True, "setPostProcessingPreset": False, "setPostProcessingValues": False,
                    "presetToSet": "", "postProcessingFadeTime": 0.1, "setAllOtherValuesToDefault": False,
                    "usingRestrictedEffects": False, "randomizeAll": False, "randomizeAllChaosLevel": 0.0,
                    "postProcessingValues": []}
            if kind == "preset":
                body.update(setPostProcessingPreset=True, presetToSet=preset, postProcessingFadeTime=0.4)
            elif kind == "chaos":
                body.update(randomizeAll=True, randomizeAllChaosLevel=0.45, postProcessingFadeTime=0.3)
            else:
                values = EFFECT_VALUES.get(kind) or EFFECT_VALUES["flash"]
                body.update(setPostProcessingValues=True,
                            postProcessingValues=[{"configID": k, "configValue": v} for k, v in values.items()])
            await self.client.request("PostProcessingUpdateRequest", body)
            try:
                await asyncio.sleep(seconds)
            finally:
                await self._restore_effects(before)

    async def _restore_effects(self, before: dict) -> None:
        """Put post-processing back as ``before`` (a PostProcessingListResponse) had it."""
        body = {"postProcessingOn": bool(before.get("postProcessingActive")), "setPostProcessingPreset": False,
                "setPostProcessingValues": False, "presetToSet": "", "postProcessingFadeTime": 1.0,
                "setAllOtherValuesToDefault": False, "usingRestrictedEffects": False, "randomizeAll": False,
                "randomizeAllChaosLevel": 0.0, "postProcessingValues": []}
        if before.get("presetIsActive") and before.get("activePreset"):
            body.update(setPostProcessingPreset=True, presetToSet=str(before["activePreset"]))
        else:
            body.update(setPostProcessingValues=True, setAllOtherValuesToDefault=True,
                        postProcessingValues=_changed_values(before))
            if not body["postProcessingValues"]:          # VTS wants at least one value with this flag
                body["postProcessingValues"] = [{"configID": "ColorGrading_Strength", "configValue": "0"}]
        await self.client.request("PostProcessingUpdateRequest", body)

    # ------------------------------------------------------------------ tint

    async def tint(self, color: str, seconds: float, parts: Optional[list[str]] = None) -> None:
        """Colour the whole model, or only the parts whose ArtMesh names hold one of ``parts``
        (#rrggbb), and take it off again after ``seconds``. VTS can only darken (white = no tint)."""
        parts = list(parts or [])
        matcher: dict[str, Any] = {"nameContains": parts} if parts else {"tintAll": True}
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        got = await self.client.request("ColorTintRequest", {
            "colorTint": {"colorR": r, "colorG": g, "colorB": b, "colorA": 255}, "artMeshMatcher": matcher})
        if parts and not int(got.get("matchedArtMeshes") or 0):
            raise VTSError(f"no part of the model is named like {', '.join(parts)}")
        key = ",".join(parts)
        old = self._tint_timers.pop(key, None)
        if old is not None:
            old.cancel()

        async def back():
            await asyncio.sleep(seconds)
            self._tint_timers.pop(key, None)
            try:
                await self.client.request("ColorTintRequest", {"colorTint": dict(WHITE), "artMeshMatcher": matcher})
            except VTSError as exc:
                log.info("VTube Studio: tint not taken off: %s", exc)
        self._tint_timers[key] = asyncio.create_task(back())

    # ------------------------------------------------------------------ items and pictures

    def _item_loader(self, file: str) -> Callable[..., Awaitable[str]]:
        """A loader for one of the streamer's VTS items (their VTS "Items" folder)."""
        async def load(x, y, size, rotation, fade):
            return await self._load_item(file, x, y, size, rotation, fade)
        return load

    def _picture_loader(self, *, url: str = "", emoji: str = "") -> Callable[..., Awaitable[str]]:
        """A loader for a picture that isn't a VTS item (pictures.py). Needs the "load custom images"
        permission; VTS keeps each picture under its own name until it restarts, so the bytes are sent
        once per connection and later loads use that name. The loader carries ``.splat``: a loader of
        the same picture's splat (pictures.Pictures.get_splat), used by _splat on contact."""
        load = self._custom_loader(lambda: self.pictures.get(url=url, emoji=emoji))
        load.splat = self._custom_loader(lambda: self.pictures.get_splat(url=url, emoji=emoji))
        return load

    def _custom_loader(self, fetch: Callable[[], Awaitable[tuple[bytes, str]]]) -> Callable[..., Awaitable[str]]:
        """Loader (x, y, size, rotation, fade) -> VTS instance id of the picture ``fetch`` gives."""
        async def load(x, y, size, rotation, fade):
            if self.pictures is None:
                raise ValueError("pictures aren't available")
            if not self.pictures_allowed():
                raise ValueError("VTube Studio hasn't allowed pictures yet (press Allow pictures on the VTube Studio page)")
            data, kind = await fetch()
            name = vts_name(data, kind)
            if self._vts_files_conn != self.client.connection_number:
                self._vts_files.clear()
                self._vts_files_conn = self.client.connection_number
            known = self._vts_files.get(name)
            if known:
                try:
                    return await self._load_item(known, x, y, size, rotation, fade)
                except VTSError:
                    self._vts_files.pop(name, None)       # VTS restarted and forgot it: send the bytes again
            got = await self._load_item(name, x, y, size, rotation, fade, data=data)
            return got
        return load

    async def picture_step(self, step: dict, ctx: RunContext) -> None:
        """Throw / stick / rain the pictures the step names (rules.py PICTURE_SOURCES)."""
        src = step.get("source") or "emotes"
        loaders: list = []
        count = max(1, int(step.get("count") or 1))
        if ctx.sample_emoji and ((src == "emotes" and not ctx.emotes) or (src == "avatar" and not ctx.avatar)
                                 or (src == "reaction" and not ctx.picture)):
            src, step = "emoji", {**step, "emoji": ctx.sample_emoji}
        if src == "emotes":
            urls = [e["url"] for e in ctx.emotes if e.get("url")]
            if not urls:
                return                                   # a line without emotes: nothing to throw
            # the line's emotes in turn, ``count`` pictures (a 3-emote line with count 6 throws each twice)
            loaders = [self._picture_loader(url=urls[i % len(urls)]) for i in range(count)]
        elif src == "avatar":
            if not ctx.avatar:
                raise ValueError("no profile picture for this chatter")
            loaders = [self._picture_loader(url=ctx.avatar)] * count
        elif src == "picture":
            loaders = [self._picture_loader(url=step.get("url") or "")] * count
        elif src == "emoji":
            loaders = [self._picture_loader(emoji=step.get("emoji") or "")] * count
        elif src == "reaction":
            pic = ctx.picture or {}
            if not pic:
                return
            loaders = [self._picture_loader(url=pic.get("url") or "", emoji=pic.get("emoji") or "")] * count
        loaders = loaders[:RAIN_MAX]
        place = step.get("place") or "throw"
        size = float(step.get("size") or 0.35)  # 0.35: a 0.2 tomato was ~30 px wide in VTS on Sen's PC (2026-12-30), too small to read on stream
        seconds = float(step.get("seconds") or 5)
        if place == "rain":
            await self.rain(loaders, size, seconds)
            return
        for i, loader in enumerate(loaders):
            await self.place_thing(loader, place, size, seconds, parts=step.get("parts") or [])
            if i + 1 < len(loaders):
                await asyncio.sleep(0.18)               # several throws: a quick volley, not one lump

    async def place_thing(self, loader, place: str, size: float, seconds: float, parts: Optional[list[str]] = None) -> None:
        """Put one item / picture in the scene and take it away again. ``place``: throw (flies in
        from the side, hits the model, falls off), stick (hits, then stays pinned to the model and
        moves with it for ``seconds``), random, top (along the top edge) or center."""
        if place == "throw":
            await self._throw(loader, size)
            return
        if place == "stick":
            await self._stick(loader, size, seconds, parts or [])
            return
        if place == "splat":
            await self._splat(loader, getattr(loader, "splat", None), size, seconds)
            return
        if place == "center":
            x, y = 0.0, 0.0
        elif place == "top":
            x, y = random.uniform(-0.8, 0.8), 0.8
        else:
            x, y = random.uniform(-0.8, 0.8), random.uniform(-0.6, 0.7)
        iid = await loader(x, y, size, random.uniform(-20, 20), 0.3)
        self._later(self._unload_after(iid, seconds))

    # older name, kept for anything that still calls it (actions of rules saved before round 2)
    async def drop_item(self, file: str, place: str, size: float, seconds: float) -> None:
        await self.place_thing(self._item_loader(file), place, size, seconds)

    async def _load_item(self, file: str, x: float, y: float, size: float, rotation: float, fade: float,
                         data: Optional[bytes] = None) -> str:
        """ItemLoadRequest; with ``data`` a custom picture (base64), remembered under VTS's name for it."""
        body = {
            "fileName": file, "positionX": x, "positionY": y, "size": max(0.0, min(1.0, size)),
            "rotation": rotation, "fadeTime": fade, "order": random.randint(5, 25), "failIfOrderTaken": False,
            "smoothing": 0, "censored": False, "flipped": False, "locked": False,
            # VTS removes it itself if Stream Core closes before our timer does
            "unloadWhenPluginDisconnects": True,
        }
        if data is not None:
            body.update(customDataBase64=base64.b64encode(data).decode("ascii"), customDataAskUserFirst=False,
                        customDataSkipAskingUserIfWhitelisted=True, customDataAskTimer=-1)
        got = await self.client.request("ItemLoadRequest", body, timeout=10 if data is not None else 6)
        if data is not None and got.get("fileName"):
            self._vts_files[file] = str(got["fileName"])
        return str(got.get("instanceID") or "")

    async def _unload_after(self, instance_id: str, seconds: float) -> None:
        await asyncio.sleep(seconds)
        await self._unload(instance_id)

    async def _unload(self, instance_id: str) -> None:
        if not instance_id:
            return
        if instance_id in self._stuck:
            self._stuck.remove(instance_id)
        for attempt in range(3):
            try:
                await self.client.request("ItemUnloadRequest", {
                    "unloadAllInScene": False, "unloadAllLoadedByThisPlugin": False,
                    "allowUnloadingItemsLoadedByUserOrOtherPlugins": False, "instanceIDs": [instance_id],
                })
                return
            except VTSError as exc:
                # 753-style refusals while a VTS window is open: try again a little later so a thrown
                # thing doesn't stay on screen (seen on Sen's PC, 2026-12-30)
                if attempt == 2 or not self.client.connected:
                    log.info("VTube Studio: item not taken away: %s", exc)
                    return
                await asyncio.sleep(2.0 * (attempt + 1))

    async def clear_stuck(self) -> None:
        """Take everything stuck on the model off again (the "clear" step, e.g. on a model click)."""
        for iid in list(self._stuck):
            await self._unload(iid)

    async def _head(self) -> tuple[float, float]:
        """About where the model's face is (x, y): a bit above the model's middle. +0.25 landed on the
        Dwarf model's forehead / goggles on Sen's PC (2026-12-30), so it's +0.15."""
        try:
            target = await self.model_position()
        except VTSError:
            target = {"positionX": 0.0, "positionY": 0.0, "rotation": 0.0, "size": 0.0}
        return (max(-0.9, min(0.9, target["positionX"])), max(-0.6, min(0.8, target["positionY"] + 0.15)))

    async def _fly_in(self, loader, size: float) -> tuple[str, float, float, float]:
        """Load the thing off-screen on a random side and lob it at the head in an arc (up to a high
        point halfway, then down onto the head, spinning; two ItemMoveRequests of ARC_SECONDS each,
        because VTS only moves items in straight lines). (id, x, y, side)."""
        tx, ty = await self._head()
        side = random.choice((-1.0, 1.0))
        sx, sy = side * 1.3, ty + random.uniform(-0.25, 0.05)
        iid = await loader(sx, sy, size, 0, 0)
        if not iid:
            return "", tx, ty, side
        tx += random.uniform(-0.12, 0.12)                       # hits spread over the face, not one spot
        ty += random.uniform(-0.12, 0.06)
        # VTS only moves items in straight lines, so the lob is ARC_STEPS short moves along a parabola
        # (peak ARC_HEIGHT above the straight line), spinning to side * -540 degrees on the way
        step = ARC_SECONDS / ARC_STEPS
        for n in range(1, ARC_STEPS + 1):
            t = n / ARC_STEPS
            x = sx + (tx - sx) * t
            y = sy + (ty - sy) * t + ARC_HEIGHT * 4 * t * (1 - t)
            await self._move(iid, x, min(y, 0.98), side * -540 * t, step, "linear")
            await asyncio.sleep(step)
        self._hit()
        self._later(self.run_move("shake"))                       # the hit
        return iid, tx, ty, side

    async def _move(self, iid: str, x: float, y: float, rotation: float, seconds: float, fade: str) -> None:
        """One ItemMoveRequest of item ``iid`` to x / y (VTS's -1..1 scene units) turned to ``rotation``
        degrees over ``seconds``; size and order stay (-1000 = keep). ``fade``: linear / easeIn / easeOut ..."""
        await self.client.request("ItemMoveRequest", {"itemsToMove": [{
            "itemInstanceID": iid, "timeInSeconds": seconds, "fadeMode": fade,
            "positionX": x, "positionY": y, "size": -1000, "rotation": rotation,
            "order": -1000, "setFlip": False, "flip": False, "userCanStop": False}]})

    async def _throw(self, loader, size: float) -> None:
        """Fly in from a random side to the model's head, a little shake, then fall off the bottom."""
        iid, tx, ty, side = await self._fly_in(loader, size)
        if not iid:
            return

        async def fall():
            await self.client.request("ItemMoveRequest", {"itemsToMove": [{
                "itemInstanceID": iid, "timeInSeconds": 1.0, "fadeMode": "easeIn",
                "positionX": tx - side * 0.4, "positionY": -1.5, "size": -1000, "rotation": side * -540,
                "order": -1000, "setFlip": False, "flip": False, "userCanStop": False}]})
            await asyncio.sleep(1.1)
            await self._unload(iid)
        self._later(fall())

    async def _splat(self, loader, splat_loader, size: float, seconds: float) -> None:
        """Lob it at the face, and on contact swap it for its splat (pictures.splat_picture: an animated
        blob in its own colour) at exactly the spot it hit; its drips run down once
        (ItemAnimationControlRequest, stops on the last frame), it stays ``seconds`` in all, then fades
        out (opacity steps) and goes. Items from VTS's Items folder have no splat picture
        (``splat_loader`` None): they're just taken away on contact."""
        iid, tx, ty, _ = await self._fly_in(loader, size)
        if not iid:
            return
        if splat_loader is None:
            await self._unload(iid)
            return
        try:
            # 0.9: at 1.3 x the splat covered the whole face and the drips reached the chest (Sen's PC, 2026-12-30)
            sid = await splat_loader(tx, ty, size * 0.9, random.uniform(-12, 12), 0)
        except (VTSError, ValueError) as exc:
            log.info("VTube Studio: no splat: %s", exc)
            sid = ""
        await self._unload(iid)
        if not sid:
            return
        # Not pinned: pinning moves the item to a vertex of the mesh, and Sen wants the splat exactly
        # where the tomato hit (2026-12-30). It stays only a few seconds, so following the head matters less.
        last = SPLAT_FRAMES - 1
        await self._animate(sid, {"framerate": SPLAT_FPS, "frame": 0, "setAutoStopFrames": True,
                                  "autoStopFrames": [last], "setAnimationPlayState": True,
                                  "animationPlayState": True})

        async def fade():
            await asyncio.sleep(max(0.5, seconds - FADE_STEPS * FADE_STEP_SEC))
            for n in range(1, FADE_STEPS + 1):
                if not await self._animate(sid, {"opacity": round(1 - n / FADE_STEPS, 2)}):
                    break                                      # older VTS: it just goes at the end
                await asyncio.sleep(FADE_STEP_SEC)
            await self._unload(sid)
        self._later(fade())

    async def _animate(self, iid: str, change: dict) -> bool:
        """ItemAnimationControlRequest for item ``iid``: only the fields in ``change`` (the rest -1 /
        off = leave as it is). False when VTS refused it."""
        body = {"itemInstanceID": iid, "framerate": -1, "frame": -1, "brightness": -1, "opacity": -1,
                "setAutoStopFrames": False, "autoStopFrames": [], "setAnimationPlayState": False,
                "animationPlayState": False}
        body.update(change)
        try:
            await self.client.request("ItemAnimationControlRequest", body)
            return True
        except VTSError as exc:
            log.info("VTube Studio: item animation refused: %s", exc)
            return False

    async def _stick(self, loader, size: float, seconds: float, parts: list[str]) -> None:
        """Fly in and stay stuck on the model (ItemPinRequest, a random spot of a random part, or of a
        part named like ``parts``), moving with it, for ``seconds``; at most STICK_ACTIVE_MAX at once."""
        iid, _, _, _ = await self._fly_in(loader, size)
        if not iid:
            return
        art_mesh = ""
        if parts:
            art_mesh = await self._some_art_mesh(parts)
        try:
            await self.client.request("ItemPinRequest", {
                "pin": True, "itemInstanceID": iid, "angleRelativeTo": "RelativeToCurrentItemRotation",
                "sizeRelativeTo": "RelativeToCurrentItemSize", "vertexPinType": "Random",
                "pinInfo": {"modelID": "", "artMeshID": art_mesh, "angle": 0, "size": 0}})
        except VTSError as exc:
            log.info("VTube Studio: couldn't stick it on the model: %s", exc)
        self._stuck.append(iid)
        while len(self._stuck) > STICK_ACTIVE_MAX:
            self._later(self._unload(self._stuck[0]))
            self._stuck.pop(0)
        self._later(self._unload_after(iid, seconds))

    async def _some_art_mesh(self, parts: list[str]) -> str:
        """A random ArtMesh whose name holds one of ``parts`` ("" when none does: VTS then picks)."""
        try:
            got = await self.client.request("ArtMeshListRequest")
        except VTSError:
            return ""
        names = [str(n) for n in got.get("artMeshNames") or [] if any(p in str(n).lower() for p in parts)]
        return random.choice(names) if names else ""

    async def rain(self, loaders: list, size: float, seconds: float) -> None:
        """Rain: each thing falls from above the top edge at a random spot, spins a bit, piles up along
        the bottom and stays there for ``seconds`` before it goes."""
        async def one(loader, delay):
            await asyncio.sleep(delay)
            x = random.uniform(-0.9, 0.9)
            iid = await loader(x, 1.25, size, random.uniform(-30, 30), 0)
            if not iid:
                return
            fall = random.uniform(1.1, 1.8)
            await self.client.request("ItemMoveRequest", {"itemsToMove": [{
                "itemInstanceID": iid, "timeInSeconds": fall, "fadeMode": "easeIn",
                "positionX": x + random.uniform(-0.1, 0.1), "positionY": random.uniform(-0.95, -0.8), "size": -1000,
                "rotation": random.uniform(-200, 200), "order": -1000, "setFlip": False, "flip": False,
                "userCanStop": False}]})
            await asyncio.sleep(fall + seconds)
            await self._unload(iid)
        for i, loader in enumerate(loaders[:RAIN_MAX]):
            self._later(one(loader, i * 0.12))
        self._hit()

    # ------------------------------------------------------------------ Stream Core reactions

    async def play_reaction(self, data: dict, size: float = 0.35, flinch: bool = True) -> bool:
        """Play one of Stream Core's chat reactions on the model (core/reactions.py packet ``data``):
        thrown things fly at the head (a splat / stick sticks there for a while), rains and confetti
        fall and pile up, FLASHBANG whites the screen out, police lights flash red and blue, cheers
        make the model hop. True when something played (Core counts that as delivered)."""
        effect = str(data.get("effect") or "")
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        count = max(1, min(RAIN_MAX, int(data.get("count") or 1)))
        loader = self._reaction_loader(params)
        secs = _f(params.get("duration_sec"), 3, 0.5, 30)
        if effect == "throw":
            if loader is None:
                return False
            impact = str(params.get("impact") or "splat")
            for i in range(count):
                if impact == "splat":                      # Sen 2026-12-30: lob, splat, smear down, fade
                    await self._splat(loader, getattr(loader, "splat", None), size, _f(params.get("stick_sec"), 4, 1, 60))
                elif impact == "stick":
                    await self._stick(loader, size, _f(params.get("stick_sec"), 6, 1, 60), [])
                else:
                    await self._throw(loader, size)
                if i + 1 < count:
                    await asyncio.sleep(0.18)
            if flinch:
                self._later(self.face("flinch"))
            return True
        if effect in ("pile_up", "rain", "fall_down", "float_up", "confetti", "fireworks"):
            if loader is None:
                loader = self._picture_loader(emoji="🎉") if emoji_file("🎉") else None
            if loader is None:
                return False
            n = min(RAIN_MAX, max(count * 4, int(_f(params.get("count"), 8, 1, RAIN_MAX))))
            await self.rain([loader] * n, size * 0.8, secs)
            return True
        if effect == "lights":
            mode = str(params.get("mode") or "flicker")
            if mode == "flash":
                self._later(self.effect("flash", min(secs, 4)))
                return True
            if mode == "police":
                self._later(self._police(secs))
                return True
            color = str(params.get("color") or "#ff3b6b")
            await self.tint(color if len(color) == 7 and color.startswith("#") else "#ff3b6b", secs)
            return True
        if effect == "stage_fire":
            await self.tint("#ff8a3a", secs)
            self._later(self.run_move("shake"))
            return True
        if effect == "camera_shake":
            await self.run_move("shake")
            return True
        if effect in ("wiggle", "crowd_motion", "stand_cheer", "stadium_wave", "highfive"):
            await self.run_move("hop" if effect != "wiggle" else "wobble")
            return True
        return False                                   # seats, signs, spotlights: nothing on a model

    def can_play_reaction(self, data: dict) -> bool:
        """Whether play_reaction would show something for this reaction (decided without asking VTS,
        so Core gets its answer at once). A thrown thing needs a picture we can load."""
        effect = str(data.get("effect") or "")
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        if effect == "throw":
            return self.pictures_allowed() and self._reaction_loader(params) is not None
        if effect in ("pile_up", "rain", "fall_down", "float_up", "confetti", "fireworks"):
            return self.pictures_allowed()
        return effect in ("lights", "stage_fire", "camera_shake", "wiggle", "crowd_motion", "stand_cheer",
                          "stadium_wave", "highfive")

    def _reaction_loader(self, params: dict):
        """The loader for a reaction's thing: its picture (object_image: a reaction picture, Stored
        file or known emote) or a bundled emoji for an emoji object; None when there is neither."""
        img = params.get("object_image") if isinstance(params.get("object_image"), dict) else None
        if img and img.get("url"):
            return self._picture_loader(url=str(img["url"]))
        obj = str(params.get("object") or "")
        if obj and emoji_file(obj):
            return self._picture_loader(emoji=obj)
        return None

    async def _police(self, seconds: float) -> None:
        """Police lights: the model flashes red and blue for ``seconds``."""
        end = time.monotonic() + seconds
        red = True
        while time.monotonic() < end:
            await self.tint("#ff3030" if red else "#3a5cff", 0.6)
            red = not red
            await asyncio.sleep(0.35)


def _f(v: Any, default: float, lo: float, hi: float) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    return default if n != n else max(lo, min(hi, n))


def _changed_values(listing: dict) -> list[dict]:
    """Every post-processing config of a PostProcessingListResponse that isn't at its default, as
    {configID, configValue} for PostProcessingUpdateRequest (to put the streamer's look back)."""
    out = []
    for eff in listing.get("postProcessingEffects") or []:
        for c in (eff or {}).get("configEntries") or []:
            t = str(c.get("type") or "").lower()
            if t == "float" and c.get("floatValue") != c.get("floatDefault"):
                out.append({"configID": c["enumID"], "configValue": str(c.get("floatValue"))})
            elif t == "int" and c.get("intValue") != c.get("intDefault"):
                out.append({"configID": c["enumID"], "configValue": str(c.get("intValue"))})
            elif t == "bool" and c.get("boolValue") != c.get("boolDefault"):
                out.append({"configID": c["enumID"], "configValue": "true" if c.get("boolValue") else "false"})
            elif t == "color" and c.get("colorValue") and c.get("colorValue") != c.get("colorDefault"):
                out.append({"configID": c["enumID"], "configValue": str(c["colorValue"])})
            elif t == "string" and c.get("stringValue") != c.get("stringDefault"):
                out.append({"configID": c["enumID"], "configValue": str(c.get("stringValue") or "")})
            elif t == "sceneitem" and c.get("sceneItemValue") != c.get("sceneItemDefault"):
                out.append({"configID": c["enumID"], "configValue": str(c.get("sceneItemValue") or "")})
    return [v for v in out if v.get("configID")]
