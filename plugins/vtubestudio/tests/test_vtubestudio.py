"""VTube Studio plugin: rule cleaning and matching, and full runs against a pretend VTube Studio
(tests/fake_vts.py) through a real Stream Core plugin manager, event bus and points store.

The real VTube Studio can only be tried on a PC with it running (checklists/vtubestudio.md).

Needs a Stream Core checkout (see conftest.py). From this repo's folder:

    python -m pytest plugins/vtubestudio -q
"""

from __future__ import annotations

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path

from core import plugin_manifest
from core.alerts import build_alert
from core.config import DEFAULTS
from core.event_bus import EventBus
from plugins.vtubestudio.actions import ARC_STEPS
from core.models import ChatEvent, ChatUser, Platform
from core.plugins import PluginManager
from core.store import Store

from plugins.vtubestudio.rules import clean_rule, clean_step, rules_for_alert, rules_for_chat
from plugins.vtubestudio.tests.fake_vts import FakeVTS

TOKEN = "tok-vtubestudio-123456789"


def chat(text: str, name: str = "zackfan", platform: Platform = Platform.KICK, sub: bool = False,
         mod: bool = False) -> ChatEvent:
    return ChatEvent(platform=platform, message=text,
                     user=ChatUser(platform=platform, id="u-" + name, username=name, is_subscriber=sub, is_mod=mod))


def rule(**kw) -> dict:
    base = {"name": "Boop", "when": {"type": "command", "word": "boop"},
            "steps": [{"do": "hotkey", "hotkey": "hk-wave"}]}
    base.update(kw)
    return clean_rule(base)


# ---------------------------------------------------------------- pure rules

class RuleTests(unittest.TestCase):
    def test_clean_keeps_only_known_values(self):
        r = clean_rule({"name": "  Boop\x00 ", "when": {"type": "command", "word": "!BOOP", "who": "kings",
                                                       "cost": -5, "platforms": ["kick", "myspace"]},
                        "cooldown_sec": 99999, "steps": [{"do": "hotkey", "hotkey": "hk-wave"},
                                                         {"do": "explode"}, {"do": "tint", "color": "red"}]})
        self.assertEqual(r["name"], "Boop")
        self.assertEqual(r["when"], {"type": "command", "word": "boop", "who": "everyone", "cost": 0, "platforms": ["kick"]})
        self.assertEqual(r["cooldown_sec"], 3600)
        self.assertEqual([s["do"] for s in r["steps"]], ["hotkey"])     # unknown step and bad colour dropped
        self.assertRegex(r["id"], r"^r[0-9a-f]{8}$")

    def test_refuses_what_cannot_work(self):
        with self.assertRaisesRegex(ValueError, "word"):
            clean_rule({"when": {"type": "command", "word": "two words"}, "steps": [{"do": "move"}]})
        with self.assertRaisesRegex(ValueError, "at least one"):
            clean_rule({"when": {"type": "button"}, "steps": []})

    def test_steps(self):
        self.assertIsNone(clean_step({"do": "expression", "file": "smile.png"}))
        self.assertEqual(clean_step({"do": "expression", "file": "a.exp3.json", "seconds": 9999})["seconds"], 300)
        self.assertIsNone(clean_step({"do": "item", "file": "../secret.png"}))
        self.assertEqual(clean_step({"do": "move", "move": "teleport"})["move"], "shake")
        self.assertEqual(clean_step({"do": "tint", "color": "#FF0000"})["color"], "#ff0000")

    def test_chat_matching(self):
        boop = rule()
        subs = rule(name="Subs", when={"type": "command", "word": "hug", "who": "subs"})
        hi = rule(name="Hi", when={"type": "chat", "word": "good morning", "platforms": ["youtube"]})
        rules = [boop, subs, hi]
        self.assertEqual(rules_for_chat(rules, chat("!boop")), [boop])
        self.assertEqual(rules_for_chat(rules, chat("!Boop please")), [boop])
        self.assertEqual(rules_for_chat(rules, chat("!boops")), [])
        self.assertEqual(rules_for_chat(rules, chat("!hug")), [])
        self.assertEqual(rules_for_chat(rules, chat("!hug", sub=True)), [subs])
        self.assertEqual(rules_for_chat(rules, chat("!hug", mod=True)), [subs])
        self.assertEqual(rules_for_chat(rules, chat("Good morning chat!", platform=Platform.YOUTUBE)), [hi])
        self.assertEqual(rules_for_chat(rules, chat("good morning", platform=Platform.KICK)), [])     # YouTube only
        self.assertEqual(rules_for_chat(rules, chat("goodmorningchat", platform=Platform.YOUTUBE)), [])
        boop_off = dict(boop, enabled=False)
        self.assertEqual(rules_for_chat([boop_off], chat("!boop")), [])

    def test_alert_matching(self):
        follows = rule(name="F", when={"type": "alert", "kinds": ["follow"]})
        big = rule(name="Big", when={"type": "alert", "kinds": ["superchat", "bits"], "min_amount": 5})
        anything = rule(name="Any", when={"type": "alert"})
        rules = [follows, big, anything]
        self.assertEqual(rules_for_alert(rules, build_alert(kind="follow", platform="kick")), [follows, anything])
        self.assertEqual(rules_for_alert(rules, build_alert(kind="superchat", amount=2, platform="youtube")), [anything])
        self.assertEqual(rules_for_alert(rules, build_alert(kind="superchat", amount=10, platform="youtube")), [big, anything])
        self.assertEqual(rules_for_alert(rules, build_alert(kind="flag")), [])       # never on moderation notes


