"use strict";

// ------------------------------------------------------------- helpers
const $ = (s, el = document) => el.querySelector(s);
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
const clone = (o) => (o == null ? o : JSON.parse(JSON.stringify(o)));

async function api(method, path, body, raw) {
  const opt = { method, headers: {} };
  if (raw) { opt.body = raw.body; Object.assign(opt.headers, raw.headers); }
  else if (body !== undefined) { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  if (S.deck && path.startsWith("/api/")) path += (path.includes("?") ? "&" : "?") + "deck=" + encodeURIComponent(S.deck);
  const r = await fetch(path, opt);
  const ct = r.headers.get("Content-Type") || "";
  const data = ct.includes("json") ? await r.json() : await r.blob();
  if (!r.ok) { const msg = data.error || r.statusText; toast(msg, "error"); throw new Error(msg); }
  return data;
}

function toast(text, kind = "info", action) {
  const el = h("div", { class: `toast ${kind}` }, text,
    action && h("button", { onclick: () => { action.fn(); el.remove(); } }, action.label));
  $("#toasts").append(el);
  setTimeout(() => el.remove(), action ? 6000 : 3500);
}

// --------------------------------------------------------------- state
const S = {
  st: null,          // /api/state
  sel: null,         // selected key index
  draft: null,       // editable copy of selected key
  tab: "look",
  ver: {},           // preview cache-busters per key
  clip: null,
  client: Math.random().toString(36).slice(2),
  renaming: false,
  deck: localStorage.getItem("deckd.deck") || "",   // id of the deck being edited
};
const page = () => S.st.config.pages.find((p) => p.id === S.st.page) || S.st.config.pages[0];
const keyCfg = (i) => page().keys[String(i)];
const face = (i) => ((S.st.faces || {})[S.st.page] || {})[String(i)];
const effective = (i) => { const c = keyCfg(i); const f = face(i); return c || f ? { ...(c || {}), ...(f || {}) } : null; };
const actionDef = (id) => S.st.actions.find((a) => a.id === id);
const bump = (i) => (S.ver[i] = (S.ver[i] || 0) + 1);
const previewUrl = (i) => `/api/preview?deck=${encodeURIComponent(S.deck)}&page=${encodeURIComponent(S.st.page)}&key=${i}&v=${S.ver[i] || 0}-${S.st.page}`;

const SWATCHES = ["#000000", "#0f172a", "#334155", "#2563eb", "#7c3aed", "#db2777", "#dc2626", "#ea580c",
  "#ca8a04", "#16a34a", "#0d9488", "#0891b2", "#ffffff"];
const GLYPHS = ["★", "☀", "☾", "♪", "♫", "⚡", "⚙", "✓", "✗", "✦", "←", "→", "↑", "↓", "↻", "⌂", "✉", "☎", "♥", "☕",
  "▶", "■", "●", "⏏", "⌘", "⚠", "☁", "☂", "✎", "⚑"];
const SHORT = { command: "sh", python: "py", http: "http", page: "→", volume: "vol", brightness: "☀" };

// ---------------------------------------------------------------- load
async function load() {
  S.st = await api("GET", "/api/state");
  if (S.st.deck !== S.deck) { S.deck = S.st.deck || ""; S.sel = null; S.draft = null; S.ver = {}; }
  if (S.deck) localStorage.setItem("deckd.deck", S.deck);
  renderAll();
}
function renderAll() {
  renderDecks(); renderStatus(); renderBrightness();
  if (!$("#drawer").hidden) renderSettings();
  if (!S.st.deck) { $("#pages").replaceChildren(); $("#deck").replaceChildren(); renderEditor(); return; }
  renderPages(); renderDeck(); renderEditor();
}
function switchDeck(id) {
  if (id === S.deck) return;
  S.deck = id; S.sel = null; S.draft = null; S.ver = {}; S.renaming = false;
  localStorage.setItem("deckd.deck", id);
  load();
}
function renderDecks() {
  const list = S.st.decks || [];
  $("#decks").replaceChildren(...(list.length > 1 || (list.length === 1 && !list[0].connected) ? list.map((d) => h("button", {
    class: "tab" + (d.id === S.deck ? " active" : "") + (d.sleeping || d.asleep ? " zz" : d.connected ? " on" : d.status.startsWith("no permission") ? " bad" : ""),
    title: `${d.modelName}${d.serial ? " · serial " + d.serial : ""} · ${d.connected ? (d.sleeping ? "asleep" : "connected") : d.status}`,
    onclick: () => switchDeck(d.id),
  }, d.name)) : []));
}

// -------------------------------------------------------------- header
function renderStatus() {
  const el = $("#status"), s = S.st.status || "";
  const name = S.st.name || "Deck";
  el.className = "pill " + (S.st.asleep ? "sleep" : s === "connected" ? "ok" : "bad");
  el.textContent = S.st.sleeping ? `${name} asleep` : S.st.asleep ? `${name} dimmed` : s === "connected" ? `${name} connected`
    : s.startsWith("no permission") ? "No device access" : s === "not found" ? "No deck found"
    : s === "not connected" || s === "disconnected" ? `${name} unplugged` : s || "offline";
  el.title = S.st.path ? `${S.st.path} · serial ${S.st.serial}` : "";
  const b = $("#banner");
  if (s.startsWith("no permission")) {
    b.hidden = false;
    b.innerHTML = `The deck is plugged in but deckd can't open it (${s.replace(/^no permission for /, "").replace(/ \(.*/, "")}).
      Install the udev rule: <code>sudo cp 99-deckd.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules && sudo udevadm trigger</code>`;
  } else if (s === "not found") {
    b.hidden = false; b.textContent = "No deck found. Plug one in. deckd picks up every supported deck automatically.";
  } else if (s === "not connected" || s === "disconnected") {
    b.hidden = false; b.textContent = `${S.st.name} isn't plugged in. You can still edit its pages; it picks them up when it's back.`;
  } else if (S.st.tested === false && s === "connected") {
    b.hidden = false; b.textContent = `Support for the ${S.st.modelName} is new and hasn't been tested on real hardware yet. If keys look rotated or presses land on the wrong key, report it.`;
  } else b.hidden = true;
}
function renderBrightness() {
  $("#brightness").value = S.st.brightness ?? S.st.config.brightness;
  $("#brightnessOut").textContent = $("#brightness").value;
}
const sendBrightness = debounce((v) => api("PUT", "/api/brightness", { value: +v }), 120);
$("#brightness").addEventListener("input", (e) => { $("#brightnessOut").textContent = e.target.value; sendBrightness(e.target.value); });

// --------------------------------------------------------------- pages
function renderPages() {
  const bar = $("#pages");
  bar.replaceChildren(...S.st.config.pages.map((p, i) => {
    if (S.renaming && p.id === S.st.page) {
      const inp = h("input", { class: "tab", value: p.name, style: "width:140px" });
      const done = async (ok) => {
        S.renaming = false;
        if (ok && inp.value.trim() && inp.value !== p.name) { p.name = inp.value.trim(); await api("PUT", `/api/pages/${p.id}`, { name: p.name }); }
        renderPages();
      };
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") done(true); if (e.key === "Escape") done(false); });
      inp.addEventListener("blur", () => done(true));
      setTimeout(() => { inp.focus(); inp.select(); });
      return inp;
    }
    return h("button", {
      class: "tab" + (p.id === S.st.page ? " active" : ""), title: i === 0 ? "Home page" : "",
      onclick: () => p.id !== S.st.page && api("POST", "/api/page", { page: p.id }),
      ondblclick: () => { S.renaming = true; renderPages(); },
    }, i === 0 ? "⌂ " : "", p.name);
  }));
}
$("#addPage").onclick = async () => {
  const r = await api("POST", "/api/pages", { name: `Page ${S.st.config.pages.length + 1}` });
  await load(); await api("POST", "/api/page", { page: r.id });
  S.renaming = true; renderPages();
};
$("#renamePage").onclick = () => { S.renaming = true; renderPages(); };
$("#dupPage").onclick = async () => {
  const r = await api("POST", "/api/pages", { name: page().name + " copy", copyFrom: page().id });
  await load(); api("POST", "/api/page", { page: r.id });
};
$("#delPage").onclick = async () => {
  if (S.st.config.pages.length <= 1) return toast("You need at least one page.", "error");
  if (!confirm(`Delete page "${page().name}" and all its keys?`)) return;
  await api("DELETE", `/api/pages/${page().id}`); load();
};

// ---------------------------------------------------------------- deck
function renderDeck() {
  const { rows, cols, side } = S.st.layout;
  const deck = $("#deck");
  deck.replaceChildren();
  const hasSide = side.length > 0;
  deck.classList.toggle("wide", cols > 6);
  deck.style.gridTemplateColumns = hasSide ? `repeat(${cols - 1}, var(--k)) 18px calc(var(--k) * .86)` : `repeat(${cols}, var(--k))`;
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
    const i = r * cols + c;
    if (hasSide && c === cols - 1) deck.append(h("div", { class: "gap" }));
    deck.append(keyEl(i, side.includes(i)));
  }
}
function keyEl(i, isSide) {
  const cfg = keyCfg(i), eff = effective(i);
  const fx = eff?.effect && eff.effect !== "none" ? ` fx-${eff.effect}` : "";
  const badges = [];
  const t = cfg?.action?.type;
  if (t && t !== "none") badges.push(SHORT[t] || "ext");
  if (cfg?.feedback?.enabled) badges.push("live");
  if ((eff?.icon || "").toLowerCase().endsWith(".gif")) badges.push("gif");
  const el = h("button", {
    class: `key${isSide ? " side" : ""}${cfg ? "" : " empty"}${S.sel === i ? " selected" : ""}${fx}`,
    draggable: true, "data-idx": i, title: cfg?.label || `Key ${i + 1}`,
    onclick: () => select(i),
    ondblclick: () => api("POST", "/api/press", { key: i, page: S.st.page }),
    ondragstart: (e) => { e.dataTransfer.setData("text/deck-key", String(i)); e.dataTransfer.effectAllowed = "copyMove"; },
    ondragover: (e) => { e.preventDefault(); el.classList.add("dragover"); },
    ondragleave: () => el.classList.remove("dragover"),
    ondrop: (e) => onDrop(e, i, el),
  },
    h("img", { src: previewUrl(i), alt: "" }),
    h("span", { class: "num" }, i + 1),
    badges.length ? h("span", { class: "badge" }, badges.map((b) => h("span", {}, b))) : null);
  return el;
}
function refreshKey(i) {
  const old = $(`.key[data-idx="${i}"]`);
  if (old) old.replaceWith(keyEl(i, S.st.layout.side.includes(i)));
}
async function onDrop(e, i, el) {
  e.preventDefault(); el.classList.remove("dragover");
  const file = e.dataTransfer.files?.[0];
  if (file) {
    const icon = await uploadIcon(file);
    const data = { bg: "#000000", ...(clone(keyCfg(i)) || {}), icon };
    await saveKey(i, data); select(i); return;
  }
  const from = e.dataTransfer.getData("text/deck-key");
  if (from === "" || +from === i) return;
  const copy = e.altKey || e.ctrlKey || e.metaKey;
  await api("POST", "/api/swap", { page: S.st.page, a: +from, b: i, copy });
  const k = page().keys, a = String(from), b = String(i);
  if (copy) k[b] = clone(k[a]);
  else { const ka = k[a], kb = k[b]; delete k[a]; delete k[b]; if (ka) k[b] = ka; if (kb) k[a] = kb; }
  const f = (S.st.faces || {})[S.st.page];
  if (f && !copy) { const fa = f[a], fb = f[b]; delete f[a]; delete f[b]; if (fa) f[b] = fa; if (fb) f[a] = fb; }
  bump(+from); bump(i);
  if (S.sel === +from && !copy) S.sel = i;
  renderDeck(); renderEditor();
}

