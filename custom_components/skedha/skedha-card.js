/*
 * SkedHA card: categories → schedules → slots, in one Lovelace card.
 * Served and loaded by the SkedHA integration; no resource to add by hand.
 *
 *   type: custom:skedha-card
 *   category: heating        # optional: open this category directly
 *   schedule: main           # optional: open only this schedule's slots; Back goes straight
 *                            #   to back_path. The category is found from the schedule id
 *                            #   when left out (set it if the same id is in two categories).
 *   back_path: /lovelace/0   # optional: where Back goes from the first screen
 *   default_duration: 15     # optional: minutes of a new slot
 */

const CARD_VERSION = "0.0.11";
const DAYS = [["mon", "M"], ["tue", "T"], ["wed", "W"], ["thu", "T"], ["fri", "F"], ["sat", "S"], ["sun", "S"]];
const DURATIONS = [5, 10, 15, 20, 25, 30, 45, 60, 90, 120];
const PRIORITIES = ["1", "2", "3", "4", "5", "none"];
const EVENTS = [["sunrise", "Sunrise"], ["sunset", "Sunset"]];
const EVENT_NAME = Object.fromEntries(EVENTS);
const OFFSETS = Array.from({ length: 17 }, (_, i) => (i - 8) * 15); // -2h … +2h
// Used when sun.sun is missing: the times SkedHA itself uses to decide midnight crossing.
const SUN_FALLBACK = { sunrise: 360, sunset: 1080 };
const HOLD_MS = 500;

const pad = (n) => String(n).padStart(2, "0");
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const slug = (s) =>
  String(s || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64);
const FIXED = /^(\d{1,2}):(\d{2})$/;
const SUN = /^(sunrise|sunset)(?:([+-])(\d{1,2}):(\d{2}))?$/;
const parseSun = (v) => {
  const m = SUN.exec(String(v || "").trim());
  if (!m) return null;
  const off = m[2] ? (m[2] === "-" ? -1 : 1) * (Number(m[3]) * 60 + Number(m[4])) : 0;
  return { ev: m[1], off };
};
const sunText = (ev, off) => (off ? `${ev}${off < 0 ? "-" : "+"}${pad(Math.floor(Math.abs(off) / 60))}:${pad(Math.abs(off) % 60)}` : ev);
const offLabel = (off) => {
  if (!off) return "±0";
  const a = Math.abs(off);
  return `${off < 0 ? "−" : "+"}${a >= 60 ? `${Math.floor(a / 60)}h${a % 60 ? ` ${a % 60}` : ""}` : `${a} min`}`;
};
const toMin = (s) => {
  const m = FIXED.exec(String(s || "").trim());
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
};
const hhmm = (min) => `${pad(Math.floor(min / 60) % 24)}:${pad(min % 60)}`;
const durLabel = (m) => (m <= 120 ? `${m} min` : m % 60 ? `${Math.floor(m / 60)}h ${m % 60}` : `${m / 60}h`);

function relTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const now = new Date();
  const ms = d - now;
  const at = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const day0 = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((day0(d) - day0(now)) / 86400000);
  if (ms <= 0) return "now";
  if (days === 0) {
    const m = Math.round(ms / 60000);
    return m < 60 ? `in ${m} min` : `today at ${at}`;
  }
  if (days === 1) return `tomorrow at ${at}`;
  if (days < 7) return `${d.toLocaleDateString("en-GB", { weekday: "long" })} at ${at}`;
  return `${d.toLocaleDateString("en-GB", { day: "2-digit", month: "short" })} at ${at}`;
}

