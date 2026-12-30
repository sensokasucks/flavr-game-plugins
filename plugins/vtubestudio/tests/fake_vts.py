"""
A pretend VTube Studio plugin API for the tests (and for trying the dashboard page without VTS).

It speaks the same JSON envelope as the real one (vts.py) for the requests the plugin sends, keeps
every request it got in ``requests`` (message type + data), and has one model with two hotkeys, two
expressions, two items, two models to switch to, ArtMeshes named like hair / eyes and one effect preset.
``deny = True`` makes it answer the approval request with Deny (error 50); ``pictures_granted`` is the
"load custom images" permission (``grant_on_ask`` = press Allow when asked); ``has_physics = False``
answers physics requests like a model without physics (error 701). ``send_event`` pushes a VTS event.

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
        self.pictures_granted = False
        self.grant_on_ask = True
        self.has_physics = True
        self.custom_files: dict[str, str] = {}      # our name -> generated name (like VTS's temp files)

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

    async def send_event(self, name: str, data: dict) -> None:
        """Push one event to every connection (ModelClickedEvent, TrackingStatusChangedEvent ...)."""
        for ws in list(self.clients):
            await ws.send(json.dumps({"apiName": "VTubeStudioPublicAPI", "apiVersion": "1.0", "timestamp": 0,
                                      "requestID": "event", "messageType": name, "data": data}))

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
            name = data.get("fileName")
            if data.get("customDataBase64"):
                if not self.pictures_granted:
                    return err(1100, "This request requires the LoadCustomImagesAsItems permission")
                self.custom_files[name] = "generated-" + str(len(self.custom_files) + 1) + "." + name.rsplit(".", 1)[-1]
                name = self.custom_files[name]
            elif name not in ("tomato.png", "heart.gif") and name not in self.custom_files.values():
                return err(756, "item file not found")
            self.items_loaded += 1
            return {"instanceID": f"inst{self.items_loaded}", "fileName": name}, "ItemLoadResponse"
        if kind == "PermissionRequest":
            if data.get("requestedPermission") == "LoadCustomImagesAsItems" and self.grant_on_ask:
                self.pictures_granted = True
            return {"grantSuccess": self.pictures_granted if data.get("requestedPermission") else False,
                    "requestedPermission": data.get("requestedPermission") or "",
                    "permissions": [{"name": "LoadCustomImagesAsItems", "granted": self.pictures_granted}]}, "PermissionResponse"
        if kind == "AvailableModelsRequest":
            return {"numberOfModels": 2, "availableModels": [{"modelID": "m1", "modelName": "Test Fox"},
                                                             {"modelID": "m2", "modelName": "Test Fox Winter"}]}, "AvailableModelsResponse"
        if kind == "ModelLoadRequest":
            return {"modelID": data.get("modelID")}, "ModelLoadResponse"
        if kind == "PostProcessingListRequest":
            return {"postProcessingSupported": True, "postProcessingActive": False, "presetIsActive": False,
                    "activePreset": "", "postProcessingPresets": ["Party"] if data.get("fillPostProcessingPresetsArray") else [],
                    "postProcessingEffects": [{"enumID": "Bloom", "configEntries": [
                        {"enumID": "Bloom_Strength", "type": "Float", "floatValue": 0.5, "floatDefault": 0.0},
                        {"enumID": "Bloom_MainIntensity", "type": "Float", "floatValue": 0.3, "floatDefault": 0.3}]}]
                    if data.get("fillPostProcessingEffectsArray") else []}, "PostProcessingListResponse"
        if kind == "SetCurrentModelPhysicsRequest":
            if not self.has_physics:
                return err(701, "The loaded model has no physics setup or an invalid physics file.")
            return {}, "SetCurrentModelPhysicsResponse"
        if kind == "ArtMeshListRequest":
            return {"modelLoaded": True, "artMeshNames": ["hair_front", "hair_back", "eye_l", "face"]}, "ArtMeshListResponse"
        if kind == "ColorTintRequest":
            m = data.get("artMeshMatcher") or {}
            names = ["hair_front", "hair_back", "eye_l", "face"]
            n = len(names) if m.get("tintAll") else sum(1 for a in names if any(w in a for w in m.get("nameContains") or []))
            return {"matchedArtMeshes": n}, "ColorTintResponse"
        if kind == "ItemMoveRequest":
            return {"movedItems": [{"itemInstanceID": i["itemInstanceID"], "success": True, "errorID": -1}
                                   for i in data.get("itemsToMove") or []]}, "ItemMoveResponse"
        if kind in ("ItemUnloadRequest", "ExpressionActivationRequest", "EventSubscriptionRequest", "ItemPinRequest",
                    "InjectParameterDataRequest", "ParameterCreationRequest", "PostProcessingUpdateRequest",
                    "ItemAnimationControlRequest"):
            return {}, kind.replace("Request", "Response")
        return err(7, "unknown request")


async def _main(port: int) -> None:
    fake = FakeVTS()
    await fake.start(port)
    print(f"Pretend VTube Studio API on ws://127.0.0.1:{fake.port}")
    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(_main(int(sys.argv[1]) if len(sys.argv) > 1 else 8001))