// -------------------------------------------------------------- select
function select(i) {
  S.sel = i;
  S.draft = clone(keyCfg(i)) || { bg: "#000000", fg: "#ffffff", action: { type: "none" } };
  document.querySelectorAll(".key.selected").forEach((k) => k.classList.remove("selected"));
  $(`.key[data-idx="${i}"]`)?.classList.add("selected");
  renderEditor();
}

// -------------------------------------------------------------- saving
async function saveKey(i, data, pid = S.st.page) {
  await api("PUT", "/api/key", { page: pid, key: i, data, client: S.client });
  const pg = S.st.config.pages.find((p) => p.id === pid);
  if (data) pg.keys[String(i)] = clone(data); else delete pg.keys[String(i)];
  if (S.st.faces?.[pid]) delete S.st.faces[pid][String(i)];
  bump(i);
  if (pid === S.st.page) refreshKey(i);
}
const saveDraft = debounce(async () => {
  const i = S.sel, d = clone(S.draft);
  try {
    await saveKey(i, d);
    setSaveState("Saved", true);
  } catch { setSaveState("Not saved"); }
}, 350);
const refreshPreview = debounce(async () => {
  if (S.sel == null) return;
  const blob = await api("POST", "/api/preview", { key: S.sel, data: S.draft });
  const url = URL.createObjectURL(blob);
  const img = $("#edPreview");
  if (img) { const old = img.src; img.src = url; if (old.startsWith("blob:")) URL.revokeObjectURL(old); }
}, 90);
function changed(rerender = false) {
  setSaveState("Saving…");
  refreshPreview(); saveDraft();
  const pv = $("#edPreviewWrap");
  if (pv) pv.className = "ed-preview" + (S.draft.effect && S.draft.effect !== "none" ? ` fx-${S.draft.effect}` : "");
  if (rerender) renderEditor();
}
function setSaveState(t, ok) { const el = $("#saveState"); if (el) { el.textContent = t; el.className = "save-state" + (ok ? " saved" : ""); } }

