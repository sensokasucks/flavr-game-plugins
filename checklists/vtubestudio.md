# Checklist — VTube Studio

Home: `plugins/vtubestudio/` (plugin.py, vts.py, rules.py, actions.py, pictures.py, live.py, store.py, routes.py, pages/,
emoji/, tests/fake_vts.py).
Plugin rules: [plugins.md](https://github.com/sensokasucks/flavr-leftovers/blob/main/checklists/plugins.md) (in flavr-leftovers).
Dashboard rules: one Setup entry (Stream look › VTube Studio, plugin.json nav "Overlays"), one Live card that shows
only while VTube Studio is connected.

## Must keep

- [ ] Talks to VTube Studio's own plugin API on the streamer's PC (`vtubestudio.host` / `port`, default
      **127.0.0.1:8001**). The only other thing fetched: emote / profile pictures over https from
      `pictures.ALLOWED_HOSTS` (the hosts Core's adapters take them from) and Core's own `/media/`,
      `/reactions/images/`; never an address a chatter typed. `vtubestudio.enabled` default **false**.
- [ ] The "load custom images" permission (`LoadCustomImagesAsItems`) is only ever asked from the page's
      **Allow pictures** button (`/api/vtubestudio/allow-pictures`); at connect it is only read. VTS refuses every item
      while that window is open (seen on Sen's PC 2026-12-30).
- [ ] Splats are drawn here from the thrown picture (`pictures.splat_picture`, seeded by the picture so one copy per
      picture); an item from VTS's Items folder has no splat and is just thrown. Fades use `ItemAnimationControlRequest`
      opacity; the splat is always unloaded at the end.
- [ ] Pictures sent to VTS fit its rules (`pictures.prepare`: PNG / JPG / GIF, 64..2048 px, under 5 MB) and have names
      from `pictures.vts_name`.
- [ ] Reactions: `reactions` setting always / fallback / off; a reaction rule wins over the automatic look; the bus
      handler never waits for the model (Core's chat handling awaits it) and says True only when it will play.
      `ready` is false while VTS isn't connected or reactions are off.
- [ ] Face reactions use `InjectParameterDataRequest` mode **add** (other plugins and tracking keep working); screen
      effects put the streamer's post-processing back (preset, or every non-default value, and on / off).
- [ ] Face lost: the curtain opens again only if this plugin closed it. Live numbers / hype wind are off by default;
      hype wind rests after VTS says the model has no physics until another model loads.
- [ ] Approval: `vts.PLUGIN_NAME` "Stream Core" / `PLUGIN_DEVELOPER` "FlaVR" never change (VTS ties the token to them).
      The token lives in the plugin's own database (kv `token`), never in config.yaml. After **Deny** the plugin never
      opens VTS's approval window again on its own; only "Ask VTube Studio again" (`/api/vtubestudio/ask`) does.
- [ ] Rules are stored only as `rules.clean_rule` output; every value is from our lists (WHEN_TYPES, WHO, PLATFORMS,
      ALERT_KINDS, STEP_TYPES, MOVES, ITEM_PLACES, PICTURE_PLACES, PICTURE_SOURCES, FACES, EFFECTS, CLICK_BUTTONS) or
      short checked text. Step types match in rules.py, actions.py `run_step` and pages/vts.js STEP_LABELS.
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
- [ ] Round 2 on the PC: Allow pictures once; an emote line, `!throw` (profile picture), a stuck emoji, a rain; a
      Stream Core reaction (🍅) sticks and the model flinches; a click rule; face lost closes the curtain (with Stream
      Rooms running); live numbers show up as StreamCore... inputs in VTube Studio.
