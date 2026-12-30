"""VTube Studio plugin, round 2 (Sen 2026-12-30): pictures (emotes, profile pictures, emoji) thrown,
stuck and rained; Stream Core's reactions on the model; face reactions, screen effects, part tints,
model clicks, the face-lost curtain and live numbers. Runs against tests/fake_vts.py like
test_vtubestudio.py; nothing here goes on the internet (picture downloads are replaced).

    python -m pytest plugins/vtubestudio -q
"""

from __future__ import annotations

import asyncio
import io
import unittest

from core.models import ChatEvent, ChatUser, MetricsSnapshot, Platform

from plugins.vtubestudio import pictures as pics
from plugins.vtubestudio.rules import (clean_rule, clean_step, colour_from_words, line_emotes, rules_for_chat,
                                       rules_for_click, rules_for_reaction)
from plugins.vtubestudio.tests.test_vtubestudio import RunHarness


def png(w: int, h: int) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGBA", (w, h), (255, 0, 0, 255)).save(out, "PNG")
    return out.getvalue()


def emote_chat(text: str, emotes: list[dict], name: str = "fan", platform: Platform = Platform.TWITCH) -> ChatEvent:
    return ChatEvent(platform=platform, message=text, emotes=emotes,
                     user=ChatUser(platform=platform, id="u-" + name, username=name,
                                   profile_image_url="https://static-cdn.jtvnw.net/jtv_user_pictures/fan-300x300.png"))


KAPPA = {"name": "Kappa", "url": "https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0", "provider": "twitch"}
LUL = {"name": "LUL", "url": "https://cdn.betterttv.net/emote/abc/2x", "provider": "bttv"}


class Round2RuleTests(unittest.TestCase):
    def test_new_steps_are_checked(self):
        self.assertIsNone(clean_step({"do": "picture", "source": "picture", "url": "https://evil.example/x.png"}))
        self.assertIsNone(clean_step({"do": "picture", "source": "picture", "url": "/media/../config.yaml"}))
        ok = clean_step({"do": "picture", "source": "picture", "url": "/media/boot.png?v=12", "count": 99, "place": "rain"})
        self.assertEqual((ok["count"], ok["place"]), (20, "rain"))
        self.assertIsNone(clean_step({"do": "picture", "source": "emoji", "emoji": ""}))
        self.assertEqual(clean_step({"do": "picture", "source": "nonsense"})["source"], "emotes")
        self.assertEqual(clean_step({"do": "face", "face": "explode"})["face"], "flinch")
        self.assertIsNone(clean_step({"do": "effect", "effect": "preset"}))          # a preset needs its name
        self.assertEqual(clean_step({"do": "effect", "effect": "flash", "seconds": 999})["seconds"], 60)
        self.assertIsNone(clean_step({"do": "model", "model": "../../x"}))
        t = clean_step({"do": "tint", "color": "#112233", "parts": "Hair, eyes,<script>", "from_chat": 1})
        self.assertEqual((t["parts"], t["from_chat"]), (["hair", "eyes"], True))
        self.assertEqual(clean_step({"do": "item", "file": "a.png", "place": "stick"})["place"], "stick")

    def test_new_when_types(self):
        r = clean_rule({"when": {"type": "emotes", "min_emotes": 0, "cost": 5}, "steps": [{"do": "picture"}]})
        self.assertEqual(r["when"]["min_emotes"], 1)
        r = clean_rule({"when": {"type": "reaction", "reactions": ["Tomato", "bad id!"]}, "steps": [{"do": "face"}]})
        self.assertEqual(r["when"]["reactions"], ["tomato"])
        r = clean_rule({"when": {"type": "click", "button_click": "middle", "platforms": ["kick"]}, "steps": [{"do": "clear"}]})
        self.assertEqual(r["when"], {"type": "click", "button_click": "left"})
        self.assertEqual(rules_for_click([r], 0), [r])
        self.assertEqual(rules_for_click([r], 1), [])
        self.assertEqual(rules_for_reaction([r], "tomato"), [])

    def test_emote_lines_and_colours(self):
        e = emote_chat("Kappa LUL [emote:123:catJAM]", [KAPPA, LUL])
        self.assertEqual([x["name"] for x in line_emotes(e)], ["Kappa", "LUL", "catJAM"])
        rule2 = clean_rule({"when": {"type": "emotes", "min_emotes": 3}, "steps": [{"do": "picture"}]})
        self.assertEqual(rules_for_chat([rule2], e), [rule2])
        self.assertEqual(rules_for_chat([rule2], emote_chat("Kappa", [KAPPA])), [])
        self.assertEqual(colour_from_words("make it PINK please"), "#ff7ac8")
        self.assertEqual(colour_from_words("#00ff00"), "#00ff00")
        self.assertEqual(colour_from_words("nothing"), "")