# ---------------------------------------------------------------- full runs

class RunHarness(unittest.IsolatedAsyncioTestCase):
    """A real Stream Core plugin manager, bus and store around the plugin, and a pretend VTS. No tests
    of its own: PluginRunTests here and test_round2.py build on it."""

    async def asyncSetUp(self):
        plugin_manifest.reset_cache()
        self.addCleanup(plugin_manifest.reset_cache)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "data").mkdir()
        self.fake = FakeVTS()
        port = await self.fake.start()
        self.cfg = copy.deepcopy(DEFAULTS)
        self.cfg["points"]["admin_token"] = TOKEN
        self.cfg["vtubestudio"].update({"enabled": True, "port": port})
        self.store = Store(self.root / "data" / "stream_core.db", {"enabled": True})
        self.bus = EventBus()
        self.replies: list[str] = []

        async def on_reply(r):
            self.replies.append(r.message)
        self.bus.on_reply(on_reply)
        self.mgr = PluginManager(get_config=lambda: self.cfg, games={}, store=self.store, bus=self.bus, root=self.root)
        self.mgr.load_all()

    async def asyncTearDown(self):
        await self.mgr.stop_all()
        await self.fake.close()

    async def start(self):
        await self.mgr.start_enabled()
        plugin = self.mgr.games["vtubestudio"]
        # signed in AND the after-connect reading of VTS's lists done (it runs after "connected")
        await self.wait_for(lambda: plugin.client.connected and plugin.lists.get("at"))
        return plugin

    @staticmethod
    async def wait_for(cond, timeout: float = 5.0):
        end = asyncio.get_running_loop().time() + timeout
        while not cond():
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("timed out")
            await asyncio.sleep(0.02)

    async def settle(self, plugin):
        """Wait until every running rule has finished."""
        await self.wait_for(lambda: all(t.done() for t in plugin._running_rules))