// ------------------------------------------------------- form building
function field(def, obj, onChange) {
  const name = def.name;
  if (obj[name] === undefined && def.default !== undefined) obj[name] = def.default;
  const val = obj[name] ?? "";
  const set = (v) => { obj[name] = v; onChange(); };
  let input;
  switch (def.type) {
    case "textarea":
      input = h("textarea", { rows: def.rows || 3, placeholder: def.placeholder || "", value: val, oninput: (e) => set(e.target.value) });
      break;
    case "number":
      input = h("input", { type: "number", value: val, min: def.min, max: def.max, step: def.step || "any",
        placeholder: def.placeholder || "", oninput: (e) => set(e.target.value === "" ? "" : +e.target.value) });
      break;
    case "color":
      input = h("input", { type: "color", value: val || "#000000", oninput: (e) => set(e.target.value) });
      break;
    case "checkbox":
      return h("label", { class: "field check" },
        h("input", { type: "checkbox", checked: !!val, onchange: (e) => set(e.target.checked) }), h("span", {}, def.label));
    case "select": case "page": case "script": {
      let opts = def.options || [];
      if (def.type === "page") opts = [{ value: "__back", label: "← Previous page" }, { value: "__home", label: "⌂ Home page" },
        ...S.st.config.pages.map((p) => ({ value: p.id, label: p.name }))];
      if (def.type === "script") opts = [{ value: "", label: S.st.scripts.length ? "— choose —" : "(no scripts in scripts/)" },
        ...S.st.scripts.map((s) => ({ value: s, label: s }))];
      opts = opts.map((o) => (typeof o === "string" ? { value: o, label: o } : o));
      if (obj[name] === undefined && opts.length && def.type !== "script") obj[name] = opts[0].value;
      input = h("select", { onchange: (e) => set(e.target.value) },
        opts.map((o) => h("option", { value: o.value, selected: String(obj[name] ?? "") === String(o.value) }, o.label)));
      break;
    }
    default:
      input = h("input", { type: "text", value: val, placeholder: def.placeholder || "", oninput: (e) => set(e.target.value) });
  }
  return h("label", { class: "field" + (def.width === "narrow" ? " narrow" : "") }, h("span", {}, def.label || name), input);
}
function schemaFields(defs, obj, onChange) {
  const out = [];
  for (let n = 0; n < defs.length; n++) {
    const d = defs[n];
    if (d.width === "narrow" && defs[n + 1]) { out.push(h("div", { class: "row" }, field(d, obj, onChange), field(defs[++n], obj, onChange))); }
    else out.push(field(d, obj, onChange));
  }
  return out;
}
function chips(options, value, onPick) {
  return h("div", { class: "chips" }, options.map(([v, label]) =>
    h("button", { type: "button", class: "chip" + ((value || options[0][0]) === v ? " on" : ""), onclick: () => onPick(v) }, label)));
}
function actionSelect(value, onPick, filter = () => true) {
  const groups = {};
  for (const a of S.st.actions.filter(filter)) (groups[a.source === "built-in" ? "Built-in" : "Plugins"] ||= []).push(a);
  return h("label", { class: "field" }, h("span", {}, "Type"),
    h("select", { onchange: (e) => onPick(e.target.value) },
      Object.entries(groups).map(([g, list]) => h("optgroup", { label: g },
        list.map((a) => h("option", { value: a.id, selected: a.id === value }, a.name))))));
}

