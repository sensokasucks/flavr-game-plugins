"""Minecraft's market maths: the dynamo follows a listed ticker, and the RF / chest planners."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]       # this repo's root (conftest.py adds Stream Core)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.minecraft.plugin import MinecraftIntegration, plan_chest_burns, plan_machine_rf
from plugins.stonks.tape import MarketTape

# The listings Minecraft asks Gamer Stonks for (plugin.json "market_books")
BOOKS = [{"book": "game:minecraft", **row} for row in
         json.loads((Path(__file__).resolve().parents[1] / "plugin.json").read_text())["market_books"]]


def test_stock_boost_uses_listed_minecraft_ticker():
    tape = MarketTape({}, books=BOOKS)
    mc = MinecraftIntegration({"minecraft": {"enabled": True, "market": {"dynamo_symbols": ["NOPE"]}}})
    mc.attach_market(tape)
    boost = mc.stock_boost()
    used = {row["symbol"] for row in boost["symbols"]}
    assert "MINECRAF" in used or "STEVE" in used
    assert boost["factor"] > 0


def test_stock_boost_follows_hot_price():
    tape = MarketTape({}, books=BOOKS)
    tape.apply_return("MINECRAF", 0.5, reason="test")
    mc = MinecraftIntegration({"minecraft": {"enabled": True}})
    mc.attach_market(tape)
    boost = mc.stock_boost()
    assert boost["factor"] > 1.0


def test_plan_machine_rf_off_below_threshold():
    assert plan_machine_rf(15, 0.4, off_below=0.5, max_rf=2400) == 0
    assert plan_machine_rf(0, 2.0, off_below=0.5, max_rf=2400) == 0
    assert plan_machine_rf(15, 1.0, off_below=0.5, lo=0.25, hi=3, max_rf=2400) == 2400
    assert plan_machine_rf(8, 1.0, off_below=0.5, max_rf=2400) == int(2400 * 8 / 15)


def test_plan_chest_storage_only_when_drain_zero():
    items = [{"slot": 0, "id": "minecraft:iron_ingot", "count": 16}]
    consume, work = plan_chest_burns(items, 0, {"minecraft:iron_ingot": 0.7}, 0.05)
    assert consume == []
    assert work == 0
    consume, work = plan_chest_burns(items, 15, {"minecraft:iron_ingot": 0.7}, 0.05)
    assert consume == [{"slot": 0, "count": 16}]
    assert work == 0.7 * 16


# ---------------------------------------------------------------- paying only for work the mod took
# Helper scan 2026-12-17: vault work was paid before the ack, so a failed ack paid it twice;
# chest items were paid for even when the burn orders never reached the mod.

import asyncio

import httpx


class _PayLog:
    """Stand-in for Core's points store: records each pay_dividend call."""

    def __init__(self):
        self.paid = []

    async def pay_dividend(self, symbol, points, reason):
        self.paid.append((symbol, points, reason))
        return {"holders": 1, "paid": [], "burned": 0, "total": points}


def _mod(status_for):
    """A MinecraftIntegration talking to a fake server mod.

    status_for: {path: HTTP status} for POSTs; GET /api/market and /api/devices answer below.
    Returns (plugin, store, posted) where posted lists the POST paths in order.
    """
    posted = []

    def handler(request):
        path = request.url.path
        if request.method == "GET" and path == "/api/market":
            return httpx.Response(200, json={"pendingRf": 5000, "pendingXp": 3})
        if request.method == "GET" and path == "/api/devices":
            return httpx.Response(200, json={"devices": [
                {"id": "c1", "kind": "chest", "drainRate": 15,
                 "items": [{"slot": 0, "id": "minecraft:iron_ingot", "count": 16}]}]})
        posted.append(path)
        return httpx.Response(status_for.get(path, 200), json={"ok": True})

    mc = MinecraftIntegration({"minecraft": {"enabled": True, "market": {"chest_item_values": {"minecraft:iron_ingot": 0.7}}}})
    mc._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"X-Fridge-Core": "1"})
    store = _PayLog()
    mc.attach_store(store)
    mc.attach_market(MarketTape({}, books=BOOKS))
    return mc, store, posted


def test_vault_pays_after_a_good_ack():
    mc, store, posted = _mod({})
    asyncio.run(mc._flush_vaults())
    assert posted == ["/api/market/ack"]
    assert [p[2] for p in store.paid] == ["mc-vault:rf", "mc-chest:xp"]


def test_vault_pays_nothing_when_the_ack_fails():
    mc, store, posted = _mod({"/api/market/ack": 500})
    asyncio.run(mc._flush_vaults())
    asyncio.run(mc._flush_vaults())       # next flush: still pending, still no double pay
    assert posted == ["/api/market/ack", "/api/market/ack"]
    assert store.paid == []


def test_chest_paid_only_when_the_burn_orders_arrive():
    mc, store, _ = _mod({"/api/devices/control": 503})
    asyncio.run(mc._drive_devices({"factor": 1.0}))
    assert store.paid == []
    mc, store, _ = _mod({})
    asyncio.run(mc._drive_devices({"factor": 1.0}))
    assert [p[2] for p in store.paid] == ["mc-chest:items"]
