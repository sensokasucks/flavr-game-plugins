"""
A pretend VTube Studio plugin API for the tests (and for trying the dashboard page without VTS).

It speaks the same JSON envelope as the real one (vts.py) for the requests the plugin sends, keeps
every request it got in ``requests`` (message type + data), and has one model with two hotkeys, two
expressions and two items. ``deny = True`` makes it answer the approval request with Deny (error 50).

Run on its own:  python -m plugins.vtubestudio.tests.fake_vts 8001   (from flavr-game-plugins, with
Stream Core on the path like conftest.py does), then point the plugin at 127.0.0.1:8001.
"""

from __future__ import annotations

import asyncio
import json
import sys

import websockets

TOKEN = "fake-token-123"


class FakeVTS:
    def __init__(self):
        self.requests: list[tuple[str, dict]] = []
        self.deny = False
        self.token_asks = 0
        self.position = {"positionX": 0.1, "positionY": -0.2, "rotation": 10.0, "size": -40.0}
        self.items_loaded = 0
        self.server = None
        self.port = 0
        self.clients: set = set()

    async def start(self, port: int = 0) -> int:
        self.server = await websockets.serve(self._handle, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def drop_clients(self) -> None:
        """Close every connection, like quitting VTube Studio."""
        for ws in list(self.clients):
            await ws.close()

    def of_type(self, kind: str) -> list[dict]:
        return [d for t, d in self.requests if t == kind]

    async def _handle(self, ws) -> None:
        self.clients.add(ws)
        authed = False
        try:
            async for raw in ws:
                msg = json.loads(raw)
                kind, data, rid = msg.get("messageType"), msg.get("data") or {}, msg.get("requestID")
                self.requests.append((kind, data))
                body, out_type = await self._answer(kind, data, authed)
                if kind == "AuthenticationRequest" and body.get("authenticated"):
                    authed = True
                await ws.send(json.dumps({"apiName": "VTubeStudioPublicAPI", "apiVersion": "1.0",
                                          "timestamp": 0, "requestID": rid, "messageType": out_type, "data": body}))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)

    async def _answer(self, kind: str, data: dict, authed: bool):
        def err(eid, text):
            return {"errorID": eid, "message": text}, "APIError"
        if kind == "APIStateRequest":
            return {"active": True, "vTubeStudioVersion": "1.99.0", "currentSessionAuthenticated": authed}, "APIStateResponse"
        if kind == "AuthenticationTokenRequest":
            self.token_asks += 1
            if self.deny:
                return err(50, "User has denied API access for your plugin.")
            return {"authenticationToken": TOKEN}, "AuthenticationTokenResponse"
        if kind == "AuthenticationRequest":
            ok = data.get("authenticationToken") == TOKEN and data.get("pluginName") == "Stream Core"
            return {"authenticated": ok, "reason": "ok" if ok else "bad token"}, "AuthenticationResponse"
        if not authed:
            return err(8, "needs authentication")
        if kind == "HotkeysInCurrentModelRequest":
            return {"modelLoaded": True, "modelName": "Test Fox", "modelID": "m1", "availableHotkeys": [
                {"name": "Wave", "type": "TriggerAnimation", "hotkeyID": "hk-wave", "file": "wave.motion3.json"},
                {"name": "Blush", "type": "ToggleExpression", "hotkeyID": "hk-blush", "file": "blush.exp3.json"}]}, \
                "HotkeysInCurrentModelResponse"
        if kind == "ExpressionStateRequest":
            return {"modelLoaded": True, "expressions": [
                {"name": "blush", "file": "blush.exp3.json", "active": False},
                {"name": "angry", "file": "angry.exp3.json", "active": False}]}, "ExpressionStateResponse"
        if kind == "ItemListRequest":
            return {"availableItemFiles": [{"fileName": "tomato.png", "type": "PNG"},
                                           {"fileName": "heart.gif", "type": "GIF"}]}, "ItemListResponse"
        if kind == "CurrentModelRequest":
            return {"modelLoaded": True, "modelName": "Test Fox", "modelPosition": dict(self.position)}, "CurrentModelResponse"
        if kind == "HotkeyTriggerRequest":
            if data.get("hotkeyID") not in ("hk-wave", "hk-blush", "Wave", "Blush"):
                return err(202, "Hotkey not found in model")
            return {"hotkeyID": data["hotkeyID"]}, "HotkeyTriggerResponse"
        if kind == "MoveModelRequest":
            for k in ("positionX", "positionY", "rotation", "size"):
                if k in data:
                    self.position[k] = data[k]
            return {}, "MoveModelResponse"
        if kind == "ItemLoadRequest":
            self.items_loaded += 1
            return {"instanceID": f"inst{self.items_loaded}", "fileName": data.get("fileName")}, "ItemLoadResponse"
        if kind == "ItemMoveRequest":
            return {"movedItems": [{"itemInstanceID": i["itemInstanceID"], "success": True, "errorID": -1}
                                   for i in data.get("itemsToMove") or []]}, "ItemMoveResponse"
        if kind in ("ItemUnloadRequest", "ColorTintRequest", "ExpressionActivationRequest", "EventSubscriptionRequest"):
            return {}, kind.replace("Request", "Response")
        return err(7, "unknown request")


async def _main(port: int) -> None:
    fake = FakeVTS()
    await fake.start(port)
    print(f"Pretend VTube Studio API on ws://127.0.0.1:{fake.port}")
    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(_main(int(sys.argv[1]) if len(sys.argv) > 1 else 8001))