// --------------------------------------------------------------- editor
function renderEditor() {
  const ed = $("#editor");
  if (S.sel == null || !S.draft) {
    ed.replaceChildren(h("div", { class: "empty-state" }, h("div", { class: "empty-icon" }, "▦"),
      h("p", {}, "Select a key to design it."), h("p", { class: "muted" }, "Pressing a key on the deck selects it here too.")));
    return;
  }
  const d = S.draft, i = S.sel;
  const fxClass = d.effect && d.effect !== "none" ? ` fx-${d.effect}` : "";
  const head = h("div", { class: "ed-head" },
    h("div", { id: "edPreviewWrap", class: "ed-preview" + fxClass }, h("img", { id: "edPreview", src: previewUrl(i), alt: "preview" })),
    h("div", {},
      h("h2", {}, `Key ${i + 1}${S.st.layout.side.includes(i) ? " · side" : ""}`),
      h("div", { id: "saveState", class: "save-state" }, keyCfg(i) ? "Saved" : "Empty"),
      h("div", { class: "ed-actions" },
        h("button", { class: "btn primary", type: "button", onclick: () => api("POST", "/api/press", { key: i, page: S.st.page }) }, "▶ Run"),
        h("button", { class: "btn danger", type: "button", onclick: () => clearKey(i) }, "Clear"))));

  const live = d.feedback?.enabled;
  const tabs = h("div", { class: "seg" }, [["look", "Look"], ["fx", "Effects"], ["action", "Action"], ["live", "Live"]]
    .map(([id, label]) => h("button", { type: "button", class: S.tab === id ? "on" : "", onclick: () => { S.tab = id; renderEditor(); } },
      label, id === "live" && live ? h("span", { class: "dot" }) : null)));

  const body = { look: lookTab, fx: fxTab, action: actionTab, live: liveTab }[S.tab](d);
  ed.replaceChildren(head, tabs, ...body);
  refreshPreview();
}