function clockOf(iso) {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? "" : `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// A slot as the editor sees it. Fixed times become start + duration (type time); a start and
// end on the same sun event become event + offset + duration (type event); anything else
// (for example sunset → 22:00) stays as text (type raw) and can only be deleted or reflagged.
function draftSlot(sl) {
  const a = toMin(sl.start);
  let b = toMin(sl.end);
  const flags = [...(sl.flags || [])];
  const sa = parseSun(sl.start);
  const sb = parseSun(sl.end);
  if (sa && sb && sa.ev === sb.ev && sb.off > sa.off) {
    return { id: sl.id, fixed: false, type: "event", ev: sa.ev, off: sa.off, dur: sb.off - sa.off, flags };
  }
  if (a === null || b === null) return { id: sl.id, fixed: false, type: "raw", start: sl.start, end: sl.end, flags };
  if (b === 0) b = 1440;
  const dur = b > a ? b - a : b + 1440 - a;
  return { id: sl.id, fixed: true, type: "time", start: a, dur, flags };
}

function slotOut(s) {
  if (s.type === "raw") return { id: s.id, start: s.start, end: s.end, flags: s.flags };
  if (s.type === "event") {
    const out = { start: sunText(s.ev, s.off), end: sunText(s.ev, s.off + s.dur), flags: s.flags };
    if (s.id) out.id = s.id;
    return out;
  }
  const e = s.start + s.dur;
  const end = e === 1440 ? "24:00" : hhmm(e % 1440);
  const out = { start: hhmm(s.start), end, flags: s.flags };
  if (s.id) out.id = s.id;
  return out;
}

class SkedHACard extends HTMLElement {
  setConfig(config) {
    this._config = { default_duration: 15, ...(config || {}) };
    // With `schedule` the card shows only that schedule's slots.
    this._fixed = !!this._config.schedule;
    this._level = this._fixed ? "slots" : this._config.category ? "schedules" : "categories";
    this._cat = this._config.category || null;
    this._sched = this._fixed ? String(this._config.schedule) : null;
    this._draft = null;
    this._ui = {};
    this._msg = null;
    this._uid = 0;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      const r = this.shadowRoot;
      r.addEventListener("click", (e) => this._onClick(e));
      r.addEventListener("input", (e) => this._onInput(e));
      r.addEventListener("change", (e) => this._onChange(e));
      r.addEventListener("pointerdown", (e) => this._onPointerDown(e));
      r.addEventListener("pointerup", (e) => this._onPointerUp(e));
      r.addEventListener("pointercancel", () => this._cancelHold());
      // Right-click does what a long-press does (as elsewhere in Home Assistant). On touch
      // screens some browsers also fire contextmenu on a long-press: the timer may already
      // have run, so act only once.
      r.addEventListener("contextmenu", (e) => {
        const el = this._holdTarget(e);
        if (!el) return;
        e.preventDefault();
        clearTimeout(this._holdTimer);
        this._holdEl = null;
        // The redraw after a long-press replaces the element, so compare times, not elements.
        if (Date.now() - (this._heldAt || 0) < 1500) return;
        this._held = true;
        this._act(el.dataset.hold, el, e);
      });
      r.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && e.target.dataset && e.target.dataset.f === "start") e.target.blur();
      });
    }
    this._render(true);
  }

  set hass(hass) {
    this._hass = hass;
    if (this.isConnected) this._subscribe();
  }

  connectedCallback() {
    if (this._hass) this._subscribe();
    this._tick = setInterval(() => this._render(), 30000);
  }

  disconnectedCallback() {
    clearInterval(this._tick);
    if (this._unsub) {
      this._unsub.then((u) => u && u()).catch(() => {});
      this._unsub = null;
    }
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  static getStubConfig() {
    return {};
  }

  _subscribe() {
    if (this._unsub || !this._hass) return;
    this._unsub = this._hass.connection
      .subscribeMessage((data) => this._onData(data), { type: "skedha/subscribe" })
      .catch((err) => {
        this._unsub = null;
        this._error = `SkedHA is not available: ${(err && err.message) || err}`;
        this._render(true);
      });
  }

  // ------------------------------------------------------------------ data

  _onData(data) {
    this._data = data;
    this._error = null;
    if (this._fixed && !this._config.category) this._cat = this._resolveCategory();
    if (this._level === "slots") {
      const s = this._schedule();
      if (!s) {
        if (this._fixed) this._draft = null;
        else this._goSchedules();
      } else if (this._fixed && !this._draft) {
        this._openSchedule(this._sched);
      } else if (this._saving && JSON.stringify(s.groups) !== this._origKey) {
        // Our own save: HA can send the new schedule before it answers the call.
        this._saving = false;
        clearTimeout(this._saveTimer);
        this._loadDraft();
      } else if (!this._dirty()) {
        this._loadDraft();
      } else if (!this._saving && JSON.stringify(s.groups) !== this._origKey) {
        this._changedElsewhere = true;
      }
    }
    if (this._level === "schedules" && this._cat && !this._category() && !this._config.category) {
      this._level = "categories";
    }
    this._render();
  }

  // Category of the configured schedule when the config leaves it out: only if unique.
  _resolveCategory() {
    const cats = [...new Set(this._data.schedules.filter((s) => s.id === this._sched).map((s) => s.category))];
    return cats.length === 1 ? cats[0] : null;
  }

  _category(id = this._cat) {
    return this._data && this._data.categories.find((c) => c.id === id);
  }

  _members(cat = this._cat) {
    if (!this._data) return [];
    // SkedHA keeps the order set with Reorder; it is only visual (priority decides).
    return this._ordered(this._data.schedules.filter((s) => s.category === cat));
  }

  // While reordering, show the order being edited.
  _ordered(list) {
    const order = this._ui.reorder && this._ui.order;
    if (!order) return list;
    const at = (x) => (order.includes(x.id) ? order.indexOf(x.id) : 1e4);
    return [...list].sort((a, b) => at(a) - at(b));
  }

  _arrows(id, i, n) {
    return `<div class="arrows">
      <button class="btn arrow" data-a="move" data-id="${esc(id)}" data-d="-1" aria-label="Move up" ${i === 0 ? "disabled" : ""}>▲</button>
      <button class="btn arrow" data-a="move" data-id="${esc(id)}" data-d="1" aria-label="Move down" ${i === n - 1 ? "disabled" : ""}>▼</button></div>`;
  }

  // "+ New …" with Reorder beside it; while reordering, only Done.
  _addRow(addBtn, count) {
    if (this._ui.reorder) return `<button class="btn big done" data-a="reorderDone">Done</button>`;
    if (count < 2) return addBtn;
    return `<div class="row1 addrow">${addBtn}<button class="btn big reorder" data-a="reorderStart">Reorder</button></div>`;
  }

  _schedule() {
    return this._data && this._data.schedules.find((s) => s.category === this._cat && s.id === this._sched);
  }

  _flag() {
    const c = this._category();
    return c && c.flags.length ? c.flags[0] : null;
  }

  _loadDraft() {
    const s = this._schedule();
    this._origKey = JSON.stringify(s.groups);
    this._orig = s.groups.map((g) => ({ id: g.id, name: g.name, days: g.days, slots: g.slots.map(draftSlot) }));
    this._draft = this._orig.map((g) => ({ ...g, slots: g.slots.map((x) => ({ ...x, key: ++this._uid })) }));
    this._orig.forEach((g, gi) => g.slots.forEach((x, si) => (x.key = this._draft[gi].slots[si].key)));
    this._changedElsewhere = false;
    if (this._gi === undefined || this._gi >= this._draft.length) this._gi = 0;
  }

  _dirty() {
    return !!this._draft && this._diff().length > 0;
  }

  // ------------------------------------------------------------------ navigation

  _navigate(path) {
    history.pushState(null, "", path);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  _goSchedules() {
    this._level = "schedules";
    this._sched = null;
    this._draft = null;
    this._ui = {};
  }

  _back() {
    if (this._level === "slots") {
      if (this._dirty() && !this._ui.backArmed) {
        this._ui.backArmed = true;
        this._msg = { type: "warn", text: "You have unsaved changes. Tap Back again to leave without saving." };
        return;
      }
      if (this._fixed) {
        // Leave the card ready for the next visit: saved data, no open menus.
        this._ui = {};
        this._msg = null;
        if (this._schedule()) this._loadDraft();
        if (this._config.back_path) this._navigate(this._config.back_path);
        return;
      }
      this._goSchedules();
      this._msg = null;
      return;
    }
    if (this._level === "schedules" && !this._config.category) {
      this._level = "categories";
      this._ui = {};
      this._msg = null;
      return;
    }
    if (this._config.back_path) this._navigate(this._config.back_path);
  }

  _hasBack() {
    if (this._level === "slots") return this._fixed ? !!this._config.back_path : true;
    if (this._level === "schedules" && !this._config.category) return true;
    return !!this._config.back_path;
  }

  // ------------------------------------------------------------------ services

  async _call(service, data, ok) {
    try {
      const res = await this._hass.callService("skedha", service, data, undefined, false);
      if (ok) this._msg = { type: "ok", text: ok };
      return res || true;
    } catch (err) {
      this._msg = { type: "err", text: (err && err.message) || String(err) };
      return null;
    } finally {
      this._render(true);
    }
  }

  // ------------------------------------------------------------------ events

  // A press on a control inside a long-press row (time, duration, flag…) is for that control.
  _holdTarget(e) {
    const el = e.target.closest("[data-hold]");
    if (!el) return null;
    const ctl = e.target.closest("input, select, textarea, button, .pick");
    return ctl && ctl !== el && el.contains(ctl) ? null : el;
  }

  _onPointerDown(e) {
    if (e.button > 0) return; // right and middle button: contextmenu handles the right one
    const el = this._holdTarget(e);
    if (!el) return;
    this._holdEl = el;
    this._held = false;
    clearTimeout(this._holdTimer);
    this._holdTimer = setTimeout(() => {
      this._held = true;
      this._heldAt = Date.now();
      this._act(el.dataset.hold, el, e);
    }, HOLD_MS);
  }

  _onPointerUp(e) {
    if (e.button > 0) return;
    const el = this._holdEl;
    this._holdEl = null;
    clearTimeout(this._holdTimer);
    if (el && !this._held && el.dataset.a) this._act(el.dataset.a, el, e);
  }

  _cancelHold() {
    this._holdEl = null;
    clearTimeout(this._holdTimer);
  }

  _onClick(e) {
    const el = e.target.closest("[data-a]");
    if (this._ui.menu && !e.target.closest("[data-menu]")) {
      this._ui.menu = null;
      if (!el) return this._render(true);
    }
    if (!el || el.hasAttribute("data-hold")) return; // hold-capable elements act on pointerup
    this._act(el.dataset.a, el, e);
  }

  _onInput(e) {
    const f = e.target.dataset && e.target.dataset.f;
    if (!f || f === "start") return;
    const v = e.target.value;
    const u = this._ui;
    if (f === "gname") u.groups[Number(e.target.dataset.i)].name = v;
    else u[f] = v; // form fields: no redraw while typing
  }

  _onChange(e) {
    const el = e.target;
    if (el.dataset.f !== "start" || !this._draft) return;
    const s = this._slotByKey(Number(el.dataset.k));
    const v = toMin(el.value);
    if (!s || v === null || v === s.start) return;
    s.start = v;
    this._sortGroup();
    this._touch();
    clearTimeout(this._commitTimer);
    // Redraw a little later, so a click that caused the blur still reaches its button.
    this._commitTimer = setTimeout(() => this._render(true), 250);
  }

  _touch() {
    this._ui.backArmed = false;
    this._msg = null;
  }

  _act(a, el, e) {
    const u = this._ui;
    const d = el.dataset;
    switch (a) {
      case "back":
        this._back();
        break;
      // ---- categories
      case "openCat":
        this._cat = d.id;
        this._level = "schedules";
        this._ui = {};
        this._msg = null;
        break;
      case "catMenu":
        this._ui = { catMenu: d.id };
        break;
      case "catSettings": {
        const c = this._category(d.id);
        const f = c && c.flags[0];
        this._ui = { catSettings: d.id, flagOn: !!f, offName: f ? f.off_name || "" : "", onName: f ? f.name : "", prioOn: !c || c.priority_logic !== false };
        break;
      }
      case "catAskDelete":
        this._ui = { catConfirm: d.id };
        break;
      case "catDelete":
        this._ui = {};
        this._call("delete_category", { category: d.id }, "Category deleted.");
        return;
      case "catSaveSettings":
        this._saveCatSettings(d.id);
        return;
      case "newCat":
        this._ui = { newCat: true, catName: "", schedName: "", flagOn: false, offName: "", onName: "", prioOn: true };
        this._msg = null;
        break;
      case "createCat":
        this._createCategory();
        return;
      case "flagNo":
        u.flagOn = false;
        break;
      case "flagYes":
        u.flagOn = true;
        break;
      case "prioLogic":
        u.prioOn = d.v === "on";
        break;
      case "closeUi":
        this._ui = {};
        break;
      case "reorderStart": {
        const ids = this._level === "categories" ? this._data.categories.map((c) => c.id) : this._members().map((x) => x.id);
        const what = this._level === "categories" ? "categories" : "schedules";
        this._ui = { reorder: true, order: ids };
        this._msg = { type: "info", text: `Use ▲ ▼ to move ${what}, then tap Done.` };
        break;
      }
      case "move": {
        const o = u.order;
        const i = o.indexOf(d.id);
        const j = i + Number(d.d);
        if (i >= 0 && j >= 0 && j < o.length) [o[i], o[j]] = [o[j], o[i]];
        break;
      }
      case "reorderDone": {
        const data = { order: u.order };
        if (this._level !== "categories") data.category = this._cat;
        this._ui = {};
        this._call("reorder", data, "Order saved.");
        return;
      }
      // ---- schedules
      case "openSched":
        this._openSchedule(d.id);
        break;
      case "schedMenu":
        this._ui = { schedMenu: d.id };
        break;
      case "rename": {
        const s = this._members().find((x) => x.id === d.id);
        this._ui = { rename: d.id, newName: s ? s.name : "" };
        break;
      }
      case "saveName": {
        const name = (u.newName || "").trim();
        if (!name) {
          this._msg = { type: "warn", text: "Enter a name." };
          break;
        }
        this._ui = {};
        this._call("edit_schedule", { schedule: d.id, category: this._cat, name });
        return;
      }
      case "editGroups": {
        const s = this._members().find((x) => x.id === d.id);
        this._ui = { groupsFor: d.id, groups: s.groups.map((g) => ({ id: g.id, name: g.name, days: [...g.days] })) };
        break;
      }
      case "saveGroups":
        this._saveGroups(d.id);
        return;
      case "schedAskDelete":
        this._ui = { schedConfirm: d.id };
        break;
      case "schedDelete":
        this._ui = {};
        this._call("delete_schedule", { schedule: d.id, category: this._cat }, "Schedule deleted.");
        return;
      case "prioMenu":
        u.menu = u.menu && u.menu.id === d.id ? null : { kind: "prio", id: d.id };
        break;
      case "setPrio":
        u.menu = null;
        if (d.form) {
          u.newPrio = d.v;
          break;
        }
        this._call("edit_schedule", { schedule: d.id, category: this._cat, priority: d.v });
        return;
      case "toggleHint":
        this._msg = { type: "info", text: "Long-press the switch to turn a schedule on or off." };
        break;
      case "toggle": {
        const s = this._members().find((x) => x.id === d.id);
        if (!s) break;
        this._hass
          .callService("switch", s.enabled ? "turn_off" : "turn_on", { entity_id: s.entity_id })
          .catch((err) => {
            this._msg = { type: "err", text: (err && err.message) || String(err) };
            this._render(true);
          });
        break;
      }
      case "newSched":
        this._ui = { newSched: true, newName: "", newPrio: "none", groups: [{ name: "Every Day", days: DAYS.map((x) => x[0]) }] };
        this._msg = null;
        break;
      case "createSched":
        this._createSchedule();
        return;
      case "prioFormMenu":
        u.menu = u.menu && u.menu.id === "__form" ? null : { kind: "prio", id: "__form" };
        break;
      // ---- group editor (new schedule and Groups panel)
      case "gAdd":
        u.groups.push({ name: "", days: [] });
        break;
      case "gRemove":
        u.groups.splice(Number(d.i), 1);
        break;
      case "gDay": {
        const g = u.groups[Number(d.i)];
        const k = d.d;
        if (g.days.includes(k)) g.days = g.days.filter((x) => x !== k);
        else {
          u.groups.forEach((o) => (o.days = o.days.filter((x) => x !== k)));
          g.days.push(k);
        }
        break;
      }
      // ---- slots
      case "group":
        this._gi = Number(d.i);
        u.menu = null;
        break;
      case "timeline": {
        const r = el.getBoundingClientRect();
        const frac = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
        const dur = this._config.default_duration;
        this._addSlot(Math.min(1440 - dur, Math.round((frac * 1440) / 15) * 15), "tap");
        break;
      }
      case "addSlot": {
        const now = new Date();
        this._addSlot(now.getHours() * 60 + now.getMinutes(), "button");
        break;
      }
      case "addEvent":
        this._addEventSlot();
        break;
      case "evMenu":
        u.menu = u.menu && u.menu.kind === "ev" && u.menu.k === Number(d.k) ? null : { kind: "ev", k: Number(d.k) };
        break;
      case "setEv": {
        const s = this._slotByKey(Number(d.k));
        if (s) {
          s.ev = d.v;
          this._sortGroup();
          this._touch();
        }
        break;
      }
      case "setOff": {
        const s = this._slotByKey(Number(d.k));
        u.menu = null;
        if (s) {
          s.off = Number(d.v);
          this._sortGroup();
          this._touch();
        }
        break;
      }
      case "durMenu":
        u.menu = u.menu && u.menu.k === Number(d.k) ? null : { kind: "dur", k: Number(d.k) };
        break;
      case "setDur": {
        const s = this._slotByKey(Number(d.k));
        u.menu = null;
        if (s) {
          s.dur = Number(d.v);
          this._touch();
        }
        break;
      }
      case "flag": {
        const s = this._slotByKey(Number(d.k));
        const f = this._flag();
        if (s && f) {
          s.flags = s.flags.includes(f.id) ? s.flags.filter((x) => x !== f.id) : [...s.flags, f.id];
          this._touch();
        }
        break;
      }
      case "slotMenu":
        u.slotMenu = Number(d.k);
        u.menu = null;
        break;
      case "slotCancel":
        u.slotMenu = null;
        break;
      case "delSlot": {
        u.slotMenu = null;
        const g = this._draft[this._gi];
        g.slots = g.slots.filter((x) => x.key !== Number(d.k));
        this._touch();
        break;
      }
      case "discard":
        this._loadDraft();
        this._msg = null;
        break;
      case "save":
        this._save();
        return;
      case "yaml":
        u.yaml = !u.yaml;
        break;
      case "copy":
        this._copyYaml();
        return;
    }
    this._render(true);
  }

  // ------------------------------------------------------------------ actions

  _flagsFromForm(existing) {
    const u = this._ui;
    if (!u.flagOn) return { flags: [] };
    const on = (u.onName || "").trim();
    const off = (u.offName || "").trim();
    if (!on || !off) return { error: "Enter both flag names, or choose No flag." };
    const id = existing ? existing.id : slug(on);
    if (!id) return { error: "The name when on needs at least one letter or digit." };
    return { flags: [{ id, name: on, off_name: off }] };
  }

  async _saveCatSettings(cat) {
    const c = this._category(cat);
    const res = this._flagsFromForm(c && c.flags[0]);
    if (res.error) {
      this._msg = { type: "warn", text: res.error };
      return this._render(true);
    }
    // The card edits one flag; any other flag of the category is kept.
    const rest = c ? c.flags.slice(1) : [];
    const data = { category: cat, flags: [...res.flags, ...rest] };
    if (!c || (c.priority_logic !== false) !== this._ui.prioOn) data.priority_logic = this._ui.prioOn;
    const done = await this._call("edit_category", data, "Settings saved.");
    if (done) {
      this._ui = {};
      this._render(true);
    }
  }

  async _createCategory() {
    const u = this._ui;
    const cat = slug(u.catName);
    const name = (u.schedName || "").trim();
    let error = !cat ? "Enter a category name." : !name ? "Enter the first schedule name." : null;
    if (!error && this._category(cat)) error = `A category called ${u.catName.trim()} already exists.`;
    const res = error ? null : this._flagsFromForm(null);
    if (res && res.error) error = res.error;
    if (error) {
      this._msg = { type: "warn", text: error };
      return this._render(true);
    }
    const created = await this._call("create_schedule", { name, category: cat, flags: res.flags, enabled: false });
    if (!created) return;
    if (!u.prioOn) await this._call("edit_category", { category: cat, priority_logic: false });
    await this._call(
      "set_groups",
      { schedule: slug(name), category: cat, groups: [{ name: "Every Day", days: DAYS.map((x) => x[0]), slots: [] }] },
      `Created ${u.catName.trim()} with the schedule ${name} (off, no slots yet).`
    );
    this._ui = {};
    this._render(true);
  }

  _groupError(groups) {
    if (!groups.length) return "A schedule needs at least one group.";
    if (groups.some((g) => !g.name.trim())) return "Every group needs a name.";
    return null;
  }

  async _createSchedule() {
    const u = this._ui;
    const name = (u.newName || "").trim();
    const error = !name ? "Enter a schedule name." : this._groupError(u.groups);
    if (error) {
      this._msg = { type: "warn", text: error };
      return this._render(true);
    }
    const data = { name, category: this._cat, enabled: false };
    const cat = this._category();
    if (u.newPrio !== "none" && (!cat || cat.priority_logic !== false)) data.priority = u.newPrio;
    const created = await this._call("create_schedule", data);
    if (!created) return;
    const sid = slug(name);
    await this._call(
      "set_groups",
      { schedule: sid, category: this._cat, groups: u.groups.map((g) => ({ name: g.name.trim(), days: g.days, slots: [] })) },
      `Created ${name}: it starts off, add its slots next.`
    );
    this._ui = {};
    this._render(true);
  }

  async _saveGroups(sid) {
    const u = this._ui;
    const error = this._groupError(u.groups);
    if (error) {
      this._msg = { type: "warn", text: error };
      return this._render(true);
    }
    const s = this._members().find((x) => x.id === sid);
    const groups = u.groups.map((g) => {
      const old = g.id && s.groups.find((o) => o.id === g.id);
      return { ...(g.id ? { id: g.id } : {}), name: g.name.trim(), days: g.days, slots: old ? old.slots : [] };
    });
    const done = await this._call("set_groups", { schedule: sid, category: this._cat, groups }, "Groups saved.");
    if (done) {
      this._ui = {};
      this._render(true);
    }
  }

  _openSchedule(id) {
    this._sched = id;
    this._level = "slots";
    this._ui = {};
    this._msg = null;
    this._gi = 0;
    this._loadDraft();
  }

  // Today's sunrise and sunset in minutes, from sun.sun (next_rising / next_setting).
  _sunToday() {
    const a = (this._hass && this._hass.states["sun.sun"] && this._hass.states["sun.sun"].attributes) || {};
    const min = (iso) => {
      const d = new Date(iso);
      return isNaN(d.getTime()) ? null : d.getHours() * 60 + d.getMinutes();
    };
    return {
      sunrise: min(a.next_rising) ?? SUN_FALLBACK.sunrise,
      sunset: min(a.next_setting) ?? SUN_FALLBACK.sunset,
    };
  }

  // Start in minutes today (events: estimated from today's sun), null for raw slots.
  _est(s, sun = this._sunToday()) {
    if (s.type === "time") return s.start;
    if (s.type === "event") return (((sun[s.ev] + s.off) % 1440) + 1440) % 1440;
    return null;
  }

  _slotByKey(k) {
    for (const g of this._draft || []) for (const s of g.slots) if (s.key === k) return s;
    return null;
  }

  _sortGroup() {
    const g = this._draft[this._gi];
    const sun = this._sunToday();
    const at = (x) => this._est(x, sun) ?? 1e4;
    g.slots.sort((a, b) => at(a) - at(b));
  }

  // Same rule as the Scheduler Manager: first start >= from on a 15-minute grid where a
  // default-length slot fits; wraps to 00:00; null when the day is full.
  _findFree(slots, from, dur) {
    const free = (c) => this._clear(slots, c, dur);
    const first = Math.ceil(Math.max(0, from) / 15) * 15;
    for (let c = first; c + dur <= 1440; c += 15) if (free(c)) return c;
    for (let c = 0; c < first && c + dur <= 1440; c += 15) if (free(c)) return c;
    return null;
  }

  // True when [c, c + dur) overlaps no time or event slot (events at today's estimate).
  _clear(slots, c, dur, skip = null) {
    const sun = this._sunToday();
    return slots.every((s) => {
      const a = s === skip ? null : this._est(s, sun);
      return a === null || !(c < a + s.dur && a < c + dur);
    });
  }

  // Event slot: at sunset (then sunrise), at the first offset in 15-minute steps, after then
  // before the event, where it fits today.
  _addEventSlot() {
    const g = this._draft[this._gi];
    const dur = this._config.default_duration;
    const sun = this._sunToday();
    const steps = [0, ...Array.from({ length: 16 }, (_, i) => (i + 1) * 15), ...Array.from({ length: 16 }, (_, i) => -(i + 1) * 15)];
    let pick = null;
    for (const ev of ["sunset", "sunrise"]) {
      for (const off of steps) {
        const c = sun[ev] + off;
        if (c >= 0 && c + dur <= 1440 && this._clear(g.slots, c, dur)) {
          pick = { ev, off };
          break;
        }
      }
      if (pick) break;
    }
    if (!pick) {
      this._msg = { type: "warn", text: `There's no free space near sunrise or sunset for a ${dur}-minute slot.` };
      return;
    }
    g.slots.push({ id: null, fixed: false, type: "event", ev: pick.ev, off: pick.off, dur, flags: [], key: ++this._uid });
    this._sortGroup();
    this._touch();
    const f = this._flag();
    const tail = f ? ` Choose ${f.off_name || "Standard"} or ${f.name}, then save.` : " Then save.";
    this._msg = {
      type: "info",
      text: `Event slot added at ${this._evText(pick.ev, pick.off)} (about ${hhmm(sun[pick.ev] + pick.off)} today). It moves with the season.${tail}`,
    };
  }

  _evText(ev, off) {
    return `${EVENT_NAME[ev].toLowerCase()}${off ? ` ${offLabel(off)}` : ""}`;
  }

  _addSlot(requested, source) {
    const g = this._draft[this._gi];
    const dur = this._config.default_duration;
    const start = this._findFree(g.slots, requested, dur);
    if (start === null) {
      this._msg = { type: "warn", text: `There's no free space left for a ${dur}-minute slot.` };
      return;
    }
    g.slots.push({ id: null, fixed: true, type: "time", start, dur, flags: [], key: ++this._uid });
    this._sortGroup();
    this._touch();
    const f = this._flag();
    const tail = f ? ` Choose ${f.off_name || "Standard"} or ${f.name}, then save.` : " Then save.";
    this._msg = {
      type: "info",
      text:
        source === "tap" && start !== requested
          ? `Slot added at ${hhmm(start)}, the first free spot after the one you tapped.${tail}`
          : `Slot added at ${hhmm(start)}.${tail}`,
    };
  }

  _status(gi, s) {
    const o = this._orig[gi] && this._orig[gi].slots.find((x) => x.key === s.key);
    if (!o) return "new";
    if (o.start !== s.start || o.dur !== s.dur || o.end !== s.end || o.ev !== s.ev || o.off !== s.off || o.flags.join() !== s.flags.join())
      return "edited";
    return null;
  }

  _kind(s) {
    const f = this._flag();
    if (!f) return "";
    return s.flags.includes(f.id) ? f.name : f.off_name || "Standard";
  }

  _slotText(s) {
    if (s.type === "time") return hhmm(s.start);
    if (s.type === "event") return this._evText(s.ev, s.off);
    return `${s.start}–${s.end}`;
  }

  _diff() {
    const lines = [];
    if (!this._draft) return lines;
    const many = this._draft.length > 1;
    this._draft.forEach((g, gi) => {
      const pre = many ? `${g.name}: ` : "";
      const og = this._orig[gi];
      for (const s of g.slots) {
        const o = og.slots.find((x) => x.key === s.key);
        const kind = this._kind(s);
        if (!o) {
          lines.push(`${pre}+ ${this._slotText(s)} · ${s.dur} min${kind ? ` · ${kind}` : ""}`);
          continue;
        }
        const ch = [];
        if (s.type === "time" && o.start !== s.start) ch.push(`${hhmm(o.start)} → ${hhmm(s.start)}`);
        if (s.type === "event" && (o.ev !== s.ev || o.off !== s.off)) ch.push(`→ ${this._evText(s.ev, s.off)}`);
        if (o.dur !== s.dur) ch.push(`${o.dur} → ${s.dur} min`);
        if (o.flags.join() !== s.flags.join()) ch.push(`${this._kind(o)} → ${kind}`);
        if (ch.length) lines.push(`${pre}~ ${this._slotText(o)} · ${ch.join(", ")}`);
      }
      const keys = new Set(g.slots.map((s) => s.key));
      for (const o of og.slots) if (!keys.has(o.key)) lines.push(`${pre}− ${this._slotText(o)}${o.type !== "raw" ? ` · ${o.dur} min` : ""}`);
    });
    return lines;
  }

  _errors() {
    const out = [];
    const g = this._draft && this._draft[this._gi];
    if (!g) return out;
    const sun = this._sunToday();
    const list = g.slots
      .filter((s) => s.type !== "raw")
      .map((s) => ({ s, a: this._est(s, sun) }))
      .sort((x, y) => x.a - y.a);
    for (let i = 0; i + 1 < list.length; i++) {
      const { s, a } = list[i];
      const n = list[i + 1];
      if (a + s.dur > n.a) {
        const today = s.type === "event" || n.s.type === "event" ? " today" : "";
        out.push(`The ${this._slotText(s)} and ${this._slotText(n.s)} slots overlap${today}.`);
      }
    }
    return out;
  }

  _payload() {
    return {
      schedule: this._sched,
      category: this._cat,
      groups: this._draft.map((g) => ({ id: g.id, name: g.name, days: g.days, slots: g.slots.map(slotOut) })),
    };
  }

  async _save() {
    if (this._errors().length || this._saving) return;
    this._saving = true;
    this._render(true);
    const done = await this._call("set_groups", this._payload(), "Saved.");
    if (!done) {
      this._saving = false;
      return this._render(true);
    }
    if (!this._saving) return; // the saved schedule has already arrived
    // Otherwise the subscription brings it shortly; if it never differs (nothing really
    // changed), take what HA has.
    clearTimeout(this._saveTimer);
    this._saveTimer = setTimeout(() => {
      if (!this._saving) return;
      this._saving = false;
      if (this._schedule()) this._loadDraft();
      this._render(true);
    }, 3000);
  }

  _yaml() {
    const p = this._payload();
    const lines = ["action: skedha.set_groups", "data:", `  schedule: ${p.schedule}`, `  category: ${p.category}`, "  groups:"];
    for (const g of p.groups) {
      lines.push(`    - id: ${g.id}`, `      name: ${JSON.stringify(g.name)}`, `      days: [${g.days.join(", ")}]`);
      if (!g.slots.length) {
        lines.push("      slots: []");
        continue;
      }
      lines.push("      slots:");
      for (const s of g.slots) {
        const flags = s.flags.length ? `, flags: [${s.flags.join(", ")}]` : "";
        lines.push(`        - {start: "${s.start}", end: "${s.end}"${flags}}`);
      }
    }
    return lines.join("\n");
  }

  _copyYaml() {
    const txt = this._yaml();
    const ta = this.shadowRoot.getElementById("yaml");
    const done = () => {
      this._msg = { type: "ok", text: "YAML copied." };
      this._render(true);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(txt).then(done, () => {
        if (ta) ta.select();
        this._msg = { type: "info", text: "Automatic copy isn't available here. The text is selected: copy it by hand." };
        this._render(true);
      });
      return;
    }
    if (ta) {
      ta.select();
      try {
        document.execCommand("copy");
        done();
      } catch (_) {
        /* selected: the user copies by hand */
      }
    }
  }

  // ------------------------------------------------------------------ render

  _render(force = false) {
    if (!this.shadowRoot || !this._config) return;
    const active = this.shadowRoot.activeElement;
    if (!force && active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) return;
    clearTimeout(this._commitTimer);
    let body;
    if (this._error) body = `<div class="box pad">${esc(this._error)}</div>`;
    else if (!this._data) body = `<div class="box pad muted">Loading…</div>`;
    else if (this._level === "categories") body = this._renderCategories();
    else if (this._level === "schedules") body = this._renderSchedules();
    else body = this._renderSlots();
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><div class="wrap">${body}${this._renderMsg()}</div>`;
  }

  _header(title, sub, extra = "") {
    return `<div class="head">
      <div class="title"><span class="t">${esc(title)}</span><span class="sub">${esc(sub)}</span>${extra}</div>
      ${this._hasBack() ? `<button class="btn back" data-a="back">← Back</button>` : ""}
    </div>`;
  }

  _renderMsg() {
    const m = this._msg;
    return m ? `<div class="msg ${m.type}">${esc(m.text)}</div>` : "";
  }

  _dot(on) {
    return `<span class="dot ${on ? "on" : ""}"></span>`;
  }

  _actions(kind, id, extra = "") {
    const u = this._ui;
    if (u[`${kind}Menu`] === id) {
      return `<div class="strip">${extra}
        <button class="btn red" data-a="${kind}AskDelete" data-id="${esc(id)}">Delete</button>
        <button class="btn" data-a="closeUi">Cancel</button></div>`;
    }
    if (u[`${kind}Confirm`] === id) {
      const what = kind === "cat" ? this._category(id).name : this._members().find((s) => s.id === id).name;
      const text =
        kind === "cat"
          ? `Delete ${what} and its ${this._members(id).length} schedule(s)?`
          : `Delete ${what} and all its slots?`;
      return `<div class="confirm"><span>${esc(text)}</span>
        <button class="btn red strong" data-a="${kind}Delete" data-id="${esc(id)}">Delete</button>
        <button class="btn" data-a="closeUi">Cancel</button></div>`;
    }
    return "";
  }

  _flagForm() {
    const u = this._ui;
    return `<div class="field"><span class="lbl">Slot flag</span>
      <div class="row2">
        <button class="btn choice ${u.flagOn ? "" : "on"}" data-a="flagNo">No flag</button>
        <button class="btn choice ${u.flagOn ? "on" : ""}" data-a="flagYes">Two states</button>
      </div>
      ${
        u.flagOn
          ? `<div class="row2">
        <label class="field">When off (default)<input data-f="offName" value="${esc(u.offName)}" placeholder="Normal"></label>
        <label class="field">When on<input data-f="onName" value="${esc(u.onName)}" placeholder="Boost"></label>
      </div>`
          : ""
      }</div>`;
  }

  _prioLogicForm() {
    const on = this._ui.prioOn !== false;
    return `<div class="field"><span class="lbl">Priority logic</span>
      <div class="row2">
        <button class="btn choice ${on ? "on" : ""}" data-a="prioLogic" data-v="on">Enabled</button>
        <button class="btn choice ${on ? "" : "on"}" data-a="prioLogic" data-v="off">Disabled</button>
      </div>
      <span class="hint">${
        on
          ? "One schedule wins at a time; the highest priority decides. Overlapping slots need different priorities."
          : "Every schedule runs on its own: slots may overlap, no priorities, no Active schedule."
      }</span></div>`;
  }

  // Names of the schedules of a category running now (priority logic disabled: all count).
  _runningNames(members) {
    return members.filter((s) => s.enabled && s.active).map((s) => s.name);
  }

  _renderCategories() {
    const u = this._ui;
    const cats = this._ordered(this._data.categories);
    const ro = !!u.reorder;
    const rows = cats
      .map((c, i) => {
        const members = this._members(c.id);
        let sub = `${members.length} ${members.length === 1 ? "schedule" : "schedules"}`;
        let subCls = "";
        const winner = c.active && members.find((s) => s.id === c.active);
        const running = c.priority_logic === false ? this._runningNames(members) : [];
        if (winner) {
          sub += ` · Active: ${winner.name}`;
          subCls = "green";
        } else if (running.length) {
          sub += ` · Running: ${running.join(", ")}`;
          subCls = "green";
        } else {
          const next = members
            .filter((s) => s.enabled && s.next)
            .sort((a, b) => new Date(a.next.start) - new Date(b.next.start))[0];
          if (next) sub += ` · Next: ${next.name} ${relTime(next.next.start)}`;
        }
        let panel = this._actions("cat", c.id, `<button class="btn" data-a="catSettings" data-id="${esc(c.id)}">Settings</button>`);
        if (u.catSettings === c.id) {
          panel = `<div class="panel"><div class="ptitle">${esc(c.name)} settings</div>${this._flagForm()}${this._prioLogicForm()}
            <div class="hint">Names can change any time. The flag id${c.flags[0] ? ` (${esc(c.flags[0].id)})` : ""} stays the same, so automations keep working.</div>
            <div class="row2"><button class="btn" data-a="closeUi">Cancel</button>
            <button class="btn" data-a="catSaveSettings" data-id="${esc(c.id)}">Save</button></div></div>`;
        }
        if (ro) {
          return `<div class="item ${i === cats.length - 1 ? "last" : ""}"><div class="line">${this._dot(!!winner || running.length > 0)}
            <div class="name grow"><span>${esc(c.name)}</span><span class="small ${subCls}">${esc(sub)}</span></div>
            ${this._arrows(c.id, i, cats.length)}</div></div>`;
        }
        return `<div class="item ${i === cats.length - 1 ? "last" : ""}">
          <div class="line tap" data-a="openCat" data-hold="catMenu" data-id="${esc(c.id)}">
            ${this._dot(!!winner || running.length > 0)}
            <div class="name grow"><span>${esc(c.name)}</span><span class="small ${subCls}">${esc(sub)}</span></div>
            <span class="chev">›</span>
          </div>${panel}</div>`;
      })
      .join("");
    const form = u.newCat
      ? `<div class="box form"><div class="ptitle">New category</div>
        <label class="field">Category name<input data-f="catName" value="${esc(u.catName)}" placeholder="Irrigation"></label>
        <label class="field">First schedule<input data-f="schedName" value="${esc(u.schedName)}" placeholder="Garden"></label>
        ${this._flagForm()}${this._prioLogicForm()}
        <div class="hint">A category exists as long as it has at least one schedule.</div>
        <div class="row2"><button class="btn" data-a="closeUi">Cancel</button><button class="btn" data-a="createCat">Create</button></div></div>`
      : this._addRow(`<button class="btn big dashed" data-a="newCat">+ New category</button>`, cats.length);
    return `${this._header("Categories", "SkedHA")}
      <div class="box list"><div class="cols"><span class="dotsp"></span><span class="grow">Category</span>${ro ? `<span class="rc">Order</span>` : ""}</div>
      ${rows || `<div class="empty">No categories yet.</div>`}</div>
      ${form}
      <div class="hint out">Tap a category to open its schedules. Long-press or right-click for settings or delete. Reorder changes only the order shown.</div>`;
  }

  _prioButton(id, value, form = false) {
    const u = this._ui;
    const open = u.menu && u.menu.kind === "prio" && u.menu.id === id;
    const label = value == null || value === "none" ? "" : String(value);
    const cur = value == null ? "none" : String(value);
    const opts = open
      ? `<div class="menu" data-menu>${PRIORITIES.map(
          (v) =>
            `<button class="opt ${v === cur ? "on" : ""}" data-a="setPrio" data-id="${esc(id)}" data-v="${v}" ${form ? 'data-form="1"' : ""}>${v === "none" ? "None" : v}</button>`
        ).join("")}</div>`
      : "";
    return `<div class="pick" data-menu><button class="pill ${open ? "open" : ""}" data-a="${form ? "prioFormMenu" : "prioMenu"}" data-id="${esc(id)}" aria-label="Priority">${label}</button>${opts}</div>`;
  }

  _groupEditor() {
    const u = this._ui;
    const rows = u.groups
      .map((g, i) => {
        const days = DAYS.map(([k, l]) => {
          const mine = g.days.includes(k);
          const other = u.groups.find((o, oi) => oi !== i && o.days.includes(k));
          const title = mine ? `${k}: in this group` : other ? `${k} is in ${other.name || "another group"}: tap to move it here` : k;
          return `<button class="btn day ${mine ? "on" : other ? "taken" : ""}" data-a="gDay" data-i="${i}" data-d="${k}" title="${esc(title)}">${l}</button>`;
        }).join("");
        return `<div class="gbox"><div class="row1">
          <input data-f="gname" data-i="${i}" value="${esc(g.name)}" placeholder="Working Days">
          <button class="btn x" data-a="gRemove" data-i="${i}" aria-label="Remove group">✕</button></div>
          <div class="days">${days}</div></div>`;
      })
      .join("");
    return `<div class="field"><span class="lbl">Groups</span>${rows}
      <button class="btn dashed" data-a="gAdd">+ Group</button>
      <span class="hint">A day belongs to one group only: tapping a gray day moves it here. Days in no group have no slots.</span></div>`;
  }

  _renderSchedules() {
    const u = this._ui;
    const cat = this._category();
    if (!cat) return `${this._header(this._cat || "", "Category")}<div class="box pad muted">This category has no schedules.</div>`;
    const members = this._members();
    const ro = !!u.reorder;
    const prio = cat.priority_logic !== false;
    const winner = prio && cat.active && members.find((s) => s.id === cat.active);
    const rows = members
      .map((s, i) => {
        const running = !!s.active && s.enabled && !s.overridden;
        let sub = "";
        let subCls = "";
        if (s.enabled && s.active) {
          sub = `Running · until ${clockOf(s.active.end)}${s.overridden ? " (overridden)" : ""}`;
          subCls = s.overridden ? "" : "green";
        } else if (s.enabled && s.next) {
          sub = `Next: ${relTime(s.next.start)}`;
          subCls = "strong";
        } else if (s.enabled && !s.groups.some((g) => g.slots.length)) sub = "No slots yet";
        if (ro) {
          return `<div class="item ${i === members.length - 1 ? "last" : ""}"><div class="line">${this._dot(running)}
            <div class="name grow"><span class="${s.enabled ? "" : "muted"}">${esc(s.name)}</span>${sub ? `<span class="small ${subCls}">${esc(sub)}</span>` : ""}</div>
            ${this._arrows(s.id, i, members.length)}</div></div>`;
        }
        const nameCell =
          u.rename === s.id
            ? `<div class="grow row1"><input data-f="newName" value="${esc(u.newName)}"><button class="btn" data-a="saveName" data-id="${esc(s.id)}">Save</button></div>`
            : `<div class="name grow tap" data-a="openSched" data-hold="schedMenu" data-id="${esc(s.id)}">
                <span class="${s.enabled ? "" : "muted"}">${esc(s.name)} <span class="chev">›</span></span>
                ${sub ? `<span class="small ${subCls}">${esc(sub)}</span>` : ""}</div>`;
        let panel = this._actions(
          "sched",
          s.id,
          `<button class="btn" data-a="rename" data-id="${esc(s.id)}">Rename</button><button class="btn" data-a="editGroups" data-id="${esc(s.id)}">Groups</button>`
        );
        if (u.groupsFor === s.id) {
          panel = `<div class="panel"><div class="ptitle">${esc(s.name)} groups</div>${this._groupEditor()}
            <div class="hint">Removing a group also removes its slots.</div>
            <div class="row2"><button class="btn" data-a="closeUi">Cancel</button><button class="btn" data-a="saveGroups" data-id="${esc(s.id)}">Save</button></div></div>`;
        }
        return `<div class="item ${i === members.length - 1 ? "last" : ""}">
          <div class="line">${this._dot(running)}${nameCell}
            ${prio ? this._prioButton(s.id, s.priority) : ""}
            <button class="sw ${s.enabled ? "on" : ""}" data-a="toggleHint" data-hold="toggle" data-id="${esc(s.id)}" aria-label="On/off (long-press)" aria-pressed="${s.enabled}"><span></span></button>
          </div>${panel}</div>`;
      })
      .join("");
    const form = u.newSched
      ? `<div class="box form"><div class="ptitle">New schedule in ${esc(cat.name)}</div>
        <div class="row1 bottom"><label class="field grow">Name<input data-f="newName" value="${esc(u.newName)}" placeholder="Night Boost"></label>
        ${prio ? `<label class="field center">Priority${this._prioButton("__form", u.newPrio, true)}</label>` : ""}</div>
        ${this._groupEditor()}
        <div class="hint">It starts off, with no slots. Tap it afterwards to add slots.</div>
        <div class="row2"><button class="btn" data-a="closeUi">Cancel</button><button class="btn" data-a="createSched">Create</button></div></div>`
      : this._addRow(`<button class="btn big dashed" data-a="newSched">+ New schedule</button>`, members.length);
    const running = prio ? [] : this._runningNames(members);
    const active = winner
      ? `<span class="small green">Active: ${esc(winner.name)}</span>`
      : running.length
        ? `<span class="small green">Running: ${esc(running.join(", "))}</span>`
        : "";
    return `${this._header(cat.name, "Category", active)}
      <div class="box list"><div class="cols"><span class="dotsp"></span><span class="grow">Schedule</span>${ro ? `<span class="rc">Order</span>` : `${prio ? `<span class="pc">Priority</span>` : ""}<span class="oc">On</span>`}</div>
      ${rows}</div>${form}
      <div class="hint out">Tap a schedule to edit its slots. Long-press or right-click its name to rename it, change its groups or delete it, and the switch to turn it on or off. ${
        prio
          ? "Reorder changes only the order shown: priority still decides which schedule wins."
          : "Priority logic is disabled for this category: every schedule runs on its own, slots may overlap."
      }</div>`;
  }

  _renderSlots() {
    const s = this._schedule();
    if (!s || !this._draft) {
      let text = "This schedule no longer exists.";
      if (this._fixed) {
        const n = this._data.schedules.filter((x) => x.id === this._sched).length;
        text = !this._config.category && n > 1
          ? `Schedule "${this._sched}" is in more than one category: set category in the card.`
          : `Schedule "${this._sched}" not found${this._config.category ? ` in category "${this._config.category}"` : ""}.`;
      }
      return `${this._header(this._fixed ? this._sched : "", "Schedule")}<div class="box pad muted">${esc(text)}</div>`;
    }
    const u = this._ui;
    const f = this._flag();
    const gi = this._gi;
    const g = this._draft[gi];
    const dirty = this._dirty();
    const errs = this._errors();
    const now = new Date();
    const nowPct = ((now.getHours() * 60 + now.getMinutes()) / 1440) * 100;
    const isNext = (x) => !dirty && s.next && s.next.group === g.id && s.next.slot_id === x.id && !g.slots.some((y) => isNow(y));
    const isNow = (x) => !dirty && s.active && s.active.group === g.id && s.active.slot_id === x.id;

    const chips = this._draft
      .map((x, i) => `<button class="btn chip ${i === gi ? "on" : ""}" data-a="group" data-i="${i}">${esc(x.name)}</button>`)
      .join("");
    const days = g
      ? DAYS.map(([k, l]) => `<span class="day ro ${g.days.includes(k) ? "on" : ""}" title="${k}">${l}</span>`).join("")
      : "";
    const sun = this._sunToday();
    const hasEvents = !!g && g.slots.some((x) => x.type === "event");
    const bars = g
      ? g.slots
          .filter((x) => x.type !== "raw")
          .map((x) => {
            const a = this._est(x, sun);
            const st = this._status(gi, x);
            const on = f && x.flags.includes(f.id);
            const w = Math.max(((Math.min(a + x.dur, 1440) - a) / 1440) * 100, 0.8);
            const ev = x.type === "event";
            const title = ev ? `${this._slotText(x)} (about ${hhmm(a)} today) · ${x.dur} min` : `${hhmm(a)} · ${x.dur} min`;
            return `<div class="bar ${on ? "flag" : ""} ${ev ? "ev" : ""} ${st === "new" ? "new" : isNext(x) ? "next" : ""}" style="left:${(a / 1440) * 100}%;width:${w}%" title="${esc(title)}"></div>`;
          })
          .join("")
      : "";
    const run = g ? g.slots.filter((x) => x.type !== "raw").reduce((a, x) => a + x.dur, 0) : 0;
    const legend =
      (f ? `<span><i></i>${esc(f.off_name || "Standard")}</span><span><i class="flag"></i>${esc(f.name)}</span>` : `<span><i></i>Slot</span>`) +
      (hasEvents ? `<span><i class="ev"></i>Sun event (today)</span>` : "");
    // Now: green row. Next: a green badge, only when nothing in this group runs now.
    const anyNow = !!g && g.slots.some((x) => isNow(x));
    const rows = g
      ? g.slots
          .map((x, i) => {
            const st = this._status(gi, x);
            const next = !anyNow && isNext(x);
            let tag = "";
            if (st === "new") tag = `<span class="tag orange">New</span>`;
            else if (st === "edited") tag = `<span class="tag orange">Edited</span>`;
            else if (isNow(x)) tag = `<span class="tag green">Now</span>`;
            else if (next) tag = `<span class="tag next">Next</span>`;
            const cls = st === "new" ? "new" : st ? "edited" : isNow(x) ? "now" : "";
            // Long-press or right-click on the row (not on its controls): Delete / Cancel.
            const menu =
              u.slotMenu === x.key
                ? `<div class="strip slotstrip"><button class="btn red" data-a="delSlot" data-k="${x.key}">Delete</button>
                  <button class="btn" data-a="slotCancel">Cancel</button></div>`
                : "";
            const wrap = (inner) =>
              `<div class="sitem ${i === g.slots.length - 1 ? "last" : ""}"><div class="slot ${cls}" data-hold="slotMenu" data-k="${x.key}">${inner}</div>${menu}</div>`;
            const on = f && x.flags.includes(f.id);
            const flagBtn = f
              ? `<button class="btn kind ${on ? "on" : ""}" data-a="flag" data-k="${x.key}" aria-pressed="${!!on}">${esc(on ? f.name : f.off_name || "Standard")}</button>`
              : "";
            if (x.type === "raw") {
              return wrap(`<span class="sun">${esc(x.start)} → ${esc(x.end)}</span>${tag}<span class="grow"></span>${flagBtn}`);
            }
            const open = u.menu && u.menu.kind === "dur" && u.menu.k === x.key;
            let startCell = `<input type="time" step="60" value="${hhmm(x.start)}" data-f="start" data-k="${x.key}" aria-label="Slot start">`;
            if (x.type === "event") {
              const evOpen = u.menu && u.menu.kind === "ev" && u.menu.k === x.key;
              const evOpts = evOpen
                ? `<div class="menu wide" data-menu><div class="seg">${EVENTS.map(
                    ([k, l]) => `<button class="opt ${k === x.ev ? "on" : ""}" data-a="setEv" data-k="${x.key}" data-v="${k}">${l}</button>`
                  ).join("")}</div>${[...new Set([...OFFSETS, x.off])]
                    .sort((a, b) => a - b)
                    .map((o) => `<button class="opt ${o === x.off ? "on" : ""}" data-a="setOff" data-k="${x.key}" data-v="${o}">${offLabel(o)}</button>`)
                    .join("")}</div>`
                : "";
              const short = `${EVENT_NAME[x.ev]}${x.off ? ` ${offLabel(x.off).replace(" min", "")}` : ""}`;
              startCell = `<div class="pick" data-menu><button class="pill ev ${evOpen ? "open" : ""}" data-a="evMenu" data-k="${x.key}" aria-label="Sun event and offset" title="About ${hhmm(this._est(x, sun))} today">☀ ${esc(short)}</button>${evOpts}</div>`;
            }
            const opts = open
              ? `<div class="menu" data-menu>${[...new Set([...DURATIONS, x.dur])]
                  .sort((a, b) => a - b)
                  .map((m) => `<button class="opt ${m === x.dur ? "on" : ""}" data-a="setDur" data-k="${x.key}" data-v="${m}">${durLabel(m)}</button>`)
                  .join("")}</div>`
              : "";
            return wrap(`${startCell}
              <div class="pick" data-menu><button class="pill dur ${open ? "open" : ""}" data-a="durMenu" data-k="${x.key}" aria-label="Duration">${durLabel(x.dur)}</button>${opts}</div>
              ${tag}<span class="grow"></span>${flagBtn}`);
          })
          .join("")
      : "";
    const diff = this._diff();
    const pending = dirty
      ? `<div class="pending"><div class="ptitle">Pending changes (${diff.length})</div>
        ${this._changedElsewhere ? `<div class="small orange">This schedule was changed elsewhere. Save overwrites it, Discard loads it.</div>` : ""}
        <div class="diff">${diff.map((l) => `<div>${esc(l)}</div>`).join("")}</div>
        <div class="row2"><button class="btn" data-a="discard">Discard changes</button>
        <button class="btn save" data-a="save" ${errs.length || this._saving ? "disabled" : ""}>${this._saving ? "Saving…" : `Save (${diff.length})`}</button></div></div>`
      : "";
    const yaml = u.yaml
      ? `<textarea id="yaml" readonly rows="8">${esc(this._yaml())}</textarea><button class="btn big" data-a="copy">Copy YAML</button>`
      : "";
    const noGroups = !g ? `<div class="empty">This schedule has no groups. Add one with Groups in the schedule list.</div>` : "";
    return `${this._header(s.name, "Schedule")}
      <div class="box edit">
        <div class="lbl">Groups</div><div class="chips">${chips}</div>${noGroups}
        ${
          g
            ? `<div class="lbl">Days</div><div class="days">${days}</div>
        <div class="lbl split"><span>24h timeline</span><span>Daily run ${Math.floor(run / 60)}h ${pad(run % 60)}m</span></div>
        <div class="tl" data-a="timeline">${bars}<div class="tlnow" style="left:${nowPct}%"></div></div>
        <div class="ticks"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>
        <div class="legend">${legend}</div>
        <div class="slots">${rows || `<div class="empty">No slots yet. Tap the timeline or add one below.</div>`}</div>`
            : ""
        }
      </div>
      ${
        g
          ? `<div class="row3"><button class="btn big dashed" data-a="addSlot">+ Time Slot</button><button class="btn big dashed" data-a="addEvent">+ Event Slot</button>
        <button class="btn big yamlbtn ${u.yaml ? "on" : ""}" data-a="yaml" aria-pressed="${!!u.yaml}">YAML</button></div>`
          : ""
      }
      ${yaml}
      ${errs.length ? `<div class="msg err">${esc(errs.join(" "))}</div>` : ""}
      ${pending}
      <div class="hint out">Tap the timeline to add a slot at that time. Long-press or right-click a slot to delete it. + Time Slot starts from now; + Event Slot follows sunrise or sunset. Changes are kept until you save.</div>`;
  }
}

const STYLE = `
:host { display:block; --sk-line: rgba(128,128,128,0.25); --sk-sep: rgba(128,128,128,0.18); --sk-btn: #9e9e9e;
  --sk-green: #4CAF50; --sk-green-bg: rgba(76,175,80,0.12); --sk-orange: #FFA500; --sk-orange-bg: rgba(255,165,0,0.12);
  --sk-red: #f44336; --sk-red-bg: rgba(244,67,54,0.12); --sk-card: var(--ha-card-background, var(--card-background-color, #fff));
  color: var(--primary-text-color); font-family: var(--ha-font-family-body, Roboto, Noto, sans-serif); }
* { box-sizing: border-box; }
.wrap { display:flex; flex-direction:column; gap:10px; }
button { font:inherit; color:inherit; cursor:pointer; -webkit-tap-highlight-color: transparent; }
button:focus-visible, input:focus-visible { outline:2px solid var(--sk-green); outline-offset:1px; }
input { font:inherit; font-size:14px; height:32px; padding:0 10px; border-radius:10px; border:1px solid rgba(128,128,128,0.4);
  background: var(--sk-card); color: var(--primary-text-color); min-width:0; }
input[type=time] { width:104px; padding:0 6px; font-variant-numeric: tabular-nums; }
.head { display:flex; align-items:center; gap:12px; padding:0 4px; }
.title { flex:1; display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; min-width:0; }
.title .t { font-size:18px; font-weight:500; }
.sub, .small { font-size:12px; color: var(--secondary-text-color); }
.green { color:#2e7d32 !important; } .orange { color:#b26a00 !important; } .strong { color: var(--primary-text-color) !important; }
.muted { color: var(--secondary-text-color); }
.box { background: var(--sk-card); border:1px solid var(--sk-line); border-radius:10px; }
.pad { padding:12px 16px; }
.list { padding:2px 12px; }
.form { padding:12px; display:flex; flex-direction:column; gap:8px; }
.edit { padding:10px 16px 16px; display:flex; flex-direction:column; gap:10px; }
.cols { display:flex; align-items:center; gap:12px; padding:8px 4px 4px; font-size:11px; color: var(--secondary-text-color); border-bottom:1px solid var(--sk-sep); }
.dotsp { width:10px; flex:none; } .grow { flex:1; min-width:0; } .pc { width:72px; text-align:center; } .oc { width:36px; text-align:center; }
.item { border-bottom:1px solid var(--sk-sep); } .item.last { border-bottom:none; }
.line { display:flex; align-items:center; gap:12px; padding:5px 4px; min-height:41px; }
.tap { cursor:pointer; user-select:none; -webkit-user-select:none; -webkit-touch-callout:none; }
.name { display:flex; flex-direction:column; gap:1px; font-size:14px; }
.chev { color: var(--sk-btn); font-size:16px; }
.line > .chev { margin-left:auto; font-size:18px; }
.dot { width:10px; height:10px; border-radius:50%; flex:none; border:1.5px solid rgba(128,128,128,0.6); }
.dot.on { background: var(--sk-green); border:none; }
.btn { height:32px; padding:0 14px; font-size:14px; border-radius:10px; border:1px solid var(--sk-btn); background: var(--sk-card);
  transition: background-color .15s; white-space:nowrap; }
.btn:active, .pill:active, .opt:active, .sw:active { background: rgba(128,128,128,0.18); }
.btn.big { height:40px; width:100%; }
.btn.dashed { border-style:dashed; color: var(--secondary-text-color); }
.btn.back { font-size:15px; font-weight:500; }
.btn.red { border-color: var(--sk-red); color: var(--sk-red); }
.btn.red.strong { background: var(--sk-red-bg); font-weight:500; }
.btn.choice { flex:1; border-color: rgba(128,128,128,0.35); color: var(--sk-btn); }
.btn.choice.on { border-color: var(--sk-green); background: var(--sk-green-bg); color: var(--primary-text-color); }
.btn.x { width:32px; padding:0; border-color: rgba(128,128,128,0.3); color: var(--secondary-text-color); }
.btn.save { border-color: var(--sk-green); background: var(--sk-green-bg); font-weight:500; }
.btn[disabled] { opacity:.6; cursor:default; }
.row1 { display:flex; gap:6px; align-items:center; } .row1.bottom { align-items:flex-end; gap:8px; }
.row2 { display:flex; gap:8px; } .row2 > * { flex:1; }
.addrow { gap:8px; } .addrow > .dashed { flex:1; } .btn.big.reorder { width:96px; flex:none; }
.btn.done { border-color: var(--sk-green); background: var(--sk-green-bg); font-weight:500; }
.arrows { display:flex; gap:6px; flex:none; } .rc { width:78px; text-align:center; }
.btn.arrow { width:36px; height:30px; padding:0; font-size:12px; } .btn.arrow[disabled] { opacity:.35; }
.row3 { display:flex; gap:8px; } .row3 > * { flex:1; min-width:0; } .row3 > .yamlbtn { flex:none; width:64px; padding:0; }
.yamlbtn.on { border-color: var(--sk-green); background: var(--sk-green-bg); }
.field { display:flex; flex-direction:column; gap:4px; font-size:12px; color: var(--secondary-text-color); }
.field.center { align-items:center; }
.lbl { font-size:11px; color: var(--secondary-text-color); }
.lbl.split { display:flex; justify-content:space-between; }
.hint { font-size:12px; color: var(--secondary-text-color); } .hint.out { padding:4px 12px; }
.ptitle { font-size:14px; font-weight:500; color: var(--primary-text-color); }
.strip { display:flex; gap:8px; padding:0 4px 10px 26px; flex-wrap:wrap; }
.confirm { display:flex; align-items:center; gap:8px; margin:0 0 10px 26px; padding:8px 10px; border:1px solid var(--sk-red);
  background: rgba(244,67,54,0.06); border-radius:10px; font-size:13px; color: var(--sk-red); }
.confirm span { flex:1; }
.panel { margin:0 0 10px 26px; padding:10px; border:1px solid rgba(128,128,128,0.35); border-radius:10px; display:flex; flex-direction:column; gap:8px; }
.gbox { border:1px solid var(--sk-line); border-radius:10px; padding:8px; display:flex; flex-direction:column; gap:6px; }
.gbox input { flex:1; }
.days { display:flex; gap:6px; }
.day { flex:1; height:30px; padding:0; font-size:13px; border-radius:10px; border:1px solid rgba(128,128,128,0.3); color: var(--sk-btn);
  display:flex; align-items:center; justify-content:center; background: var(--sk-card); }
.day.on { border-color: var(--sk-green); background: var(--sk-green-bg); color: var(--primary-text-color); }
.day.taken { background: rgba(128,128,128,0.12); }
.day.ro { flex:none; width:40px; height:32px; }
.chips { display:flex; gap:6px; flex-wrap:wrap; }
.chip { font-size:13px; padding:0 12px; border-color: rgba(128,128,128,0.35); }
.chip.on { border-color: var(--sk-green); background: var(--sk-green-bg); font-weight:500; }
.pick { position:relative; flex:none; }
.pill { display:flex; align-items:center; justify-content:center; width:72px; height:30px; margin:0; padding:0; line-height:1;
  font-size:13px; border:1px solid rgba(128,128,128,0.4); border-radius:10px; background: var(--sk-card); transition: background-color .15s; }
.pill.open { border-color: var(--sk-green); }
/* Priority in the schedule list: no border, like time and duration in the slots */
.line .pill:not(.open) { border-color: transparent; }
.pill.dur { width:84px; font-size:14px; }
.pill.ev { width:104px; font-size:12px; white-space:nowrap; justify-content:flex-start; padding:0 6px; }
.menu.wide { right:auto; min-width:150px; }
.seg { display:flex; gap:2px; padding-bottom:4px; margin-bottom:2px; border-bottom:1px solid var(--sk-sep); }
.menu { position:absolute; top:34px; left:0; right:0; z-index:5; background: var(--sk-card); border:1px solid rgba(128,128,128,0.35);
  border-radius:10px; padding:4px; display:flex; flex-direction:column; gap:2px; box-shadow:0 4px 12px rgba(0,0,0,0.12); max-height:260px; overflow:auto; }
.opt { display:flex; align-items:center; justify-content:center; width:100%; margin:0; height:28px; padding:0; line-height:1; font-size:13px;
  border:1px solid transparent; border-radius:8px; background:transparent; }
.opt.on { border-color: var(--sk-green); background: var(--sk-green-bg); font-weight:500; }
.sw { position:relative; width:36px; height:20px; flex:none; border-radius:10px; padding:0; border:1px solid rgba(128,128,128,0.6); background:transparent; }
.sw span { position:absolute; top:3px; left:3px; width:12px; height:12px; border-radius:50%; background: var(--switch-unchecked-button-color, #616161); transition:left .2s; }
.sw.on { border-color: var(--sk-green); background: var(--sk-green-bg); }
.sw.on span { left:19px; background: var(--sk-green); }
.tl { position:relative; height:32px; border-radius:10px; border:1px solid var(--sk-line); background: var(--secondary-background-color, rgba(127,127,127,.08)); cursor:copy; }
.bar { position:absolute; top:5px; bottom:5px; border-radius:2px; background: var(--sk-green); pointer-events:none; }
.bar.flag { background: var(--sk-orange); }
.bar.ev { background-image: repeating-linear-gradient(135deg, rgba(255,255,255,0.45) 0 3px, transparent 3px 6px); }
.bar.next { outline:2px solid var(--sk-green); outline-offset:1px; }
.bar.new { outline:2px solid var(--primary-text-color); outline-offset:1px; top:2px; bottom:2px; }
.tlnow { position:absolute; top:-4px; bottom:-4px; width:2px; background: var(--error-color, #f44336); pointer-events:none; }
.ticks { display:flex; justify-content:space-between; font-size:11px; color: var(--secondary-text-color); margin-top:-6px; }
.legend { display:flex; gap:14px; font-size:12px; color: var(--secondary-text-color); }
.legend span { display:flex; align-items:center; gap:5px; }
.legend i { width:10px; height:10px; border-radius:3px; background: var(--sk-green); }
.legend i.flag { background: var(--sk-orange); }
.legend i.ev { background: var(--sk-btn); background-image: repeating-linear-gradient(135deg, rgba(255,255,255,0.55) 0 2px, transparent 2px 4px); }
/* Slots: a list like the schedules list, rows split by a line */
.slots { display:flex; flex-direction:column; margin-top:-4px; }
.sitem { border-bottom:1px solid var(--sk-sep); } .sitem.last { border-bottom:none; }
.slot { display:flex; align-items:center; gap:6px; padding:5px 6px; user-select:none; -webkit-user-select:none; -webkit-touch-callout:none; }
.slot input, .slot .pill:not(.open) { border-color: transparent; }
.slot.now, .slot.new, .slot.edited { --sk-pill-bg: transparent; }
.slot input, .slot .pill { background: var(--sk-pill-bg, var(--sk-card)); }
.slotstrip { padding:4px 6px 10px; }
/* Now: green, clearly; Next: only a lighter hint */
.slot.now { background: rgba(76,175,80,0.16); }
.slot.new { background: rgba(255,165,0,0.12); }
.slot.edited { background: rgba(255,165,0,0.06); }
.sun { font-size:14px; }
/* Every control in a slot row is 30px tall, so they line up */
.slot input, .slot .btn, .slot .pill { height:30px; }
.tag { font-size:11px; font-weight:500; }
.tag.green { color:#2e7d32; }
.tag.next { color:#fff; background: var(--sk-green); border-radius:6px; padding:2px 6px; } .tag.orange { color:#b26a00; }
.kind { width:88px; padding:0; font-size:12px; border-color: rgba(128,128,128,0.35); color: var(--secondary-text-color); }
.kind.on { border-color: var(--sk-orange); background: var(--sk-orange-bg); color: var(--primary-text-color); }
.empty { font-size:13px; color: var(--secondary-text-color); padding:12px 4px; text-align:center; }
.msg { font-size:13px; padding:8px 10px; border-radius:10px; }
.msg.err { color: var(--sk-red); background: rgba(244,67,54,0.1); }
.msg.warn { color:#b26a00; background: var(--sk-orange-bg); }
.msg.ok { color:#2e7d32; background: var(--sk-green-bg); }
.msg.info { color: var(--secondary-text-color); background: rgba(127,127,127,.1); }
.pending { border:1px solid var(--sk-orange); background: var(--sk-card); border-radius:10px; padding:12px; display:flex; flex-direction:column; gap:8px; }
.diff { font-size:13px; font-family: var(--code-font-family, monospace); color: var(--secondary-text-color); display:grid; gap:2px; }
textarea { width:100%; font-family: var(--code-font-family, monospace); font-size:11px; border-radius:10px; border:1px solid rgba(128,128,128,0.35);
  background: var(--secondary-background-color, transparent); color: var(--primary-text-color); padding:8px; resize:vertical; }
@media (prefers-reduced-motion: reduce) { .sw span, .btn, .pill { transition:none; } }
`;

if (!customElements.get("skedha-card")) {
  customElements.define("skedha-card", SkedHACard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "skedha-card",
    name: "SkedHA",
    description: "Categories, schedules and slots of SkedHA.",
    preview: false,
  });
  console.info(`%c SkedHA card %c ${CARD_VERSION} `, "background:#4CAF50;color:#fff", "");
}
