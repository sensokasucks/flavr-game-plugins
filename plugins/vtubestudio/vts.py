"""
The connection to VTube Studio's own plugin API (a WebSocket on the streamer's PC).

VTube Studio (VTS) runs a WebSocket server, ws://127.0.0.1:8001 by default, once the streamer ticks
"Start API (allow plugins)" in VTS's settings. Every message is JSON with the same envelope:

    {"apiName": "VTubeStudioPublicAPI", "apiVersion": "1.0", "requestID": "...",
     "messageType": "HotkeyTriggerRequest", "data": {...}}

and VTS answers with the same requestID and "<Name>Response" (or "APIError" with data.errorID).
Spec: https://github.com/DenchiSoft/VTubeStudio (README "API Details").

Who calls this: plugin.py VTubeStudio owns one VTSClient; start() runs ``run()`` as a task, and
actions.py sends requests through ``request()``. Settings that drive it: ``vtubestudio.host`` /
``vtubestudio.port`` in config.yaml (the Settings → Plugins card).

Approval: the first time, VTS shows "Allow plugin 'Stream Core' by 'FlaVR'?" (AuthenticationTokenRequest).
The token it hands back is kept in the plugin's own database (store.Store kv "token") and used for
every later connection (AuthenticationRequest), so the streamer is asked once. When they press Deny,
we do NOT ask again on our own (that would pop the window up every few seconds); the dashboard page's
"Ask VTube Studio again" button calls ``ask_again()``.

PLUGIN_NAME / PLUGIN_DEVELOPER must never change: VTS ties the token to exactly these two strings,
so changing them would make every streamer approve the plugin again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

import websockets

log = logging.getLogger("plugins.vtubestudio.vts")

API_NAME = "VTubeStudioPublicAPI"
API_VERSION = "1.0"
# Shown in VTS's "allow this plugin?" window. Keep both fixed (see module docstring).
PLUGIN_NAME = "Stream Core"
PLUGIN_DEVELOPER = "FlaVR"

REQUEST_TIMEOUT_SEC = 6.0        # an ordinary request (hotkey, move ...) that gets no answer fails after this
APPROVAL_TIMEOUT_SEC = 120.0     # the "allow plugin?" window waits for the streamer's click this long
RETRY_MIN_SEC = 2.0              # reconnect wait after a dropped / refused connection, doubling ...
RETRY_MAX_SEC = 30.0             # ... up to this

# VTS error ids we act on (Files/ErrorID.cs in the VTS repo)
ERR_API_OFF = 1                  # "Start API" is off in VTS
ERR_NEEDS_AUTH = 8               # the session isn't authenticated (token revoked in VTS)
ERR_TOKEN_DENIED = 50            # the streamer pressed Deny on the approval window
ERR_TOKEN_ONGOING = 51           # an approval window is already open


class VTSError(Exception):
    """A request VTS refused (``error_id`` from its APIError) or that never got an answer (-1)."""

    def __init__(self, message: str, error_id: int = -1):
        super().__init__(message)
        self.error_id = error_id


class VTSClient:
    """One WebSocket link to VTube Studio that reconnects by itself.

    ``state`` is what the dashboard shows: "off" (not started), "connecting", "no_vts" (nothing
    answers on the port), "waiting" (the approval window is open in VTS), "denied" (Deny was pressed;
    waits for ask_again), "connected". ``detail`` says more in plain words.

    load_token / save_token: async callables reading / writing the saved approval token (store.py).
    on_connected: awaited after every successful sign-in (plugin.py refreshes the hotkey lists).
    """

    def __init__(self, host: str, port: int,
                 load_token: Callable[[], Awaitable[str]],
                 save_token: Callable[[str], Awaitable[None]],
                 on_connected: Optional[Callable[[], Awaitable[None]]] = None,
                 on_event: Optional[Callable[[str, dict], Awaitable[None]]] = None):
        self.host = host or "127.0.0.1"
        self.port = int(port or 8001)
        self._load_token = load_token
        self._save_token = save_token
        self._on_connected = on_connected
        self._on_event = on_event
        self.state = "off"
        self.detail = ""
        self.vts_version = ""
        self._ws: Any = None
        self._pending: dict[str, asyncio.Future] = {}
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()       # ask_again() cuts the retry wait short
        self._may_ask = True               # False after Deny until ask_again()
        self._send_lock = asyncio.Lock()
        # Goes up by one on every sign-in: VTS forgets custom pictures when it restarts, so actions.py
        # drops the names it remembered when this changes
        self.connection_number = 0

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}"

    @property
    def connected(self) -> bool:
        return self.state == "connected" and self._ws is not None

    # ------------------------------------------------------------------ lifecycle

    def stop(self) -> None:
        """Ask run() to close the link and return (plugin.py stop())."""
        self._stop.set()
        self._wake.set()
        ws = self._ws
        if ws is not None:
            asyncio.ensure_future(self._close(ws))

    @staticmethod
    async def _close(ws) -> None:
        try:
            await ws.close()
        except Exception:
            pass

    def ask_again(self) -> None:
        """The streamer pressed "Ask VTube Studio again" (after Deny, or a revoked token): show
        VTS's approval window on the next try, and try right away."""
        self._may_ask = True
        self._wake.set()

    async def run(self) -> None:
        """Connect, sign in, read answers; reconnect with a growing wait until stop(). Never raises."""
        wait = RETRY_MIN_SEC
        while not self._stop.is_set():
            self.state, self.detail = "connecting", f"Connecting to VTube Studio at {self.url}"
            try:
                async with websockets.connect(self.url, open_timeout=5, ping_interval=20,
                                              max_size=2 ** 24) as ws:
                    self._ws = ws
                    reader = asyncio.create_task(self._read(ws), name="vtubestudio-read")
                    try:
                        if await self._sign_in():
                            wait = RETRY_MIN_SEC
                            self.connection_number += 1
                            self.state, self.detail = "connected", f"Connected to VTube Studio {self.vts_version}".strip()
                            log.info("VTube Studio: connected at %s", self.url)
                            if self._on_connected is not None:
                                try:
                                    await self._on_connected()
                                except Exception:
                                    log.exception("VTube Studio: after-connect refresh failed")
                            await reader          # until VTS closes or stop()
                        else:
                            reader.cancel()
                    finally:
                        if not reader.done():
                            reader.cancel()
                        self._ws = None
                        self._fail_pending("VTube Studio connection closed")
            except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as exc:
                if self.state not in ("denied", "waiting"):
                    self.state = "no_vts"
                    self.detail = (f"VTube Studio isn't answering at {self.url}. Is it running, with "
                                   "\"Start API (allow plugins)\" switched on in its settings?")
                log.debug("VTube Studio: connect failed: %s", exc)
            except Exception:
                log.exception("VTube Studio: connection loop error")
                self.state, self.detail = "no_vts", "Something went wrong talking to VTube Studio (see the log)."
            if self._stop.is_set():
                break
            if self.state == "connected":            # it dropped after working: say so
                self.state, self.detail = "no_vts", "VTube Studio closed the connection. Trying again…"
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            wait = min(RETRY_MAX_SEC, wait * 2)
        self.state, self.detail = "off", ""

    async def _sign_in(self) -> bool:
        """APIState, then the saved token, then (only when allowed) the approval window. True = signed in."""
        st = await self.request("APIStateRequest")
        self.vts_version = str(st.get("vTubeStudioVersion") or "")
        token = (await self._load_token()) or ""
        if token:
            ok = await self._authenticate(token)
            if ok:
                return True
            await self._save_token("")           # revoked in VTS: forget it
        if not self._may_ask:
            self.state = "denied"
            self.detail = ("VTube Studio said no to Stream Core. Press \"Ask VTube Studio again\" on the "
                           "VTube Studio page, then Allow in VTube Studio.")
            return False
        self.state = "waiting"
        self.detail = "Waiting for you to press Allow in VTube Studio (a window opened there)."
        try:
            got = await self.request("AuthenticationTokenRequest", {
                "pluginName": PLUGIN_NAME, "pluginDeveloper": PLUGIN_DEVELOPER,
            }, timeout=APPROVAL_TIMEOUT_SEC)
        except VTSError as exc:
            if exc.error_id == ERR_TOKEN_DENIED:
                self._may_ask = False
                self.state = "denied"
                self.detail = ("You pressed Deny in VTube Studio. Press \"Ask VTube Studio again\" on the "
                               "VTube Studio page when you want to allow it.")
            elif exc.error_id == ERR_API_OFF:
                self.state = "no_vts"
                self.detail = "Switch on \"Start API (allow plugins)\" in VTube Studio's settings."
            else:
                self.state = "no_vts"
                self.detail = f"VTube Studio didn't approve Stream Core: {exc}"
            return False
        token = str(got.get("authenticationToken") or "")
        if not token:
            return False
        await self._save_token(token)
        return await self._authenticate(token)

    async def _authenticate(self, token: str) -> bool:
        got = await self.request("AuthenticationRequest", {
            "pluginName": PLUGIN_NAME, "pluginDeveloper": PLUGIN_DEVELOPER, "authenticationToken": token,
        })
        return bool(got.get("authenticated"))

    # ------------------------------------------------------------------ requests

    async def request(self, message_type: str, data: Optional[dict] = None,
                      timeout: float = REQUEST_TIMEOUT_SEC) -> dict:
        """Send one request and return VTS's ``data``; raises VTSError on an APIError, a timeout or
        no connection. Used by actions.py and plugin.py (lists for the dashboard page)."""
        ws = self._ws
        if ws is None:
            raise VTSError("not connected to VTube Studio")
        rid = uuid.uuid4().hex[:24]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        msg = {"apiName": API_NAME, "apiVersion": API_VERSION, "requestID": rid,
               "messageType": message_type, "data": data or {}}
        try:
            async with self._send_lock:
                await ws.send(json.dumps(msg))
            reply = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            raise VTSError(f"VTube Studio didn't answer {message_type}") from None
        except websockets.exceptions.WebSocketException as exc:
            raise VTSError(f"VTube Studio connection lost: {exc}") from None
        finally:
            self._pending.pop(rid, None)
        body = reply.get("data") if isinstance(reply.get("data"), dict) else {}
        if reply.get("messageType") == "APIError":
            raise VTSError(str(body.get("message") or "VTube Studio refused the request"),
                           int(body.get("errorID") if isinstance(body.get("errorID"), int) else -1))
        return body

    async def _read(self, ws) -> None:
        """Hand every answer to the request waiting for its requestID; events go to on_event."""
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                fut = self._pending.get(str(msg.get("requestID") or ""))
                if fut is not None and not fut.done():
                    fut.set_result(msg)
                elif str(msg.get("messageType") or "").endswith("Event") and self._on_event is not None:
                    try:
                        await self._on_event(str(msg["messageType"]), msg.get("data") or {})
                    except Exception:
                        log.exception("VTube Studio: event handler failed")
        except websockets.exceptions.ConnectionClosed:
            pass

    def _fail_pending(self, why: str) -> None:
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(VTSError(why))
        self._pending.clear()

    def snapshot(self) -> dict:
        """For the dashboard page and the Live card (routes.py GET /api/vtubestudio/status)."""
        return {"state": self.state, "detail": self.detail, "connected": self.connected,
                "url": self.url, "vts_version": self.vts_version, "at": time.time()}
