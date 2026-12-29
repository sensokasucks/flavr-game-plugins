/* VTube Studio page (pages/index.html): connection line, the rules list, the rule editor and the
   folded "More settings". API: ../routes.py (/api/vtubestudio/*) and Core's plugin settings route
   (PUT /api/admin/plugins/vtubestudio/settings) for the two settings.

   window.StreamCore (api, escapeHtml, resize) comes from the dashboard's plugin-page.js and sends
   the admin token. Refreshes every 4 s while the page is open, but never while the editor is open
   (it would throw away what is being typed).

   A rule here has the shape rules.py clean_rule keeps; the server cleans everything again, so this
   file only helps build it. Keep STEP_LABELS / MOVE_LABELS / PLACE_LABELS in step with rules.py
   STEP_TYPES / MOVES / ITEM_PLACES and actions.py. */
(() => {
  const $ = (id) => document.getElementById(id);
  const { api, escapeHtml: esc, resize } = window.StreamCore;

  const STEP_LABELS = {
    hotkey: "Press a VTube Studio hotkey",
    expression: "Switch an expression on or off",
    move: "Move the model",
    tint: "Colour the model",
    item: "Throw or drop an item",
    wait: "Wait",
  };
  const MOVE_LABELS = { shake: "Shake", hop: "Hop", spin: "Spin around", zoom: "Zoom in and back",
    wobble: "Wobble", home: "Go home (remembered position)" };
  const PLACE_LABELS = { throw: "Throw it at the model", random: "Drop it somewhere", top: "Along the top", center: "In the middle" };
  const WHEN_LABELS = { command: "A chat command", chat: "Words in chat", alert: "A stream alert", button: "Only a button (Live page)" };
  const WHO_LABELS = { everyone: "Everyone", subs: "Subscribers / members", mods: "Mods only" };
  const PLATFORMS = { twitch: "Twitch", youtube: "YouTube", kick: "Kick" };
  // Plain names for Stream Core's alert kinds (core/alerts.py KINDS labels)
  const KIND_LABELS = { follow: "Follow", subscribe: "Subscribe", resub: "Resub", gift: "Gifted sub", raid: "Raid",
    host: "Host", bits: "Bits / Cheer", superchat: "Super Chat", donation: "Tip / donation", supersticker: "Super Sticker",
    jewels: "Jewels", kicks: "KICKs", powerup: "Power-up", celebration: "Celebration", charity: "Charity",
    hypetrain: "Hype train", member: "New member", member_milestone: "Member milestone", member_gift: "Gifted membership" };

  let data = null;         // last GET /api/vtubestudio/status
  let draft = null;        // the rule being edited (null = editor closed)

  // ---------------------------------------------------------------- loading

  async function load() {
    if (draft) return;
    try {
      data = await api("/api/vtubestudio/status");
    } catch (e) {
      $("conn-text").textContent = String(e.message || e);
      $("conn-dot").className = "vts-dot bad";
      return;
    }
    renderConn();
    renderRules();
    renderRecent();
    resize();
  }

  function renderConn() {
    const s = data.state;
    $("conn-dot").className = "vts-dot " + (s === "connected" ? "ok" : s === "waiting" || s === "connecting" ? "wait" : "bad");
    let text = data.detail || "";
    if (s === "connected" && data.lists.model) text += ` · model: ${data.lists.model}`;
    $("conn-text").textContent = text;
    $("ask").hidden = s !== "denied";
    $("first-time").hidden = s === "connected";
    const l = data.lists;
    $("model-line").textContent = s === "connected"
      ? `${l.hotkeys.length} hotkeys, ${l.expressions.length} expressions, ${l.items.length} items in VTube Studio` : "";
  }

  // ---------------------------------------------------------------- summaries in plain words

  function whenText(r) {
    const w = r.when;
    const plats = (w.platforms || []).length ? " on " + w.platforms.map((p) => PLATFORMS[p] || p).join(", ") : "";
    let t;
    if (w.type === "command") t = `!${w.word}`;
    else if (w.type === "chat") t = `“${w.word}” in chat`;
    else if (w.type === "alert") {
      t = (w.kinds || []).length ? w.kinds.map((k) => KIND_LABELS[k] || k).join(", ") : "Any alert";
      if (w.min_amount) t += ` of ${w.min_amount} or more`;
    } else t = "Live page button";
    if (w.who && w.who !== "everyone") t += ` · ${WHO_LABELS[w.who].toLowerCase()}`;
    if (w.cost) t += ` · ${w.cost} points`;
    if (r.cooldown_sec) t += ` · rests ${r.cooldown_sec} s`;
    return t + plats;
  }

  function hotkeyName(id, label) {
    const h = ((data && data.lists.hotkeys) || []).find((x) => x.id === id);
    return h ? h.name || id : label || id;
  }

  function stepText(s) {
    if (s.do === "hotkey") return `hotkey ${hotkeyName(s.hotkey, s.label)}`;
    if (s.do === "expression") return `${s.on ? "" : "un-"}${s.file.replace(/\.exp3\.json$/i, "")}${s.seconds ? ` for ${s.seconds} s` : ""}`;
    if (s.do === "move") return (MOVE_LABELS[s.move] || s.move).toLowerCase();
    if (s.do === "tint") return `tint ${s.color} for ${s.seconds} s`;
    if (s.do === "item") return `${s.place === "throw" ? "throw" : "drop"} ${s.file}`;
    if (s.do === "wait") return `wait ${s.seconds} s`;
    return s.do;
  }

  // ---------------------------------------------------------------- rules list

  function renderRules() {
    const rules = data.rules || [];
    const live = data.state === "connected";
    if (!rules.length) {
      $("rules").innerHTML = `<p class="vts-empty">No rules yet. <strong>Add a rule</strong> to make the model react,
        for example <code>!boop</code> → press your Wave hotkey and shake.</p>`;
      return;
    }
    $("rules").innerHTML = rules.map((r, i) => `
      <div class="vts-rule${r.enabled ? "" : " off"}" data-id="${esc(r.id)}">
        <label class="vts-on" title="On / off"><input type="checkbox" data-act="toggle" ${r.enabled ? "checked" : ""} />
          <span class="sr-only">${esc(r.name)} on</span></label>
        <div class="vts-rule-main">
          <div class="vts-rule-name">${esc(r.name)}${r.button ? ' <span class="vts-tag">Live button</span>' : ""}</div>
          <div class="muted">${esc(whenText(r))} → ${esc(r.steps.map(stepText).join(", then "))}</div>
        </div>
        <div class="vts-rule-btns">
          <button type="button" data-act="up" ${i === 0 ? "disabled" : ""} title="Move up" aria-label="Move up">↑</button>
          <button type="button" data-act="try" ${live ? "" : 'disabled title="Connect VTube Studio first"'}>Try</button>
          <button type="button" data-act="edit">Edit</button>
        </div>
      </div>`).join("");
  }

  $("rules").addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-act]");
    const row = ev.target.closest(".vts-rule");
    if (!b || !row) return;
    const rule = data.rules.find((r) => r.id === row.dataset.id);
    if (!rule) return;
    const act = b.dataset.act;
    if (act === "edit") openEditor(rule);
    else if (act === "try") await tryRule(rule, b);
    else if (act === "up") {
      const ids = data.rules.map((r) => r.id);
      const i = ids.indexOf(rule.id);
      [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
      await api("/api/vtubestudio/rules/order", { method: "POST", body: JSON.stringify({ ids }) });
      load();
    }
  });

  $("rules").addEventListener("change", async (ev) => {
    const box = ev.target.closest('[data-act="toggle"]');
    const row = ev.target.closest(".vts-rule");
    if (!box || !row) return;
    const rule = data.rules.find((r) => r.id === row.dataset.id);
    try {
      await api("/api/vtubestudio/rules", { method: "POST", body: JSON.stringify({ ...rule, enabled: box.checked }) });
    } catch (e) { alertLine(String(e.message || e)); }
    load();
  });

  async function tryRule(rule, btn) {
    btn.disabled = true;
    try {
      const r = await api("/api/vtubestudio/fire", { method: "POST", body: JSON.stringify({ id: rule.id }) });
      btn.textContent = r.problems && r.problems.length ? "Problem" : "Done";
      if (r.problems && r.problems.length) alertLine(r.problems.join("; "));
    } catch (e) {
      btn.textContent = "Failed";
      alertLine(String(e.message || e));
    }
    setTimeout(() => { btn.textContent = "Try"; btn.disabled = false; }, 1500);
  }

  function alertLine(text) {
    $("conn-text").textContent = text;
    $("conn-dot").className = "vts-dot bad";
  }

  function renderRecent() {
    const rows = data.last_fired || [];
    $("recent").innerHTML = rows.length ? rows.map((f) => `<li><span class="muted">${new Date(f.at * 1000).toLocaleTimeString()}</span>
      ${esc(f.name)} <span class="muted">(${esc(f.by)})</span>${f.problems.length ? ` <span class="vts-bad">${esc(f.problems.join("; "))}</span>` : ""}</li>`).join("")
      : '<li class="muted">Nothing yet since Stream Core started.</li>';
  }

  // ---------------------------------------------------------------- the editor

  const blankRule = () => ({ id: "", name: "", enabled: true, button: false, cooldown_sec: 10, reply: "",
    when: { type: "command", word: "", who: "everyone", cost: 0, platforms: [], kinds: [], min_amount: 0 },
    steps: [{ do: "hotkey", hotkey: "", label: "" }] });

  function openEditor(rule) {
    draft = JSON.parse(JSON.stringify(rule || blankRule()));
    draft.when = { ...blankRule().when, ...draft.when };
    renderEditor();
    $("editor").hidden = false;
    $("add").hidden = true;
    $("editor").scrollIntoView({ block: "nearest" });
  }

  function closeEditor() {
    draft = null;
    $("editor").hidden = true;
    $("editor").innerHTML = "";
    $("add").hidden = false;
    load();
  }

  function options(list, value, labelOf) {
    return list.map((v) => `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(labelOf ? labelOf(v) : v)}</option>`).join("");
  }

  // A <select> of VTube Studio's own things; a saved value VTS doesn't have now stays, marked.
  function vtsSelect(field, list, value, emptyText) {
    const opts = list.map((x) => `<option value="${esc(x.value)}" ${x.value === value ? "selected" : ""}>${esc(x.label)}</option>`);
    if (value && !list.some((x) => x.value === value)) opts.unshift(`<option value="${esc(value)}" selected>${esc(value)} (not in this model)</option>`);
    if (!value) opts.unshift(`<option value="" selected>${esc(emptyText)}</option>`);
    return `<select data-f="${field}">${opts.join("")}</select>`;
  }

  function stepFields(s) {
    const L = data.lists;
    if (s.do === "hotkey") {
      return vtsSelect("hotkey", L.hotkeys.map((h) => ({ value: h.id, label: h.name || h.type })), s.hotkey,
        L.hotkeys.length ? "Pick a hotkey…" : "No hotkeys (connect VTube Studio)");
    }
    if (s.do === "expression") {
      return vtsSelect("file", L.expressions.map((e) => ({ value: e.file, label: e.name })), s.file,
        L.expressions.length ? "Pick an expression…" : "No expressions in this model") +
        `<select data-f="on">${options(["true", "false"], String(s.on !== false), (v) => (v === "true" ? "on" : "off"))}</select>
         <label>for <input type="number" data-f="seconds" min="0" max="300" step="1" value="${esc(s.seconds ?? 5)}" /> s</label>
         <span class="field-help">0 = leave it that way</span>`;
    }
    if (s.do === "move") return `<select data-f="move">${options(data.choices.moves, s.move || "shake", (v) => MOVE_LABELS[v] || v)}</select>`;
    if (s.do === "tint") {
      return `<input type="color" data-f="color" value="${esc(s.color || "#ff5a5a")}" aria-label="Colour" />
        <label>for <input type="number" data-f="seconds" min="0.5" max="300" step="0.5" value="${esc(s.seconds ?? 5)}" /> s</label>`;
    }
    if (s.do === "item") {
      return vtsSelect("file", L.items.map((i) => ({ value: i.file, label: i.file })), s.file,
        L.items.length ? "Pick an item…" : "No items (add some in VTube Studio's Items folder)") +
        `<select data-f="place">${options(data.choices.places, s.place || "throw", (v) => PLACE_LABELS[v] || v)}</select>
         <label>size <input type="number" data-f="size" min="0.05" max="1" step="0.05" value="${esc(s.size ?? 0.32)}" /></label>` +
        (s.place && s.place !== "throw" ? `<label>stays <input type="number" data-f="seconds" min="0.5" max="300" step="0.5" value="${esc(s.seconds ?? 4)}" /> s</label>` : "");
    }
    if (s.do === "wait") return `<label><input type="number" data-f="seconds" min="0.1" max="30" step="0.1" value="${esc(s.seconds ?? 1)}" /> s</label>`;
    return "";
  }

  function renderEditor() {
    const d = draft;
    const w = d.when;
    const chatty = w.type === "command" || w.type === "chat";
    const kinds = data.choices.alert_kinds;
    $("editor").innerHTML = `
      <h4>${d.id ? "Change rule" : "New rule"}</h4>
      <div class="vts-grid">
        <label>Name <input type="text" data-r="name" maxlength="60" value="${esc(d.name)}" placeholder="Boop" /></label>
        <label>Sets it off <select data-r="when.type">${options(Object.keys(WHEN_LABELS), w.type, (v) => WHEN_LABELS[v])}</select></label>
        ${w.type === "command" ? `<label>Command <span class="vts-bang">!<input type="text" data-r="when.word" maxlength="30" value="${esc(w.word || "")}" placeholder="boop" /></span></label>` : ""}
        ${w.type === "chat" ? `<label>Words <input type="text" data-r="when.word" maxlength="60" value="${esc(w.word || "")}" placeholder="good morning" /></label>` : ""}
        ${chatty ? `<label>Who <select data-r="when.who">${options(Object.keys(WHO_LABELS), w.who || "everyone", (v) => WHO_LABELS[v])}</select></label>
          <label>Points it costs <input type="number" data-r="when.cost" min="0" step="10" value="${esc(w.cost || 0)}" /></label>` : ""}
        ${w.type === "alert" ? `<label>Smallest amount <input type="number" data-r="when.min_amount" min="0" step="1" value="${esc(w.min_amount || 0)}" />
          <span class="field-help">0 = any. Bits, KICKs, or money in the alert's currency</span></label>` : ""}
        ${w.type !== "button" ? `<label>Rests after (s) <input type="number" data-r="cooldown_sec" min="0" max="3600" step="5" value="${esc(d.cooldown_sec || 0)}" /></label>` : ""}
      </div>
      ${w.type === "alert" ? `<fieldset class="vts-checks"><legend>Which alerts <span class="field-help">none ticked = any</span></legend>
        ${kinds.map((k) => `<label class="check"><input type="checkbox" data-kind="${esc(k)}" ${(w.kinds || []).includes(k) ? "checked" : ""} /> ${esc(KIND_LABELS[k] || k)}</label>`).join("")}</fieldset>` : ""}
      ${w.type !== "button" ? `<fieldset class="vts-checks"><legend>Platforms <span class="field-help">none ticked = all</span></legend>
        ${Object.keys(PLATFORMS).map((p) => `<label class="check"><input type="checkbox" data-plat="${p}" ${(w.platforms || []).includes(p) ? "checked" : ""} /> ${PLATFORMS[p]}</label>`).join("")}</fieldset>` : ""}

      <h4>The model does</h4>
      <ol class="vts-steps">
        ${d.steps.map((s, i) => `<li data-i="${i}">
          <select data-f="do" aria-label="Step ${i + 1}">${options(Object.keys(STEP_LABELS), s.do, (v) => STEP_LABELS[v])}</select>
          ${stepFields(s)}
          <span class="vts-spacer"></span>
          <button type="button" data-step="try" title="Try this step" ${data.state === "connected" ? "" : "disabled"}>▶</button>
          <button type="button" data-step="up" ${i === 0 ? "disabled" : ""} aria-label="Move step up">↑</button>
          <button type="button" data-step="del" ${d.steps.length < 2 ? "disabled" : ""} aria-label="Remove step">✕</button>
        </li>`).join("")}
      </ol>
      <button type="button" id="step-add" ${d.steps.length >= 8 ? "disabled" : ""}>Add a step</button>

      <div class="vts-grid">
        ${w.type !== "button" ? `<label class="wide">Chat line (optional) <input type="text" data-r="reply" maxlength="200" value="${esc(d.reply)}" placeholder="{name} booped the model!" />
          <span class="field-help">{name} = who set it off</span></label>` : ""}
        <label class="check"><input type="checkbox" data-r="button" ${d.button ? "checked" : ""} /> Show a button for it on the Live page</label>
      </div>
      <div class="form-row">
        <button type="submit" class="primary">Save rule</button>
        <button type="button" id="cancel">Cancel</button>
        ${d.id ? '<span class="vts-spacer"></span><button type="button" id="delete" class="danger">Delete rule</button>' : ""}
        <span class="muted" id="editor-status" role="status"></span>
      </div>`;
    resize();
  }

  // Typing updates the draft without redrawing (focus stays); a change of type redraws.
  function readField(el) {
    if (el.type === "checkbox") return el.checked;
    if (el.type === "number") return el.value === "" ? 0 : Number(el.value);
    return el.value;
  }

  $("editor").addEventListener("input", (ev) => {
    const el = ev.target;
    if (el.dataset.r) {
      const path = el.dataset.r.split(".");
      const holder = path.length === 2 ? draft[path[0]] : draft;
      holder[path[path.length - 1]] = readField(el);
      if (el.dataset.r === "when.type") renderEditor();
    } else if (el.dataset.kind) {
      const set = new Set(draft.when.kinds || []);
      el.checked ? set.add(el.dataset.kind) : set.delete(el.dataset.kind);
      draft.when.kinds = [...set];
    } else if (el.dataset.plat) {
      const set = new Set(draft.when.platforms || []);
      el.checked ? set.add(el.dataset.plat) : set.delete(el.dataset.plat);
      draft.when.platforms = [...set];
    } else if (el.dataset.f) {
      const li = el.closest("li[data-i]");
      const s = draft.steps[Number(li.dataset.i)];
      if (el.dataset.f === "do") {
        draft.steps[Number(li.dataset.i)] = { do: el.value };
        renderEditor();
        return;
      }
      s[el.dataset.f] = el.dataset.f === "on" ? el.value === "true" : readField(el);
      if (el.dataset.f === "hotkey") s.label = el.selectedOptions[0] ? el.selectedOptions[0].textContent : "";
      if (el.dataset.f === "place") renderEditor();
    }
  });

  $("editor").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.id === "cancel") return closeEditor();
    if (b.id === "step-add") {
      draft.steps.push({ do: "move", move: "shake" });
      return renderEditor();
    }
    if (b.id === "delete") {
      if (!confirm(`Delete the rule “${draft.name || "Rule"}”?`)) return;
      await api("/api/vtubestudio/rules/delete", { method: "POST", body: JSON.stringify({ id: draft.id }) });
      return closeEditor();
    }
    const li = b.closest("li[data-i]");
    if (!li) return;
    const i = Number(li.dataset.i);
    if (b.dataset.step === "del") { draft.steps.splice(i, 1); renderEditor(); }
    else if (b.dataset.step === "up" && i > 0) { [draft.steps[i - 1], draft.steps[i]] = [draft.steps[i], draft.steps[i - 1]]; renderEditor(); }
    else if (b.dataset.step === "try") {
      try {
        const r = await api("/api/vtubestudio/try-step", { method: "POST", body: JSON.stringify({ step: draft.steps[i] }) });
        $("editor-status").textContent = r.problems && r.problems.length ? r.problems.join("; ") : "Done";
      } catch (e) { $("editor-status").textContent = String(e.message || e); }
    }
  });

  $("editor").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/vtubestudio/rules", { method: "POST", body: JSON.stringify(draft) });
      closeEditor();
    } catch (e) {
      $("editor-status").textContent = String(e.message || e);
    }
  });

  $("add").addEventListener("click", () => openEditor(null));

  // ---------------------------------------------------------------- the rest

  $("ask").addEventListener("click", async () => {
    await api("/api/vtubestudio/ask", { method: "POST" });
    $("conn-text").textContent = "Asking… press Allow in VTube Studio.";
  });

  $("home").addEventListener("click", async () => {
    try {
      await api("/api/vtubestudio/home", { method: "POST" });
      $("home-status").textContent = "Remembered.";
    } catch (e) { $("home-status").textContent = String(e.message || e); }
  });

  $("refresh").addEventListener("click", async () => {
    $("refresh-status").textContent = "Reading…";
    try {
      await api("/api/vtubestudio/refresh", { method: "POST", body: JSON.stringify({ items: true }) });
      $("refresh-status").textContent = "Done.";
      load();
    } catch (e) { $("refresh-status").textContent = String(e.message || e); }
  });

  // "More settings": the two page fields of plugin.json, saved through Core (live, no restart)
  $("more").addEventListener("toggle", () => {
    if (!$("more").open || !data) return;
    $("set-announce").checked = !!data.settings.announce;
    $("set-max").value = data.settings.max_running;
    resize();
  });
  $("save-settings").addEventListener("click", async () => {
    try {
      await api("/api/admin/plugins/vtubestudio/settings", { method: "PUT", body: JSON.stringify({ values: {
        announce: $("set-announce").checked, max_running: $("set-max").value } }) });
      $("settings-status").textContent = "Saved";
      load();
    } catch (e) { $("settings-status").textContent = String(e.message || e); }
  });
  ["recent-box", "first-time"].forEach((id) => $(id).addEventListener("toggle", resize));

  load();
  setInterval(load, 4000);
})();