class PictureTests(unittest.TestCase):
    def test_only_known_hosts(self):
        self.assertTrue(pics.allowed_url("https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0"))
        self.assertTrue(pics.allowed_url("https://yt3.ggpht.com/abc=s64"))
        self.assertTrue(pics.allowed_url("/media/boot.png"))
        for bad in ("http://static-cdn.jtvnw.net/x", "https://evil.com/x.png", "https://jtvnw.net.evil.com/x",
                    "https://user@static-cdn.jtvnw.net/x", "/media/../x", "file:///etc/passwd", "/config/x.png"):
            self.assertFalse(pics.allowed_url(bad), bad)

    def test_bigger_sizes(self):
        self.assertTrue(pics.bigger_emote_url(KAPPA["url"]).endswith("/3.0"))
        self.assertTrue(pics.bigger_emote_url(LUL["url"]).endswith("/3x"))
        self.assertEqual(pics.bigger_emote_url("https://cdn.7tv.app/emote/X/2x.webp"), "https://cdn.7tv.app/emote/X/4x.png")

    def test_prepare_fits_vts_rules(self):
        from PIL import Image
        data, kind = pics.prepare(png(28, 28))
        self.assertEqual(kind, "png")
        self.assertGreaterEqual(min(Image.open(io.BytesIO(data)).size), 64)
        big, _ = pics.prepare(png(3000, 100))
        self.assertLessEqual(max(Image.open(io.BytesIO(big)).size), 2048)
        out = io.BytesIO()
        Image.new("RGBA", (100, 100)).save(out, "WEBP")
        self.assertEqual(pics.prepare(out.getvalue())[1], "png")
        with self.assertRaises(ValueError):
            pics.prepare(b"<html>not a picture</html>")
        name = pics.vts_name(b"abc", "png")
        self.assertTrue(8 <= len(name) <= 32 and name.endswith(".png"))

    def test_emoji(self):
        self.assertIsNotNone(pics.emoji_file("🍅"))
        self.assertIsNotNone(pics.emoji_file("❤️"))          # variation selector dropped
        self.assertIsNone(pics.emoji_file("../x"))
        self.assertIn("🍅", pics.emoji_list())


