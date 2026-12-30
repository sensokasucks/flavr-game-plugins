/* VTube Studio Live card (card.html). Reads GET /api/vtubestudio/status every 3 s; shows the card
   (StreamCore.showCard) only while VTube Studio is connected, with one big button per rule that has
   "button" ticked (rules.py). A press runs the rule now (POST /api/vtubestudio/fire): no points,
   no cooldown, no chat line. Settings stay on the VTube Studio page ("Edit buttons" opens it:
   tab id plg-vtubestudio-main, from plugin.json "pages"). */
(() => {
  const $ = (id) => document.getElementById(id);
  const { api, escapeHtml: esc, showCard, go } = window.StreamCore;
  let shownKey = "";       // redraw the buttons only when the list changes (a press keeps its "Done")

  async function load() {
    let data;
    try {
      data = await api("/api/vtubestudio/status");
    } catch (_) {
      showCard(false);       // plugin off or no token: nothing to show
      return;
    }
    const on = data.state === "connected";
    showCard(on);
    if (!on) return;
    const rules = (data.rules || []).filter((r) => r.button && r.enabled);
    $("line").textContent = data.lists.model ? `Model: ${data.lists.model}` : "No model loaded in VTube Studio";
    const key = JSON.stringify(rules.map((r) => [r.id, r.name]));
    if (key === shownKey) return;
    shownKey = key;
    $("buttons").innerHTML = rules.map((r) => `<button type="button" data-id="${esc(r.id)}">${esc(r.name)}</button>`).join("") +
      `<button type="button" id="edit" class="vts-edit">${rules.length ? "Edit buttons" : "Add buttons…"}</button>`;
  }

  $("buttons").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.id === "edit") return go("plg-vtubestudio-main");
    const name = b.textContent;
    b.disabled = true;
    try {
      const r = await api("/api/vtubestudio/fire", { method: "POST", body: JSON.stringify({ id: b.dataset.id }) });
      b.textContent = r.problems && r.problems.length ? "Problem: see Stream events" : "Done";
    } catch (e) {
      b.textContent = String(e.message || e).slice(0, 60);
    }
    setTimeout(() => { b.textContent = name; b.disabled = false; }, 1500);
  });

  load();
  setInterval(load, 3000);
})();
