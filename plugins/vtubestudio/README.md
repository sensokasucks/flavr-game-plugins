# VTube Studio (Stream Core plugin)

Your VTube Studio model reacts to **every** platform Stream Core listens to. VTube Studio's own built-in
link only knows Twitch; this goes through Stream Core, so a YouTube Super Chat, a Kick follow or a
`!boop` from any chat can move the model.

Each **rule** says what sets it off and what the model does:

| Sets it off | |
|---|---|
| A chat command | `!boop` from Twitch, YouTube or Kick (or only some of them). Can cost Stream Core points, can be for subs / mods only. |
| Words in chat | e.g. "good morning" anywhere in a message. |
| Emotes in chat | a chat line with at least N emotes (Twitch, 7TV, BTTV, FFZ, Kick, YouTube). The emotes themselves can be thrown. |
| A stream alert | follows, subs, gifted subs, raids, bits, Super Chats, tips, KICKs, memberships ... with an optional smallest amount. The Alerts page's test buttons set them off too. |
| A Stream Core reaction | 🍅, `!tomato`, roses ... (Commands & reactions). The rule plays instead of the automatic look (below). |
| A click on the model | left / right click on the model in VTube Studio. |
| Only a button | a button on the Live controls page. |

| The model does (in order, up to 8 steps) | |
|---|---|
| Press a VTube Studio hotkey | any hotkey of the loaded model (animations, expressions, backgrounds ...) |
| Switch an expression on or off | for a few seconds, or until switched back |
| Move the model | shake, hop, spin, zoom, wobble, or back to a remembered position |
| Make a face | flinch, headpat, boop, nod, shake head, surprised: a moment of head / eye movement over your own tracking |
| Colour the model or a part | for a few seconds; only parts whose names hold a word ("hair"), and with a command the colour the chatter typed (`!hair pink`). VTube Studio can only darken, so pale parts work best. |
| Throw, stick or drop a VTube Studio item | an item from VTube Studio's Items folder: thrown at the model, stuck on it (it moves with you), or dropped somewhere for a while |
| Throw an emote or picture | the chat line's emotes, the chatter's profile picture, one of your reaction pictures / Stored files, an emoji, or the reaction's own picture: thrown, stuck on, rained down to pile up, or dropped |
| Blow the hair (wind) | VTube Studio's physics wind for a few seconds (needs a model with physics) |
| Screen effect | white-out flash, glitch, random chaos or one of your VTube Studio effect presets, then everything goes back |
| Switch to another model | outfits / models in VTube Studio |
| Take stuck things off the model | e.g. on a click |
| Wait | between steps |

**Start from an idea** next to Add a rule fills in ready-made rules: emote bomb, `!throw` (your own picture),
`!hat` for subs, `!hair <colour>`, click for a headpat, a raid that blows your hair, a big cheer that flashes.

Each rule can rest after it ran (whole chat), post a chat line (`{name} booped the model!`) and get a
big button on the Live page.

## Also (More settings on the page)

- **Stream Core's reactions on the model**: always, only when nothing else can show them (no Stream Rooms,
  an effect the overlay can't draw), or off. A tomato is lobbed at you, splats, smears down and fades while you flinch, roses and confetti rain
  down and pile up, FLASHBANG whites the screen out, police lights flash red and blue. Same rules, points and
  cooldowns as under Commands & reactions.
- **When your face is gone**: after N seconds Stream Rooms' curtain closes (and an optional chat line goes to the
  chats that were active), and it opens again when VTube Studio finds your face.
- **Live numbers for your model**: custom VTube Studio inputs you can wire your model to:

  | Input | |
  |---|---|
  | StreamCoreViewers | viewers on all platforms together |
  | StreamCoreChatSpeed | chat lines per minute |
  | StreamCoreHype | Stream Core's power level, 0 to 15 |
  | StreamCoreHit | 1 when something hits the model, fading to 0 in 1.5 s |
  | StreamCoreAlert | 1 when an alert comes in, fading to 0 in 3 s |

- **Hair blows harder when chat is busy** (needs a model with physics).

## Pictures need a second Allow

Emotes, profile pictures, reaction pictures and emoji are not in VTube Studio's Items folder, so VTube Studio has
to allow "load custom images as items" once. Press **Allow pictures** on the page, then **Allow** in VTube Studio.
While that window is open VTube Studio refuses every item, which is why the plugin never opens it by itself.
VTube Studio forgets these pictures when it restarts; the plugin sends them again when needed.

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
`rules.py` (what a rule may hold, matching), `actions.py` (what each step sends to VTube Studio, reactions),
`pictures.py` (emotes / profile pictures / emoji made ready for VTube Studio), `live.py` (live numbers, hype wind,
face lost), `emoji/` (Twemoji pictures, CC-BY 4.0, see `emoji/LICENSE.md`), `store.py` (own database:
rules + approval token), `routes.py` + `pages/` (the page and the Live card), `tests/` (`fake_vts.py` is a pretend VTube
Studio: `python -m plugins.vtubestudio.tests.fake_vts 8001` from this repo with Stream Core on the path).
Contract: [checklists/vtubestudio.md](../../checklists/vtubestudio.md).

Needs Stream Core with plugin API 2; the Live page card needs a Core from 2026-12-29 or later, reactions on the model
and the face-lost curtain a Core from 2026-12-30 or later (older ones just leave them out).