function lookTab(d) {
  const on = () => changed();
  return [
    field({ name: "label", label: "Label", placeholder: "e.g. Mute mic" }, d, on),
    field({ name: "glyph", label: "Glyph (big symbol, emoji-free text)", placeholder: "★  or  OBS  or  12:00" }, d, on),
    h("div", { class: "glyphs" }, GLYPHS.map((g) => h("button", { type: "button", onclick: () => { d.glyph = g; changed(true); } }, g))),
    h("div", { class: "row" },
      field({ name: "fg", label: "Text colour", type: "color", default: "#ffffff" }, d, on),
      field({ name: "bg", label: "Background", type: "color", default: "#000000" }, d, on)),
    h("div", { class: "swatches" }, SWATCHES.map((c) => h("button", { type: "button", style: `background:${c}`, title: c,
      onclick: () => { d.bg = c; changed(true); } }))),
    h("div", { class: "row" },
      field({ name: "gradient", label: "Gradient", type: "select", options: [
        { value: "none", label: "None" }, { value: "vertical", label: "Vertical" }, { value: "horizontal", label: "Horizontal" },
        { value: "diagonal", label: "Diagonal" }, { value: "radial", label: "Radial" }] }, d, () => changed(true)),
      d.gradient && d.gradient !== "none" ? field({ name: "bg2", label: "Second colour", type: "color", default: "#000000" }, d, on) : h("span")),
    h("div", { class: "row" },
      field({ name: "labelPos", label: "Label position", type: "select", options: [
        { value: "bottom", label: "Bottom" }, { value: "top", label: "Top" }, { value: "center", label: "Centre" }] }, d, on),
      field({ name: "labelSize", label: "Label size %", type: "number", default: 15, min: 8, max: 40, step: 1 }, d, on)),
    h("div", { class: "row" },
      field({ name: "border", label: "Border colour", type: "color", default: "#ffffff" }, d, on),
      field({ name: "borderWidth", label: "Border width", type: "number", default: 0, min: 0, max: 12, step: 1 }, d, on)),
    field({ name: "textShadow", label: "Outline text (readable on images)", type: "checkbox" }, d, on),
    h("div", { class: "section-title" }, "Icon"),
    iconPicker(d),
  ];
}

function iconPicker(d) {
  const grid = h("div", { class: "icons" },
    h("button", { type: "button", class: "ic" + (!d.icon ? " on" : ""), onclick: () => { d.icon = ""; changed(true); } }, "none"),
    S.st.icons.map((name) => h("div", { class: "ic" + (d.icon === name ? " on" : ""), title: name, onclick: () => { d.icon = name; changed(true); } },
      h("img", { src: `/icons/${encodeURIComponent(name)}`, loading: "lazy" }),
      h("button", { class: "x", type: "button", title: "Delete icon", onclick: async (e) => {
        e.stopPropagation();
        if (!confirm(`Delete icon ${name}?`)) return;
        await api("DELETE", `/api/icons/${encodeURIComponent(name)}`);
        S.st.icons = S.st.icons.filter((n) => n !== name);
        if (d.icon === name) { d.icon = ""; changed(); }
        renderEditor();
      } }, "✕"))));
  const file = h("input", { type: "file", accept: "image/*", hidden: true, onchange: async (e) => {
    const f = e.target.files[0]; if (!f) return;
    d.icon = await uploadIcon(f); changed(true);
  } });
  return h("div", {}, grid, h("label", { class: "upload" }, "⬆ Upload image or animated GIF…", file),
    h("p", { class: "muted" }, "Tip: drag an image file straight onto any key."));
}
async function uploadIcon(file) {
  const r = await api("POST", "/api/icons", null, { body: file, headers: { "X-Filename": file.name } });
  S.st.icons = [...new Set([...S.st.icons, r.icon])].sort();
  toast(`Uploaded ${file.name}`);
  return r.icon;
}