class Round2RunTests(RunHarness):
    async def start(self):
        plugin = await super().start()
        fetched = []

        async def fake_fetch(url):
            fetched.append(url)
            return png(56 + len(fetched), 56)          # a different picture per address
        plugin.pictures._fetch = fake_fetch
        self.fetched = fetched
        return plugin

    async def test_pictures_wait_for_permission_then_emotes_fly(self):
        plugin = await self.start()
        self.assertFalse(plugin.pictures_ok)                       # read, never asked by itself
        self.assertEqual([d for d in self.fake.of_type("PermissionRequest") if d.get("requestedPermission")], [])
        await plugin.save_rule({"name": "Emote bomb", "when": {"type": "emotes", "min_emotes": 2},
                                "steps": [{"do": "picture", "source": "emotes", "place": "throw", "count": 2}]})
        await self.bus.publish_chat(emote_chat("Kappa LUL", [KAPPA, LUL]))
        await self.settle(plugin)
        self.assertIn("hasn't allowed pictures", plugin.last_fired[0]["problems"][0])
        self.assertTrue(await plugin.check_pictures(ask=True))     # the page's Allow pictures
        plugin._last_run.clear()
        await self.bus.publish_chat(emote_chat("Kappa LUL", [KAPPA, LUL], name="fan2"))
        await self.settle(plugin)
        loads = self.fake.of_type("ItemLoadRequest")
        self.assertEqual(len(loads), 2)
        self.assertTrue(all(x["customDataBase64"] for x in loads))
        self.assertTrue(self.fetched[0].startswith("https://static-cdn.jtvnw.net/"))
        # the same emote again: VTS's own name for it, no bytes sent twice
        plugin._last_run.clear()
        await self.bus.publish_chat(emote_chat("Kappa Kappa", [KAPPA, KAPPA], name="fan3"))
        await self.settle(plugin)
        again = self.fake.of_type("ItemLoadRequest")[2:]
        self.assertTrue(again and not again[0].get("customDataBase64"))
        self.assertTrue(again[0]["fileName"].startswith("generated-"))

    async def test_reactions_play_on_the_model(self):
        self.fake.pictures_granted = True
        plugin = await self.start()
        await self.wait_for(lambda: plugin.pictures_ok)
        self.assertTrue(self.bus.reaction_player_ready())
        tomato = {"id": "r-1", "reaction": "tomato", "label": "Tomato", "effect": "throw", "route": "overlay",
                  "params": {"object": "🍅", "impact": "splat", "stick_sec": 1}, "count": 1,
                  "from": {"platform": "kick", "id": "u1", "username": "fan", "display_name": "Fan"}}
        self.assertEqual(await self.bus.publish_reaction(tomato), 1)
        # a lob (two moves: up, then down onto the head), then its splat in place of it, smeared down + faded
        await self.wait_for(lambda: len(self.fake.of_type("ItemLoadRequest")) == 2, timeout=3)
        thrown, splat = self.fake.of_type("ItemLoadRequest")
        self.assertGreater(splat["size"], thrown["size"] * 0.5)
        self.assertNotEqual(thrown["customDataBase64"], splat["customDataBase64"])
        moves = self.fake.of_type("ItemMoveRequest")
        ys = [m["itemsToMove"][0]["positionY"] for m in moves]
        self.assertGreater(max(ys), ys[-1] + 0.2)                   # it went up before coming down: an arc
        last = moves[-1]["itemsToMove"][0]                           # the splat goes where it hit
        self.assertAlmostEqual(splat["positionX"], last["positionX"], places=6)
        self.assertAlmostEqual(splat["positionY"], last["positionY"], places=6)
        await self.wait_for(lambda: self.fake.of_type("ItemAnimationControlRequest"), timeout=3)
        anim = self.fake.of_type("ItemAnimationControlRequest")[0]
        self.assertEqual((anim["setAutoStopFrames"], anim["animationPlayState"]), (True, True))   # drips run once
        await self.wait_for(lambda: self.fake.of_type("InjectParameterDataRequest"), timeout=3)   # the flinch
        await self.wait_for(lambda: self.fake.of_type("ItemAnimationControlRequest"), timeout=3)  # fading
        await self.wait_for(lambda: any(0 <= a["opacity"] < 1 for a in self.fake.of_type("ItemAnimationControlRequest")), timeout=3)
        await self.wait_for(lambda: len(self.fake.of_type("ItemUnloadRequest")) >= 2, timeout=4)  # both gone again
        # "only when nothing else shows it": an overlay reaction is left alone, a "plugin" one plays
        self.cfg["vtubestudio"]["reactions"] = "fallback"
        self.assertEqual(await self.bus.publish_reaction({**tomato, "route": "overlay"}), 0)
        flash = {**tomato, "effect": "lights", "params": {"mode": "flash", "duration_sec": 0.5}, "route": "plugin"}
        self.assertEqual(await self.bus.publish_reaction(flash), 1)
        await self.wait_for(lambda: len(self.fake.of_type("PostProcessingUpdateRequest")) == 2, timeout=3)
        back = self.fake.of_type("PostProcessingUpdateRequest")[1]
        self.assertTrue(back["setAllOtherValuesToDefault"])
        self.assertIn({"configID": "Bloom_Strength", "configValue": "0.5"}, back["postProcessingValues"])
        # a reaction rule wins over the automatic look; "off" plays nothing else
        self.cfg["vtubestudio"]["reactions"] = "off"
        self.assertFalse(self.bus.reaction_player_ready())
        await plugin.save_rule({"name": "Rose hop", "when": {"type": "reaction", "reactions": ["rose"]},
                                "steps": [{"do": "move", "move": "hop"}]})
        self.assertEqual(await self.bus.publish_reaction({**tomato, "reaction": "rose"}), 1)
        self.assertEqual(await self.bus.publish_reaction(tomato), 0)

    async def test_click_face_lost_and_live_numbers(self):
        staged = []

        async def stage(action, value):
            staged.append(value)
            return True
        self.bus.stage = stage
        self.cfg["vtubestudio"].update({"brb_after_sec": 0.2, "brb_line": "brb!", "live_numbers": True, "hype_wind": True})
        self.fake.has_physics = False
        plugin = await self.start()
        await plugin.save_rule({"name": "Pat", "when": {"type": "click", "button_click": "left"},
                                "steps": [{"do": "face", "face": "headpat"}]})
        await self.fake.send_event("ModelClickedEvent", {"modelWasClicked": True, "mouseButtonID": 0})
        await self.wait_for(lambda: plugin.last_fired, timeout=3)
        self.assertEqual(plugin.last_fired[0]["by"], "model click")
        # chat on Kick seen, then the face goes: curtain closes and "brb!" goes to Kick
        await self.bus.publish_chat(emote_chat("hello", [], platform=Platform.KICK))
        await self.fake.send_event("TrackingStatusChangedEvent", {"faceFound": False})
        await self.wait_for(lambda: staged == ["close"], timeout=3)
        await self.wait_for(lambda: "brb!" in self.replies, timeout=2)
        await self.fake.send_event("TrackingStatusChangedEvent", {"faceFound": True})
        await self.wait_for(lambda: staged == ["close", "open"], timeout=2)
        # live numbers: parameters made, values sent; hype wind tried once, then rests (no physics)
        await plugin.on_metrics(MetricsSnapshot(viewers=42, cpm=30, power_level=9))
        await self.wait_for(lambda: len(self.fake.of_type("ParameterCreationRequest")) == 5, timeout=3)
        await self.wait_for(lambda: any({"id": "StreamCoreViewers", "value": 42.0} in d.get("parameterValues", [])
                                        for d in self.fake.of_type("InjectParameterDataRequest") if d.get("mode") == "set"),
                            timeout=3)
        await asyncio.sleep(0.7)
        self.assertEqual(len(self.fake.of_type("SetCurrentModelPhysicsRequest")), 1)

    async def test_part_tint_and_colour_from_chat(self):
        plugin = await self.start()
        await plugin.save_rule({"name": "Hair", "when": {"type": "command", "word": "hair"},
                                "steps": [{"do": "tint", "color": "#ff0000", "parts": "hair", "from_chat": True, "seconds": 0.3}]})
        await self.bus.publish_chat(ChatEvent(platform=Platform.TWITCH, message="!hair blue",
                                              user=ChatUser(platform=Platform.TWITCH, id="u1", username="fan")))
        await self.settle(plugin)
        t = self.fake.of_type("ColorTintRequest")[0]
        self.assertEqual(t["artMeshMatcher"], {"nameContains": ["hair"]})
        self.assertEqual((t["colorTint"]["colorR"], t["colorTint"]["colorB"]), (0x40, 0xff))
        problems = await plugin.actions.run([{"do": "tint", "color": "#ff0000", "parts": ["tail"], "seconds": 1}])
        self.assertIn("no part of the model", problems[0])

    async def test_routes_round2(self):
        from fastapi.testclient import TestClient

        from api.server import CoreState, create_app

        plugin = await self.start()
        state = CoreState()
        state.config = self.cfg
        state.games = self.mgr.games
        state.plugins = self.mgr
        client = TestClient(create_app(state), base_url="http://127.0.0.1:3850", client=("127.0.0.1", 50000))
        h = {"X-Admin-Token": "tok-vtubestudio-123456789"}
        st = client.get("/api/vtubestudio/status", headers=h).json()
        self.assertFalse(st["pictures_ok"])
        self.assertIn("🍅", st["choices"]["emoji"])
        self.assertEqual(st["lists"]["models"][1]["name"], "Test Fox Winter")
        self.assertEqual(st["settings"]["reactions"], "always")
        # (allow-pictures awaits VTS, which lives on this test's event loop, not the TestClient's:
        # check_pictures(ask=True) is tried directly in test_pictures_wait_for_permission_then_emotes_fly)
        self.assertIsNotNone(plugin.live)


if __name__ == "__main__":
    unittest.main()
