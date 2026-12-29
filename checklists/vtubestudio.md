# Checklist — VTube Studio

Home: `plugins/vtubestudio/` (plugin.py, vts.py, rules.py, actions.py, store.py, routes.py, pages/, tests/fake_vts.py).
Plugin rules: [plugins.md](https://github.com/sensokasucks/flavr-leftovers/blob/main/checklists/plugins.md) (in flavr-leftovers).
Dashboard rules: one Setup entry (Stream look › VTube Studio, plugin.json nav "Overlays"), one Live card that shows
only while VTube Studio is connected.

## Must keep

- [ ] Talks only to VTube Studio's own plugin API on the streamer's PC (`vtubestudio.host` / `port`, default
      **127.0.0.1:8001**). Nothing else is contacted. `vtubestudio.enabled` default **false**.
- [ ] Approval: `vts.PLUGIN_NAME` "Stream Core" / `PLUGIN_DEVELOPER` "FlaVR" never change (VTS ties the token to them).
      The token lives in the plugin's own database (kv `token`), never in config.yaml. After **Deny** the plugin never
      opens VTS's approval window again on its own; only "Ask VTube Studio again" (`/api/vtubestudio/ask`) does.
- [ ] Rules are stored only as `rules.clean_rule` output; every value is from our lists (WHEN_TYPES, WHO, PLATFORMS,
      ALERT_KINDS, STEP_TYPES, MOVES, ITEM_PLACES) or short checked text. Step types match in rules.py, actions.py
      `run_step` and pages/vts.js STEP_LABELS.
- [ ] Hidden (`avatars.hide`) and red-flagged chatters set nothing off. Core's own echoed replies (`from_core`) never do.
- [ ] Points: charged only when VTube Studio is connected and the rule isn't resting; a refused payment doesn't start
      the rest time. Buttons (page Try, Live card) cost nothing, skip the rest time and post no chat line.
- [ ] Rules never queue: more than `max_running` at once are skipped with a Stream events note.
- [ ] Moves always end where the model started (absolute move back); tints, timed expressions and items switch
      back by timer; items load with `unloadWhenPluginDisconnects`.
- [ ] Every route needs the admin token (`ctx.require_admin`). The Live card calls `StreamCore.showCard(false)` unless
      the state is "connected".
- [ ] No command group: `!commands` are the plugin's own rules read from chat, so they never show on Core's Commands page.

## After-change verify

- [ ] `python -m pytest plugins/vtubestudio -q` (runs against `tests/fake_vts.py`).
- [ ] On the PC with VTube Studio: Start API on, approve once, restart Core: no second approval window. Try a hotkey,
      an expression for 5 s, shake / hop / spin, a tint, a thrown item. Quit VTube Studio: the Live card goes away and
      comes back when it's running again.
