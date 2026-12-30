# VTube Studio (Stream Core plugin)

Your VTube Studio model reacts to **every** platform Stream Core listens to. VTube Studio's own built-in
link only knows Twitch; this goes through Stream Core, so a YouTube Super Chat, a Kick follow or a
`!boop` from any chat can move the model.

Each **rule** says what sets it off and what the model does:

| Sets it off | |
|---|---|
| A chat command | `!boop` from Twitch, YouTube or Kick (or only some of them). Can cost Stream Core points, can be for subs / mods only. |
| Words in chat | e.g. "good morning" anywhere in a message. |
| A stream alert | follows, subs, gifted subs, raids, bits, Super Chats, tips, KICKs, memberships ... with an optional smallest amount. The Alerts page's test buttons set them off too. |
| Only a button | a button on the Live controls page. |

| The model does (in order, up to 8 steps) | |
|---|---|
| Press a VTube Studio hotkey | any hotkey of the loaded model (animations, expressions, backgrounds ...) |
| Switch an expression on or off | for a few seconds, or until switched back |
| Move the model | shake, hop, spin, zoom, wobble, or back to a remembered position |
| Colour the model | for a few seconds |
| Throw or drop an item | an item from VTube Studio's Items folder: thrown at the model, or dropped somewhere for a while |
| Wait | between steps |

Each rule can rest after it ran (whole chat), post a chat line (`{name} booped the model!`) and get a
big button on the Live page.

## Setting up

1. Copy this folder into Stream Core's `fridge-stream-core\plugins\` and restart Core.
2. Settings → Plugins → **VTube Studio** → tick **Enabled** → **Save & apply** → restart Core.
3. In VTube Studio: settings (gear) → **VTube Studio Plugins** → switch on **Start API (allow plugins)**.
   Leave the port at 8001 (or type the same one on the Settings → Plugins card).
4. VTube Studio asks to allow **Stream Core** by **FlaVR**: press **Allow**. Only once.
5. Make rules on **Setup › Stream look › VTube Studio**.

If you pressed Deny, the page has an **Ask VTube Studio again** button.

## Files

`plugin.py` (start / stop, chat and alerts, points, running rules), `vts.py` (the VTube Studio connection and approval),
`rules.py` (what a rule may hold, matching), `actions.py` (what each step sends to VTube Studio), `store.py` (own database:
rules + approval token), `routes.py` + `pages/` (the page and the Live card), `tests/` (`fake_vts.py` is a pretend VTube
Studio: `python -m plugins.vtubestudio.tests.fake_vts 8001` from this repo with Stream Core on the path).
Contract: [checklists/vtubestudio.md](../../checklists/vtubestudio.md).

Needs Stream Core with plugin API 2; the Live page card needs a Core from 2026-12-29 or later (older ones just leave it out).