function fxTab(d) {
  return [
    h("div", { class: "section-title" }, "Idle effect"),
    chips([["none", "None"], ["pulse", "Pulse"], ["breathe", "Breathe"], ["blink", "Blink"], ["rainbow", "Rainbow border"]],
      d.effect, (v) => { d.effect = v; changed(true); }),
    h("p", { class: "help" }, "Runs continuously on the deck. Scripts can switch it too, e.g. print ",
      h("code", {}, '{"effect": "blink"}'), " for an alert."),
    h("div", { class: "section-title" }, "Press effect"),
    chips([["dim", "Dim"], ["shrink", "Shrink"], ["invert", "Invert"], ["flash", "Flash white"], ["none", "None"]],
      d.pressEffect, (v) => { d.pressEffect = v; changed(true); }),
    h("div", { class: "section-title" }, "Result flash"),
    chips([["errors", "Red on failure"], ["all", "Green / red"], ["none", "Off"]],
      d.resultEffect, (v) => { d.resultEffect = v; changed(true); }),
    h("p", { class: "help" }, "Animated GIF icons play on the deck automatically. Page transitions and the screensaver are under ⚙ Settings."),
  ];
}

function actionTab(d) {
  d.action ||= { type: "none" };
  const a = d.action, def = actionDef(a.type) || { fields: [] };
  return [
    actionSelect(a.type, (v) => { d.action = { type: v }; changed(true); }),
    def.help && h("p", { class: "help" }, def.help),
    def.source && def.source !== "built-in" && h("p", { class: "muted" }, `From ${def.source}`),
    ...schemaFields(def.fields || [], a, () => changed()),
  ];
}

const LIVE_EXCLUDE = new Set(["none", "page", "volume", "brightness"]);
function liveTab(d) {
  d.feedback ||= { enabled: false, interval: 5, type: "python" };
  const fb = d.feedback, def = actionDef(fb.type) || { fields: [] };
  const fields = (def.fields || []).filter((f) => f.name !== "faceFromResponse");
  return [
    h("p", { class: "help" }, "A live key runs a source on a timer and updates its own face from the result. Print or return a JSON object such as ",
      h("code", {}, '{"label": "21°C", "bg": "#b91c1c", "effect": "pulse"}'), "."),
    h("div", { class: "row" },
      field({ name: "enabled", label: "Enabled", type: "checkbox" }, fb, () => changed(true)),
      field({ name: "interval", label: "Every (seconds)", type: "number", default: 5, min: 0.5, step: 0.5 }, fb, () => changed())),
    actionSelect(fb.type, (v) => { d.feedback = { enabled: fb.enabled, interval: fb.interval, type: v }; changed(true); },
      (x) => !LIVE_EXCLUDE.has(x.id)),
    ...schemaFields(fields, fb, () => changed()),
    face(S.sel) && h("div", {},
      h("div", { class: "section-title" }, "Current live face"),
      h("pre", { class: "api" }, JSON.stringify(face(S.sel), null, 1)),
      h("button", { class: "btn", type: "button", onclick: () => api("POST", "/api/face", { key: S.sel, face: null }) }, "Reset live face")),
  ];
}

async function clearKey(i) {
  const before = clone(keyCfg(i));
  if (!before) return;
  await saveKey(i, null);
  if (S.sel === i) select(i);
  toast(`Key ${i + 1} cleared`, "info", { label: "Undo", fn: async () => { await saveKey(i, before); if (S.sel === i) select(i); } });
}

// ------------------------------------------------------------ settings
$("#settingsBtn").onclick = () => { $("#drawer").hidden = false; renderSettings(); };
$("#closeDrawer").onclick = () => ($("#drawer").hidden = true);
$("#drawer").addEventListener("click", (e) => { if (e.target.id === "drawer") $("#drawer").hidden = true; });

