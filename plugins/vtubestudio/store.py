"""
The VTube Studio plugin's own saved things, in its own SQLite file (Core's ``ctx.db``:
data/plugins/vtubestudio/vtubestudio.db), so removing the plugin never touches Stream Core's database.

  rules  one row per rule (rules.py clean_rule output as JSON), ``pos`` = order on the page
  kv     small values: "token" (VTube Studio's approval token, vts.py), "home" (the remembered
         model position for the "home" move, JSON)

Who calls this: plugin.py (load at start, save from routes.py). Rules are cleaned again when read,
so a row written by an older version of the plugin still comes out in today's shape.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from .rules import MAX_RULES, clean_rule

log = logging.getLogger("plugins.vtubestudio.store")


class Store:
    def __init__(self, db):
        self.db = db          # core.plugin_db.PluginDB

    async def setup(self) -> None:
        await self.db.script(
            "CREATE TABLE IF NOT EXISTS rules (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, data TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        )

    # ------------------------------------------------------------------ rules

    async def rules(self) -> list[dict]:
        """Every rule in page order; a row that no longer cleans is skipped (and logged)."""
        out = []
        for row in await self.db.fetchall("SELECT id, data FROM rules ORDER BY pos, id"):
            try:
                out.append(clean_rule(json.loads(row["data"]), row["id"]))
            except (ValueError, TypeError) as exc:
                log.warning("VTube Studio: skipped saved rule %s: %s", row["id"], exc)
        return out

    async def save_rule(self, rule: dict) -> None:
        """Insert or replace one cleaned rule; a new one goes to the end of the list."""
        row = await self.db.fetchone("SELECT pos FROM rules WHERE id = ?", (rule["id"],))
        if row is None:
            count = await self.db.fetchone("SELECT COUNT(*) AS n, COALESCE(MAX(pos), 0) AS top FROM rules")
            if int(count["n"]) >= MAX_RULES:
                raise ValueError(f"At most {MAX_RULES} rules")
            pos = int(count["top"]) + 1
        else:
            pos = int(row["pos"])
        await self.db.execute("INSERT OR REPLACE INTO rules (id, pos, data) VALUES (?, ?, ?)",
                              (rule["id"], pos, json.dumps(rule)))

    async def delete_rule(self, rule_id: str) -> bool:
        before = await self.db.fetchone("SELECT 1 AS x FROM rules WHERE id = ?", (rule_id,))
        await self.db.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        return before is not None

    async def reorder(self, ids: list[str]) -> None:
        """Put the rules in this order (ids not listed keep their place after these)."""
        for i, rid in enumerate(ids):
            await self.db.execute("UPDATE rules SET pos = ? WHERE id = ?", (i, str(rid)))

    # ------------------------------------------------------------------ small values

    async def get(self, key: str) -> str:
        row = await self.db.fetchone("SELECT value FROM kv WHERE key = ?", (key,))
        return str(row["value"]) if row else ""

    async def put(self, key: str, value: str) -> None:
        if value:
            await self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, value))
        else:
            await self.db.execute("DELETE FROM kv WHERE key = ?", (key,))

    async def home(self) -> Optional[dict]:
        raw = await self.get("home")
        try:
            pos = json.loads(raw) if raw else None
        except ValueError:
            return None
        if not isinstance(pos, dict):
            return None
        return {k: float(pos.get(k) or 0) for k in ("positionX", "positionY", "rotation", "size")}