class PluginRunTests(RunHarness):
    def test_manifest_and_defaults(self):
        m = plugin_manifest.find("vtubestudio")
        self.assertEqual(m.error, "")
        self.assertEqual(m.category, "feature")
        self.assertFalse(DEFAULTS["vtubestudio"]["enabled"])
        self.assertEqual(DEFAULTS["vtubestudio"]["port"], 8001)
        for f in m.get("settings"):
            self.assertIn(f["key"], DEFAULTS["vtubestudio"], f["key"])
        # its Live card: Cores before "live_cards" ignore it, newer ones list it
        if hasattr(m, "live_cards"):
            self.assertEqual(m.live_cards[0]["file"], "pages/card.html")

    async def test_approval_once_then_token_reused(self):
        plugin = await self.start()
        self.assertEqual(self.fake.token_asks, 1)
        self.assertEqual(await plugin.store.get("token"), "fake-token-123")
        self.assertEqual(plugin.lists["model"], "Test Fox")
        self.assertEqual([h["name"] for h in plugin.lists["hotkeys"]], ["Wave", "Blush"])
        self.assertEqual([i["file"] for i in plugin.lists["items"]], ["tomato.png", "heart.gif"])
        # VTS quits and comes back: the saved token signs in, no new approval window
        plugin.client._wake.set()
        await self.fake.drop_clients()
        await self.wait_for(lambda: not plugin.client.connected)
        plugin.client._wake.set()
        await self.wait_for(lambda: plugin.client.connected)
        self.assertEqual(self.fake.token_asks, 1)
        self.assertEqual(len(self.fake.of_type("AuthenticationRequest")), 2)

    async def test_deny_is_not_asked_again_by_itself(self):
        self.fake.deny = True
        await self.mgr.start_enabled()
        plugin = self.mgr.games["vtubestudio"]
        await self.wait_for(lambda: plugin.client.state == "denied")
        plugin.client._wake.set()
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.token_asks, 1)
        self.assertIn("Ask VTube Studio again", plugin.client.detail)
        self.fake.deny = False
        plugin.client.ask_again()                       # the page's "Ask VTube Studio again"
        await self.wait_for(lambda: plugin.client.connected)
        self.assertEqual(self.fake.token_asks, 2)

    async def test_command_from_any_platform_with_points_cooldown_and_reply(self):
        plugin = await self.start()
        await plugin.save_rule({"name": "Boop", "when": {"type": "command", "word": "boop", "cost": 50},
                                "cooldown_sec": 60, "reply": "{name} booped the model!",
                                "steps": [{"do": "hotkey", "hotkey": "hk-wave"}, {"do": "move", "move": "hop"}]})
        # no points yet: refused, nothing sent to VTS
        await self.bus.publish_chat(chat("!boop", "broke", Platform.YOUTUBE))
        await self.settle(plugin)
        self.assertEqual(self.fake.of_type("HotkeyTriggerRequest"), [])
        self.assertIn("costs 50 points", self.replies[-1])
        # with points: runs, says its line, takes the points
        uid = await self.store.get_or_create_user("youtube", "u-rich", "rich", "Rich")
        await self.store.adjust_points(uid, 100, "test")
        await self.bus.publish_chat(chat("!boop", "rich", Platform.YOUTUBE))
        await self.settle(plugin)
        self.assertEqual(self.fake.of_type("HotkeyTriggerRequest"), [{"hotkeyID": "hk-wave"}])
        self.assertTrue(self.fake.of_type("MoveModelRequest"))
        self.assertEqual(self.fake.position["positionY"], -0.2)          # the hop came back down
        self.assertEqual(self.replies[-1], "rich booped the model!")
        # resting: a second !boop within the cooldown does nothing (and costs nothing)
        await self.bus.publish_chat(chat("!boop", "rich", Platform.YOUTUBE))
        await self.settle(plugin)
        self.assertEqual(len(self.fake.of_type("HotkeyTriggerRequest")), 1)

    async def test_alert_tint_expression_and_item(self):
        plugin = await self.start()
        await plugin.save_rule({"name": "Raid party", "when": {"type": "alert", "kinds": ["raid"]},
                                "steps": [{"do": "tint", "color": "#ff8800", "seconds": 0.5},
                                          {"do": "expression", "file": "blush.exp3.json", "seconds": 0.5},
                                          {"do": "item", "file": "tomato.png", "place": "random", "seconds": 0.5}]})
        await self.bus.publish_alert(build_alert(kind="raid", platform="kick", username="bigstreamer", viewers=40))
        await self.settle(plugin)
        tint = self.fake.of_type("ColorTintRequest")[0]["colorTint"]
        self.assertEqual((tint["colorR"], tint["colorG"], tint["colorB"]), (255, 136, 0))
        self.assertEqual(self.fake.of_type("ItemLoadRequest")[0]["fileName"], "tomato.png")
        # after the time is up: tint white again, expression off, item gone
        await self.wait_for(lambda: len(self.fake.of_type("ColorTintRequest")) == 2
                            and len(self.fake.of_type("ExpressionActivationRequest")) == 2
                            and self.fake.of_type("ItemUnloadRequest"), timeout=3)
        self.assertEqual(self.fake.of_type("ColorTintRequest")[1]["colorTint"]["colorR"], 255)
        self.assertFalse(self.fake.of_type("ExpressionActivationRequest")[1]["active"])
        self.assertEqual(self.fake.of_type("ItemUnloadRequest")[0]["instanceIDs"], ["inst1"])

    async def test_hidden_chatters_set_nothing_off(self):
        self.cfg["avatars"]["hide"] = ["kick:troll"]
        plugin = await self.start()
        await plugin.save_rule({"name": "Boop", "when": {"type": "command", "word": "boop"},
                                "steps": [{"do": "hotkey", "hotkey": "hk-wave"}]})
        await self.bus.publish_chat(chat("!boop", "troll"))
        await self.settle(plugin)
        self.assertEqual(self.fake.of_type("HotkeyTriggerRequest"), [])

    async def test_missing_hotkey_is_reported_and_later_steps_still_run(self):
        plugin = await self.start()
        r = await plugin.save_rule({"name": "Old", "when": {"type": "button"}, "button": True,
                                    "steps": [{"do": "hotkey", "hotkey": "gone"}, {"do": "move", "move": "shake"}]})
        problems = await plugin.try_rule(r)
        self.assertEqual(len(problems), 1)
        self.assertIn("not found", problems[0])
        self.assertTrue(self.fake.of_type("MoveModelRequest"))
        self.assertEqual(self.fake.position, {"positionX": 0.1, "positionY": -0.2, "rotation": 10.0, "size": -40.0})

    async def test_throw_flies_in_and_unloads(self):
        plugin = await self.start()
        await plugin.actions.run([{"do": "item", "file": "heart.gif", "place": "throw", "size": 0.3, "seconds": 4}])
        await self.wait_for(lambda: self.fake.of_type("ItemUnloadRequest"), timeout=4)
        moves = self.fake.of_type("ItemMoveRequest")
        self.assertEqual(len(moves), ARC_STEPS + 1)           # a lob of short moves, then falling off
        self.assertEqual(moves[-1]["itemsToMove"][0]["positionY"], -1.5)
        self.assertTrue(self.fake.of_type("ItemLoadRequest")[0]["unloadWhenPluginDisconnects"])

    async def test_routes(self):
        from fastapi.testclient import TestClient

        from api.server import CoreState, create_app

        plugin = await self.start()
        state = CoreState()
        state.config = self.cfg
        state.games = self.mgr.games
        state.plugins = self.mgr
        client = TestClient(create_app(state), base_url="http://127.0.0.1:3850", client=("127.0.0.1", 50000))
        h = {"X-Admin-Token": TOKEN}
        self.assertEqual(client.get("/api/vtubestudio/status").status_code, 401)
        st = client.get("/api/vtubestudio/status", headers=h).json()
        self.assertTrue(st["connected"])
        bad = client.post("/api/vtubestudio/rules", headers=h, json={"when": {"type": "command"}, "steps": []})
        self.assertEqual(bad.status_code, 400)
        ok = client.post("/api/vtubestudio/rules", headers=h,
                         json={"name": "Wave", "when": {"type": "button"}, "steps": [{"do": "hotkey", "hotkey": "hk-wave"}]})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(len(plugin.rules), 1)
        page = client.get("/plugin-pages/vtubestudio/card.html")
        self.assertEqual(page.status_code, 200)


if __name__ == "__main__":
    unittest.main()