function renderSettings() {
  const c = S.st.config;
  const ss = c.screensaver ||= {};
  const putSS = debounce(() => api("PUT", "/api/settings", { screensaver: ss }), 300);
  const sl = c.sleep ||= {};
  const putSL = debounce(() => api("PUT", "/api/settings", { sleep: sl }), 300);
  const origin = location.origin;
  $("#settings").replaceChildren(
    h("div", { class: "card" }, h("h3", {}, "Decks"),
      (S.st.decks || []).length ? (S.st.decks || []).map((d) => {
        const inp = h("input", { type: "text", value: d.name, title: `${d.modelName}${d.serial ? " · serial " + d.serial : ""}` });
        inp.addEventListener("change", async () => {
          if (!inp.value.trim()) return;
          await fetch(`/api/deck?deck=${encodeURIComponent(d.id)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: inp.value.trim() }) });
        });
        return h("div", { class: "deck-row" }, inp,
          h("span", { class: "muted" }, d.connected ? (d.sleeping ? "asleep" : "connected") : "unplugged"),
          !d.connected && h("button", { class: "btn danger", type: "button", onclick: async () => {
            if (!confirm(`Forget ${d.name}? Its pages and keys are deleted.`)) return;
            const r = await fetch(`/api/deck?deck=${encodeURIComponent(d.id)}`, { method: "DELETE" });
            if (!r.ok) return toast((await r.json()).error, "error");
            if (d.id === S.deck) switchDeck("");
          } }, "Forget"));
      }) : h("p", { class: "muted" }, "None yet. Plug one in."),
      h("p", { class: "muted" }, "Every connected deck runs at once, each with its own pages, brightness and sleep timer. The settings below apply to all of them.")),
    h("div", { class: "card" }, h("h3", {}, "Page transition"),
      chips([["none", "None"], ["wipe", "Wipe"], ["cascade", "Cascade"], ["center", "From centre"], ["rows", "Rows"]],
        c.transition, async (v) => { c.transition = v; await api("PUT", "/api/settings", { transition: v }); renderSettings(); })),
    h("div", { class: "card" }, h("h3", {}, "Screensaver"),
      field({ name: "enabled", label: "Dim the deck when idle", type: "checkbox" }, ss, putSS),
      h("div", { class: "row" },
        field({ name: "minutes", label: "After (minutes)", type: "number", default: 10, min: 1, step: 1 }, ss, putSS),
        field({ name: "mode", label: "Mode", type: "select", options: [{ value: "dim", label: "Dim" }, { value: "off", label: "Screen off" }] }, ss, putSS)),
      field({ name: "level", label: "Dim level %", type: "number", default: 5, min: 0, max: 50, step: 1 }, ss, putSS),
      h("p", { class: "muted" }, "Any key press wakes the deck. That first press is not passed to the key.")),
    h("div", { class: "card" }, h("h3", {}, "Sleep"),
      field({ name: "enabled", label: "Turn the deck off when untouched", type: "checkbox", default: true }, sl, putSL),
      field({ name: "minutes", label: "After (minutes)", type: "number", default: 60, min: 1, step: 1 }, sl, putSL),
      h("p", { class: "muted" }, "Screen goes black, and animations and live keys pause until the next press. That press only wakes the deck.")),
    h("div", { class: "card" }, h("h3", {}, "Action types & plugins"),
      h("ul", { class: "list" }, S.st.actions.map((a) => h("li", {}, h("span", {}, a.name), h("span", { class: "muted" }, a.source)))),
      h("p", { class: "muted" }, "Add a ", h("code", {}, "plugins/*.py"), " file defining ", h("code", {}, "ACTION"), " and ",
        h("code", {}, "run(params, ctx)"), " to add a new action type. Its form appears here automatically."),
      h("button", { class: "btn", type: "button", onclick: async () => { await api("POST", "/api/plugins/reload"); await load(); toast("Plugins reloaded"); } }, "↻ Reload plugins & scripts")),
    h("div", { class: "card" }, h("h3", {}, "Python scripts"),
      S.st.scripts.length ? h("ul", { class: "list" }, S.st.scripts.map((s) => h("li", {}, h("code", {}, s)))) : h("p", { class: "muted" }, "None yet."),
      h("p", { class: "muted" }, "Put scripts in ", h("code", {}, "scripts/"), ". They receive ", h("code", {}, "DECKD_KEY"), ", ",
        h("code", {}, "DECKD_PAGE"), ", ", h("code", {}, "DECKD_DECK"), " and ", h("code", {}, "DECKD_URL"), ", and can print JSON to restyle their key.")),
    h("div", { class: "card" }, h("h3", {}, "HTTP API (for your own apps)"),
      h("pre", { class: "api" },
`# Calls go to the first connected deck unless they name one:
# add "deck":"${S.deck || "<id>"}" (this deck) to the JSON, or ?deck=<id> to the URL.
# GET ${origin}/api/decks lists the ids.

# press key 1 on the current page
curl -X POST ${origin}/api/press -d '{"key":0}'

# change how key 3 looks, live
curl -X POST ${origin}/api/face \\
  -d '{"key":2,"face":{"label":"Live!","bg":"#dc2626","effect":"blink"}}'

# reset it
curl -X POST ${origin}/api/face -d '{"key":2,"face":null}'

# switch page / brightness
curl -X POST ${origin}/api/page -d '{"page":"main"}'
curl -X PUT  ${origin}/api/brightness -d '{"value":40}'

# live event stream (key presses, logs…)
curl -N ${origin}/api/events`)),
  );
}

// ---------------------------------------------------------------- log
function addLog(ev) {
  const li = h("li", { class: ev.level || "info" },
    h("time", {}, new Date((ev.ts || Date.now() / 1000) * 1000).toLocaleTimeString()), ev.text);
  const log = $("#log");
  log.prepend(li);
  while (log.children.length > 200) log.lastChild.remove();
}
$("#clearLog").onclick = () => $("#log").replaceChildren();

// ------------------------------------------------------------- events
function connectEvents() {
  const es = new EventSource("/api/events");
  let wasDown = false;
  es.onopen = () => { if (wasDown) load(); wasDown = false; };
  es.onerror = () => { wasDown = true; if (S.st) { S.st.status = "server unreachable"; renderStatus(); } };
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "status") {
      const i = (S.st.decks || []).findIndex((d) => d.id === ev.deck);
      if (i >= 0) S.st.decks[i] = { ...S.st.decks[i], ...ev };
      if (ev.deck === S.deck) Object.assign(S.st, ev);
      renderDecks(); renderStatus();
      if (!$("#drawer").hidden) renderSettings();
      return;
    }
    if (ev.deck && ev.deck !== S.deck) return;   // something on another deck
    switch (ev.type) {
      case "key": {
        const el = $(`.key[data-idx="${ev.key}"]`);
        el?.classList.toggle("pressed", ev.pressed);
        const typing = document.activeElement && $("#editor").contains(document.activeElement);
        if (ev.pressed && !typing && S.sel !== ev.key && keyCfg(ev.key)) select(ev.key);
        break;
      }
      case "flash": {
        const el = $(`.key[data-idx="${ev.key}"]`);
        if (el) { el.classList.remove("flash-ok", "flash-error"); void el.offsetWidth; el.classList.add(`flash-${ev.kind}`);
          setTimeout(() => el.classList.remove(`flash-${ev.kind}`), 700); }
        break;
      }
      case "face": {
        S.st.faces ||= {}; S.st.faces[ev.page] ||= {};
        if (ev.face) S.st.faces[ev.page][String(ev.key)] = ev.face; else delete S.st.faces[ev.page][String(ev.key)];
        if (ev.page === S.st.page) { bump(ev.key); refreshKey(ev.key); }
        break;
      }
      case "page":
        S.st.page = ev.page;
        if (S.sel != null) S.draft = clone(keyCfg(S.sel)) || { bg: "#000000", fg: "#ffffff", action: { type: "none" } };
        renderPages(); renderDeck(); renderEditor();
        break;
      case "config":
        if (ev.except !== S.client) api("GET", "/api/state").then((st) => {
          const had = S.deck;
          S.st = st;
          if (st.deck !== had) { S.deck = st.deck || ""; S.sel = null; S.draft = null; S.ver = {}; return renderAll(); }
          renderDecks(); renderStatus();
          if (!st.deck) return;
          renderPages(); renderDeck();
          const typing = document.activeElement && $("#editor").contains(document.activeElement);
          if (!typing) { if (S.sel != null) S.draft = clone(keyCfg(S.sel)) || S.draft; renderEditor(); }
          if (!$("#drawer").hidden) renderSettings();
        });
        break;
      case "brightness":
        S.st.brightness = ev.value; renderBrightness();
        break;
      case "log":
        addLog(ev);
        break;
    }
  };
}

// ----------------------------------------------------------- keyboard
document.addEventListener("keydown", async (e) => {
  const t = e.target;
  if (t.closest && t.closest("input, textarea, select, [contenteditable]")) return;
  if (e.key === "Escape") {
    if (!$("#drawer").hidden) { $("#drawer").hidden = true; return; }
    S.sel = null; S.draft = null; renderDeck(); renderEditor(); return;
  }
  if (S.sel == null || !S.st.deck) return;
  const { cols } = S.st.layout, n = S.st.layout.rows * cols;
  const mv = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols }[e.key];
  if (mv) { e.preventDefault(); select((S.sel + mv + n) % n); return; }
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key === "c") { S.clip = clone(keyCfg(S.sel)); if (S.clip) toast(`Copied key ${S.sel + 1}`); }
  else if (mod && e.key === "v" && S.clip) { await saveKey(S.sel, clone(S.clip)); select(S.sel); toast(`Pasted into key ${S.sel + 1}`); }
  else if (mod && e.key === "x") { S.clip = clone(keyCfg(S.sel)); clearKey(S.sel); }
  else if (e.key === "Delete" || e.key === "Backspace") clearKey(S.sel);
  else if (e.key === "Enter") api("POST", "/api/press", { key: S.sel, page: S.st.page });
});

load().then(connectEvents).catch((e) => toast(`Failed to load: ${e.message}`, "error"));
