/* SpoolDesk – globale Helfer, Alpine-Stores und Seiten-Komponenten */
"use strict";

// ------------------------------------------------------------------ Helfer
async function api(method, url, body, { raw = false } = {}) {
  const opts = { method, headers: {}, credentials: "same-origin" };
  if (body instanceof FormData) {
    opts.body = body;
  } else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("Nicht angemeldet");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (raw) return { status: res.status, ok: res.ok, data };
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join(", ");
    throw new Error(msg || `Fehler ${res.status}`);
  }
  return data;
}

function swatch(s) {
  if (!s) return "";
  const colors = (s.color_hexes && s.color_hexes.length > 1) ? s.color_hexes : null;
  if (colors) return `background: linear-gradient(135deg, ${colors.map((c) => "#" + c).join(", ")})`;
  if (s.color_hex) return `background: #${s.color_hex}`;
  return "background: repeating-linear-gradient(45deg, #52525b33 0 8px, transparent 8px 16px)";
}

function spoolTitle(s) {
  if (!s) return "";
  if (s.placeholder) return "Leerspule (leer gekauft)";
  const name = s.name || "";
  const material = s.material || "";
  // Name enthält das Material schon ("PLA Pure Baby Blue") → nicht doppelt anzeigen
  if (material && name.toLowerCase().startsWith(material.toLowerCase())) return name;
  return [material, name].filter(Boolean).join(" ") || `Spule ${s.id}`;
}

function fmtWeight(w) {
  if (w === null || w === undefined) return "–";
  return `${Math.round(w).toLocaleString("de-DE")} g`;
}
function fmtPrice(p) {
  if (p === null || p === undefined || p === "") return "–";
  return Number(p).toLocaleString("de-DE", { style: "currency", currency: "EUR" });
}
function toDate(v) {
  if (v === null || v === undefined) return null;
  return typeof v === "number" ? new Date(v * 1000) : new Date(v);
}
function fmtDate(v) {
  const d = toDate(v);
  return d ? d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }) : "–";
}
function fmtDateTime(v) {
  const d = toDate(v);
  return d ? d.toLocaleString("de-DE", { day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "–";
}
function fmtTime(v) {
  const d = toDate(v);
  return d ? d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}
function fmtDay(v) {
  const d = toDate(v);
  if (!d) return "";
  const today = new Date(); const y = new Date(); y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Heute";
  if (d.toDateString() === y.toDateString()) return "Gestern";
  return d.toLocaleDateString("de-DE", { weekday: "long", day: "2-digit", month: "long", year: "numeric" });
}

const SOURCE_LABELS = { scale: "Waage", tool: "Tool", telegram: "Telegram", other: "Andere", system: "System" };
function sourceLabel(s) { return SOURCE_LABELS[s] || s; }
function sourceDot(s) {
  return { scale: "bg-violet-500", tool: "bg-sky-500", telegram: "bg-cyan-500", other: "bg-zinc-400", system: "bg-zinc-600" }[s] || "bg-zinc-400";
}

// Leerspulen: "Standard 4, 12 · ABS/ASA 17"
const REEL_TYPE_LABELS = { standard: "Standard", abs_asa: "ABS/ASA" };
function reelTypeOfMaterial(material) {
  const m = (material || "").trim().toUpperCase();
  return m.startsWith("ABS") || m.startsWith("ASA") ? "abs_asa" : "standard";
}
function reelSummary(list) {
  if (!list || !list.length) return "";
  return ["standard", "abs_asa"].map((t) => {
    const nums = list.filter((r) => r.reel_type === t).map((r) => r.number);
    return nums.length ? `${REEL_TYPE_LABELS[t]} ${nums.join(", ")}` : "";
  }).filter(Boolean).join(" · ");
}

const ACTION_LABELS = {
  added: "Spule angelegt", updated: "Spule geändert", deleted: "Spule gelöscht",
  tag_read: "Tag gelesen", tag_write_ok: "Tag zugeordnet", tag_write_failed: "Tag zuordnen fehlgeschlagen",
  prompt_sent: "Telegram: Frage gesendet", answered: "Telegram: beantwortet",
  connected: "Verbunden", disconnected: "Verbindung weg", field_created: "Extra-Feld angelegt",
  core_on: "Stammsortiment an", core_off: "Stammsortiment aus", min_changed: "Mindestbestand geändert",
  extra_changed: "Extrafelder geändert", low: "Unter Mindestbestand", notified: "Nachkauf gemeldet",
  ordered: "Als bestellt markiert", reopened: "Bestellung zurückgenommen", later: "Nachkauf: später",
  done: "Nachkauf erledigt", tare: "Waage tariert",
  plug_on: "Steckdose an", plug_off: "Steckdose aus",
};
const HISTORY_KIND_LABELS = { stock: "Bestand", reorder: "Nachkauf", unpack: "Auspack-Frage" };
function historyTitle(e) {
  if (e.kind === "spool") {
    const base = ACTION_LABELS[e.action] || e.action;
    return e.message ? `${base} – ${e.message}` : base;
  }
  if (e.kind === "telegram") return e.message || ACTION_LABELS[e.action] || e.action;
  if (HISTORY_KIND_LABELS[e.kind]) return e.message || ACTION_LABELS[e.action] || e.action;
  const who = e.kind === "scale" ? "Waage" : "Spoolman";
  if (e.action === "connected" || e.action === "disconnected") return e.message || `${who}: ${ACTION_LABELS[e.action]}`;
  return e.message || ACTION_LABELS[e.action] || e.action;
}

const FIELD_LABELS = { remaining_weight: "Restgewicht", location: "Nummer", verpackt: "Verpackt", archived: "Archiviert", nfc_id: "NFC-Tag", leerspule: "Leerspule" };
const OTHER_LABELS = { comment: "Kommentar", price: "Preis", lot_nr: "Charge", initial_weight: "Startgewicht", spool_weight: "Leergewicht", filament: "Filament" };
function fmtVal(field, v) {
  if (v === null || v === undefined || v === "") return "–";
  if (field === "remaining_weight") return fmtWeight(v);
  if (typeof v === "boolean") return v ? "ja" : "nein";
  return String(v);
}
function diffLines(e) {
  if (!e.diff) return [];
  const lines = [];
  for (const [field, [a, b]] of Object.entries(e.diff.fields || {})) {
    if (e.action === "added") { if (b !== null && b !== "" && b !== false) lines.push(`${FIELD_LABELS[field] || field}: ${fmtVal(field, b)}`); continue; }
    let line = `${FIELD_LABELS[field] || field}: ${fmtVal(field, a)} → ${fmtVal(field, b)}`;
    if (field === "remaining_weight" && typeof a === "number" && typeof b === "number") {
      const d = Math.round(b - a);
      line += ` (${d > 0 ? "+" : ""}${d} g)`;
    }
    lines.push(line);
  }
  if ((e.diff.other || []).length) lines.push("Außerdem: " + e.diff.other.map((o) => OTHER_LABELS[o] || o).join(", "));
  return lines;
}

function toast(message, type = "info", ms = 4500) {
  if (window.Alpine) Alpine.store("toast").show(message, type, ms);
}

// ------------------------------------------------------------------ Bestand
const STOCK_STATUS_CLASS = {
  ok: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400",
  low: "bg-rose-500/15 text-rose-600 dark:text-rose-400",
  ordered: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  inactive: "bg-zinc-500/15 text-zinc-500 dark:text-zinc-400",
};
const STOCK_CATEGORIES = [["open", "offen"], ["packed", "verpackt"], ["unlabeled", "unbeschriftet"]];
function chipText(c) {
  const parts = [c.number ? "#" + c.number : "ohne Nr."];
  if (c.category !== "packed" || c.remaining_weight === null) parts.push(c.remaining_weight === null ? "? g" : fmtWeight(c.remaining_weight));
  parts.push(c.needs_tag ? "Tag fehlt" : c.category_label);
  return parts.join(" · ");
}
function chipClass(c) {
  return { open: "border-emerald-500/40", packed: "border-sky-500/40", unlabeled: "border-amber-500/40" }[c.category] || "";
}
function breakdown(item) {
  return STOCK_CATEGORIES.filter(([k]) => item.counts[k].n)
    .map(([k, label]) => `${item.counts[k].n} ${label} (${fmtWeight(item.counts[k].g)})`).join(" · ") || "keine aktiven Spulen";
}
// In die Zwischenablage – navigator.clipboard gibt es nur unter HTTPS/localhost, sonst execCommand
async function copyText(text, label = "Kopiert") {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      if (!ok) throw new Error("copy");
    }
    toast(`${label}: ${text}`, "success", 2500);
  } catch (e) { toast("Kopieren nicht möglich – bitte manuell markieren", "warn"); }
}
function lsGet(key, fallback) {
  try { const raw = localStorage.getItem(key); return raw ? JSON.parse(raw) : fallback; } catch (e) { return fallback; }
}
function lsSet(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {} }

// Gemeinsame Filterleiste (Bestand und Spulen): Hersteller, Material und dynamische Filter für alle Extrafelder
// der Entität aus GET /api/fields/{entity} – neue Felder in Spoolman erscheinen ohne Codeänderung.
// Items brauchen vendor, material und extra (dekodierte Extra-Werte).
function createFilters(storageKey, entity) {
  const saved = lsGet(storageKey, {});
  return {
    entity, fields: [], open: false,
    vendors: saved.vendors || [], materials: saved.materials || [], ex: saved.ex || {},
    async load() {
      let fields = [];
      try { fields = (await api("GET", `/api/fields/${entity}`)).fields.filter((f) => !f.internal); } catch (e) { fields = []; }
      for (const f of fields) if (!this.ex[f.key]) this.ex[f.key] = this.blank();
      this.fields = fields;
    },
    blank() { return { bool: "", values: [], min: "", max: "", text: "", from: "", to: "" }; },
    save() { lsSet(storageKey, { vendors: this.vendors, materials: this.materials, ex: this.ex }); },
    options(items, prop) {
      return [...new Set(items.map((i) => i[prop]).filter(Boolean))].sort((a, b) => a.localeCompare(b, "de"));
    },
    toggle(list, value) {
      const i = list.indexOf(value);
      if (i >= 0) list.splice(i, 1); else list.push(value);
      this.save();
    },
    choiceLabel(f, c) { return (f.choice_labels && f.choice_labels[c]) || c; },
    isActive(f) {
      const x = this.ex[f.key];
      if (!x) return false;
      return { bool: !!x.bool, choice: x.values.length > 0, number: x.min !== "" || x.max !== "",
        range: x.min !== "" || x.max !== "", text: !!x.text.trim(), date: !!(x.from || x.to) }[f.filter] || false;
    },
    activeCount() { return this.vendors.length + this.materials.length + this.fields.filter((f) => this.isActive(f)).length; },
    reset() {
      this.vendors = []; this.materials = [];
      for (const f of this.fields) this.ex[f.key] = this.blank();
      this.save();
    },
    matches(item) {
      if (this.vendors.length && !this.vendors.includes(item.vendor)) return false;
      if (this.materials.length && !this.materials.includes(item.material)) return false;
      const extra = item.extra || {};
      for (const f of this.fields) {
        if (!this.isActive(f)) continue;
        const x = this.ex[f.key], v = extra[f.key];
        const num = (t) => (t === "" || t === null || t === undefined ? null : Number(String(t).replace(",", ".")));
        if (f.filter === "bool") { if ((x.bool === "yes") !== (v === true)) return false; }
        else if (f.filter === "choice") {
          const have = Array.isArray(v) ? v : (v === null || v === undefined ? [] : [v]);
          if (!have.some((c) => x.values.includes(c))) return false;
        } else if (f.filter === "number") {
          if (typeof v !== "number") return false;
          const lo = num(x.min), hi = num(x.max);
          if (lo !== null && v < lo) return false;
          if (hi !== null && v > hi) return false;
        } else if (f.filter === "range") {
          // Bereich [a, b] passt, wenn er sich mit von/bis überschneidet (null = offen)
          if (!Array.isArray(v)) return false;
          const a = v[0] ?? -Infinity, b = v[1] ?? Infinity, lo = num(x.min) ?? -Infinity, hi = num(x.max) ?? Infinity;
          if (a > hi || b < lo) return false;
        } else if (f.filter === "text") {
          if (v === null || v === undefined || !String(v).toLowerCase().includes(x.text.trim().toLowerCase())) return false;
        } else if (f.filter === "date") {
          if (typeof v !== "string") return false;
          const d = v.slice(0, 10);
          if (x.from && d < x.from) return false;
          if (x.to && d > x.to) return false;
        }
      }
      return true;
    },
  };
}

// Nummernvorschlag inkl. Rückfrage "Refill oder mit Spule?" für Altbestand
const numbers = {
  async askRefill(s) {
    const v = await Alpine.store("choice").ask({
      title: "Refill oder mit Spule?",
      message: `${spoolTitle(s)} (${s.vendor || "ohne Hersteller"}): Kam das Filament als Refill (ohne Spule) oder mit eigener Spule?\nRefills bekommen bevorzugt die Nummer einer passenden Leerspule.`,
      options: [{ value: "refill", label: "Refill (ohne Spule)", primary: true },
        { value: "spool", label: "Mit Spule" }],
    });
    if (!v) return null;
    const r = await api("POST", `/api/spools/${s.id}/refill`, { refill: v === "refill" });
    window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
    return r.spool;
  },
  // → { spool, suggestion, reels, next }
  async suggest(s) {
    let r = await api("GET", `/api/next-number?spool_id=${s.id}`);
    if (r.suggestion && r.suggestion.refill_unknown) {
      const updated = await numbers.askRefill(s);
      if (updated) { s = { ...s, ...updated }; r = await api("GET", `/api/next-number?spool_id=${s.id}`); }
    }
    return { spool: s, suggestion: r.suggestion, reels: r.free_empty_reels, next: r.next_number };
  },
  // Refills bekommen keinen Vorschlag: die Nummer steht auf der Leerspule und wird von Hand eingegeben, damit eine
  // verwechselte Spule auffällt
  manual(suggestion) { return !!(suggestion && suggestion.refill === true); },
  reelFor(reels, number) { return (reels || []).find((r) => r.number === number) || null; },
  // POST /number; beantwortet "Refill oder mit Spule?" bei Bedarf und versucht es einmal erneut
  async post(s, body) {
    let r = await api("POST", `/api/spools/${s.id}/number`, body, { raw: true });
    if (r.status === 409 && r.data && r.data.reason === "refill_unknown") {
      const updated = await numbers.askRefill(s);
      if (!updated) return { status: 499, ok: false, data: null };
      r = await api("POST", `/api/spools/${s.id}/number`, { ...body, refill: updated.refill }, { raw: true });
    }
    return r;
  },
  async confirmDissolve(rc, number, s) {
    return Alpine.store("confirm").ask({
      title: `Leerspule #${number} auflösen?`,
      message: `${rc.detail}.\nAusnahme: Die Leerspule wird aufgelöst und ${spoolTitle(s)} bekommt trotzdem die Nummer ${number}. Der Tag der Leerspule muss danach neu zugeordnet werden.`,
      confirmText: "Leerspule auflösen & Nummer übernehmen", danger: true,
    });
  },
};

// Aktionen, die von mehreren Seiten aus genutzt werden
const actions = {
  async unpack(s) {
    const ok = await Alpine.store("confirm").ask({
      title: `Spule ${s.number ? "#" + s.number : ""} auspacken?`,
      message: `${spoolTitle(s)} (${s.vendor}) wird als „Im Einsatz“ markiert.`,
      confirmText: "Auspacken",
    });
    if (!ok) return null;
    try {
      const r = await api("POST", `/api/spools/${s.id}/unpack`);
      toast(`Spule ${s.number ? "#" + s.number : ""} ausgepackt`, "success");
      window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
      return r.spool;
    } catch (e) { toast(e.message, "error"); return null; }
  },
  // Archivieren mit zwei Wegen. Liefert true (Leerspule behalten), false (Spule weg) oder null (abgebrochen).
  async askArchiveMode(s, note = "") {
    const num = s.number ? "#" + s.number : "";
    const type = REEL_TYPE_LABELS[s.spulentyp || reelTypeOfMaterial(s.material)];
    const options = [];
    if (s.number) {
      options.push({ value: "keep", label: "Leer – Leerspule behalten", primary: true,
        hint: `Nr. ${s.number} nur für Refill ${type} (Tag + Beutel bleiben an der Spule)` });
    }
    options.push({ value: "gone", label: "Spule weg – Nummer wird frei", danger: true,
      hint: s.number ? `Nr. ${s.number} ist danach normal vergebbar` : "Spule hat keine Nummer" });
    const v = await Alpine.store("choice").ask({
      title: `Spule ${num} archivieren?`,
      message: `${spoolTitle(s)} (${s.vendor || "ohne Hersteller"}) gilt danach als leer. Die NFC-ID der Spule wird geleert.` + (note ? "\n" + note : ""),
      options,
    });
    return v === null ? null : v === "keep";
  },
  async archive(s) {
    const keep = await actions.askArchiveMode(s);
    if (keep === null) return null;
    try {
      const r = await api("POST", `/api/spools/${s.id}/archive`, { confirm: true, keep_reel: keep });
      toast(keep && r.spool.is_empty_reel_free
        ? `Archiviert – Nr. ${s.number} ist jetzt Leerspule (${r.spool.spulentyp_label}), nur für Refill`
        : `Spule archiviert${s.number ? " – Nummer " + s.number + " ist frei" : ""}`, "success", 6000);
      window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
      Alpine.store("detail").close();
      return r.spool;
    } catch (e) { toast(e.message, "error"); return null; }
  },
  async dissolveReel(s) {
    const ok = await Alpine.store("confirm").ask({
      title: `Leerspule #${s.number} auflösen?`,
      message: `Z. B. wenn die Spule kaputt ist oder verschenkt wurde. Nr. ${s.number} ist danach frei und wird normal vergeben.\nEin vorhandener Tag zeigt weiter auf die alte Spule – bei Wiederverwendung neu zuordnen.`,
      confirmText: "Leerspule auflösen", danger: true,
    });
    if (!ok) return null;
    try {
      await api("POST", `/api/empty-reels/${s.id}/dissolve`, { confirm: true });
      toast(`Leerspule #${s.number} aufgelöst – Nummer ist frei`, "success");
      window.dispatchEvent(new CustomEvent("spool-updated", { detail: { ...s, is_empty_reel_free: false } }));
      Alpine.store("detail").close();
      return true;
    } catch (e) { toast(e.message, "error"); return null; }
  },
  // Refill auf eine freie Leerspule setzen: Refill wählen → Nummer übernehmen → Tag sofort zuordnen
  async fillReel(reel) {
    const label = reel.reel_type_label || REEL_TYPE_LABELS[reel.reel_type];
    const s = await Alpine.store("picker").choose({
      title: `Welches Refill kommt auf Leerspule #${reel.number}?`,
      hint: `Nur unbeschriftete Refills vom Typ ${label}.`,
      states: "unbeschriftet",
      filter: (x) => x.refill === true && !x.number && x.spulentyp === reel.reel_type,
      empty: `Keine unbeschrifteten Refills vom Typ ${label}. Neue Refills kommen über den KI-Import (Schalter „Refill“); ` +
        "Altbestand erscheint hier erst, wenn er als Refill markiert ist (Nummer vergeben → „Refill oder mit Spule?“).",
    });
    if (!s) return null;
    const ok = await Alpine.store("confirm").ask({
      title: `Nr. ${reel.number} an dieses Refill vergeben?`,
      message: `${spoolTitle(s)} (${s.vendor || "ohne Hersteller"}) bekommt die Nummer der Leerspule #${reel.number}.\nDanach wird der Tag gleich dem Refill zugeordnet.`,
      confirmText: "Vergeben & Tag zuordnen",
    });
    if (!ok) return null;
    try {
      const r = await api("POST", `/api/spools/${s.id}/number`, { number: reel.number });
      toast(`Nr. ${reel.number} an ${spoolTitle(r.spool)} vergeben`, "success");
      window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
      if (!Alpine.store("status").scale.online) return actions.promptTag(r.spool, { takeover: true });
      return actions.writeTag(r.spool);
    } catch (e) { toast(e.message, "error"); return null; }
  },
  async fillReelByNumber() {
    const reel = await Alpine.store("reelPick").choose();
    if (reel) return actions.fillReel(reel);
    return null;
  },
  number(s, opts = {}) { return Alpine.store("numberDlg").show(s, opts); },
  async writeTag(s, opts = {}) {
    if (!Alpine.store("status").scale.online) {
      toast("Waage ist offline – bitte einschalten und verbinden.", "warn");
      return null;
    }
    return Alpine.store("writer").start(s, opts);
  },
  details(s) { Alpine.store("detail").show(s.id); },
  // Nach dem Vergeben einer Nummer: zum Zuordnen des Tags auffordern. Bei einer Übernahme zeigt der
  // vorhandene Tag noch auf die archivierte Spule und MUSS neu zugeordnet werden.
  async promptTag(s, { takeover = false } = {}) {
    const num = s.number ? "#" + s.number : "";
    if (!Alpine.store("status").scale.online) {
      toast(takeover
        ? `Wichtig: Der Tag ${num} zeigt noch auf die archivierte Spule. Bitte neu zuordnen, sobald die Waage an ist (Details → Tag zuordnen).`
        : `Spule ${num} hat noch keinen Tag – später über „Tag zuordnen“ nachholen (Waage offline).`, "warn", 9000);
      return null;
    }
    const ok = await Alpine.store("confirm").ask({
      title: takeover ? `Tag ${num} jetzt neu zuordnen?` : `Tag für ${num} zuordnen?`,
      message: takeover
        ? `Der vorhandene Tag mit der Nummer ${s.number} gehört noch zur archivierten Spule. Leg ihn auf die Waage, dann wird er ${spoolTitle(s)} zugeordnet.`
        : `${spoolTitle(s)} hat noch keinen NFC-Tag. Tag jetzt auf die Waage legen und zuordnen?`,
      confirmText: "Tag zuordnen", cancelText: "Später",
    });
    if (!ok) {
      if (takeover) toast(`Achtung: Tag ${num} zeigt weiterhin auf die archivierte Spule.`, "warn", 7000);
      return null;
    }
    return actions.writeTag(s);
  },
};

// ------------------------------------------------------------------ Stores
document.addEventListener("alpine:init", () => {
  Alpine.store("ui", {
    more: false,
    dark: document.documentElement.classList.contains("dark"),
    toggleTheme() {
      this.dark = !this.dark;
      document.documentElement.classList.toggle("dark", this.dark);
      try { localStorage.setItem("theme", this.dark ? "dark" : "light"); } catch (e) {}
    },
  });

  Alpine.store("toast", {
    items: [], seq: 0,
    show(message, type = "info", ms = 4500) {
      const id = ++this.seq;
      this.items.push({ id, message, type });
      if (this.items.length > 4) this.items.shift();
      setTimeout(() => this.dismiss(id), ms);
    },
    dismiss(id) { this.items = this.items.filter((t) => t.id !== id); },
  });

  Alpine.store("confirm", {
    open: false, title: "", message: "", confirmText: "OK", cancelText: "Abbrechen", danger: false, _resolve: null,
    ask({ title, message = "", confirmText = "OK", cancelText = "Abbrechen", danger = false }) {
      if (this._resolve) this._resolve(false);
      Object.assign(this, { title, message, confirmText, cancelText, danger, open: true });
      return new Promise((resolve) => { this._resolve = resolve; });
    },
    answer(v) {
      this.open = false;
      if (this._resolve) { const r = this._resolve; this._resolve = null; r(v); }
    },
  });

  // Auswahl mit mehreren Optionen: ask({ title, message, options: [{ value, label, hint, primary, danger }] })
  Alpine.store("choice", {
    open: false, title: "", message: "", options: [], cancelText: "Abbrechen", _resolve: null,
    ask({ title, message = "", options = [], cancelText = "Abbrechen" }) {
      if (this._resolve) this._resolve(null);
      Object.assign(this, { title, message, options, cancelText, open: true });
      return new Promise((resolve) => { this._resolve = resolve; });
    },
    answer(v) {
      this.open = false;
      if (this._resolve) { const r = this._resolve; this._resolve = null; r(v); }
    },
  });

  // Freie Leerspule per Nummer wählen (Waage: leerer/unbekannter Tag → "Refill auf Leerspule")
  Alpine.store("reelPick", {
    open: false, reels: [], number: null, error: "", loading: false, _resolve: null,
    async choose() {
      Object.assign(this, { open: true, reels: [], number: null, error: "", loading: true });
      try { this.reels = (await api("GET", "/api/next-number")).free_empty_reels; } catch (e) { toast(e.message, "error"); }
      this.loading = false;
      return new Promise((resolve) => { this._resolve = resolve; });
    },
    pick(n) {
      const reel = this.reels.find((r) => r.number === Number(n));
      if (!reel) { this.error = `Nr. ${n} ist keine freie Leerspule.`; return; }
      this.close(reel);
    },
    close(v = null) {
      this.open = false;
      if (this._resolve) { const r = this._resolve; this._resolve = null; r(v); }
    },
  });

  Alpine.store("status", {
    scale: { mode: "filaman", online: false, tag: { state: "none" }, ip: "", weight: null },
    spoolman: { online: false },
    telegram: { state: "off" },
    reorder: { low: 0, ordered: 0 },
    plug: { configured: false, on: null, name: "", error: "" },
    sse: null,
    init() { if (!document.body.dataset.auth) this.connect(); },
    connect() {
      if (this.sse) this.sse.close();
      const es = new EventSource("/api/events");
      this.sse = es;
      es.addEventListener("scale_status", (ev) => {
        const prev = this.scale;
        this.scale = JSON.parse(ev.data);
        window.dispatchEvent(new CustomEvent("scale-status", { detail: { prev, now: this.scale } }));
      });
      es.addEventListener("scale_weight", (ev) => { this.scale.weight = JSON.parse(ev.data); });
      es.addEventListener("spoolman_status", (ev) => { this.spoolman = JSON.parse(ev.data); });
      es.addEventListener("spool_changed", (ev) => window.dispatchEvent(new CustomEvent("spool-changed", { detail: JSON.parse(ev.data) })));
      es.addEventListener("history", (ev) => window.dispatchEvent(new CustomEvent("history-entry", { detail: JSON.parse(ev.data) })));
      es.addEventListener("write_progress", (ev) => Alpine.store("writer").progress(JSON.parse(ev.data)));
      es.addEventListener("inventory", (ev) => window.dispatchEvent(new CustomEvent("inventory-state", { detail: JSON.parse(ev.data) })));
      es.addEventListener("telegram_status", (ev) => { this.telegram = JSON.parse(ev.data); });
      es.addEventListener("plug_status", (ev) => { this.plug = JSON.parse(ev.data); });
      es.addEventListener("reorder", (ev) => { this.reorder = JSON.parse(ev.data); });
      es.addEventListener("filament_changed", (ev) => window.dispatchEvent(new CustomEvent("filament-changed", { detail: JSON.parse(ev.data) })));
      es.onerror = () => { /* Browser verbindet selbst neu (retry: 3000) */ };
    },
    async connectScale() {
      if (this.scale.online) { toast(`Waage ist online (${this.scale.ip})`, "success"); return; }
      if (this.scale.mode === "device") { toast("Waage einschalten – sie verbindet sich von selbst.", "info"); return; }
      toast("Verbinde mit der Waage …");
      try {
        const st = await api("POST", "/api/scale/connect");
        this.scale = st;
        toast(st.online ? "Waage verbunden" : "Waage nicht erreichbar – ist sie eingeschaltet?", st.online ? "success" : "warn");
      } catch (e) { toast(e.message, "error"); }
    },
    async connectSpoolman() {
      if (this.spoolman.online) { toast(`Spoolman ist online (v${this.spoolman.version})`, "success"); return; }
      toast("Verbinde mit Spoolman …");
      try {
        const st = await api("POST", "/api/spoolman/reconnect");
        this.spoolman = st;
        toast(st.online ? "Spoolman verbunden" : `Spoolman nicht erreichbar: ${st.error || ""}`, st.online ? "success" : "warn");
      } catch (e) { toast(e.message, "error"); }
    },
  });

  Alpine.store("numberDlg", {
    open: false, spool: null, number: null, suggested: null, suggestion: null, packed: true, conflict: null,
    reelConflict: null, reels: [], busy: false, _resolve: null,
    get manual() { return numbers.manual(this.suggestion); },
    get matchedReel() { return numbers.reelFor(this.reels, this.number); },
    async show(s, { packed } = {}) {
      this.spool = s; this.conflict = null; this.reelConflict = null; this.suggestion = null; this.busy = false;
      this.packed = packed !== undefined ? packed : (s.has_packed_flag ? s.packed : true);
      this.number = s.number; this.suggested = "…"; this.reels = []; this.open = true;
      const promise = new Promise((resolve) => { this._resolve = resolve; });
      try {
        const r = await numbers.suggest(s);
        this.spool = r.spool; this.suggestion = r.suggestion; this.reels = r.reels || [];
        if (numbers.manual(r.suggestion)) {
          this.suggested = null;
        } else {
          this.suggested = r.suggestion.number;
          if (!this.number) this.number = r.suggestion.number;
        }
      } catch (e) { this.suggested = "?"; }
      return promise;
    },
    close(result = null) {
      this.open = false;
      if (this._resolve) { const r = this._resolve; this._resolve = null; r(result); }
    },
    numberChanged() { this.conflict = null; this.reelConflict = null; },
    async save(archiveConflict = false, dissolveReel = false) {
      if (!(this.number > 0)) return;
      if (archiveConflict) {
        const c = this.conflict;
        const ok = await Alpine.store("confirm").ask({
          title: `Spule #${c.number} archivieren?`,
          message: `${spoolTitle(c)} (${c.vendor}, Spule #${c.id}) wird archiviert und ihre NFC-ID geleert.\nDanach bekommt die gewählte Spule die Nummer ${this.number}.`,
          confirmText: "Archivieren & übernehmen", danger: true,
        });
        if (!ok) return;
      }
      if (dissolveReel && !(await numbers.confirmDissolve(this.reelConflict, this.number, this.spool))) return;
      this.busy = true;
      try {
        const r = await numbers.post(this.spool, {
          number: this.number, packed: this.packed, archive_conflict: archiveConflict, dissolve_empty_reel: dissolveReel,
        });
        if (r.status === 499) return;
        if (r.status === 409) {
          this.conflict = r.data.conflict || null; this.reelConflict = r.data.empty_reel ? r.data : null;
          return;
        }
        if (!r.ok) throw new Error((r.data && r.data.detail) || "Speichern fehlgeschlagen");
        toast(`Nummer ${this.number} gespeichert`, "success");
        window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.data.spool }));
        this.close(r.data.spool);
        const tookOver = !!(r.data.archived_conflict || r.data.took_empty_reel);
        if (tookOver || !r.data.spool.nfc_id) actions.promptTag(r.data.spool, { takeover: tookOver });
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
  });

  Alpine.store("writer", {
    open: false, spool: null, phase: "start", message: "", countdown: 0, deadline: null, released: [], _timer: null,
    _decide: null, conflict: null, cancellable: false, cancelled: false,
    headline() {
      if (this.conflict) return "Tag ist schon vergeben";
      return {
        start: "Sende an Waage …", waiting_tag: "Tag jetzt auflegen", written: "Tag geschrieben",
        syncing: "Spoolman wird aktualisiert", done: "Fertig", error: "Fehlgeschlagen",
      }[this.phase] || "";
    },
    // Erfolg gibt es nur, wenn der Server die NFC-ID in Spoolman geprüft hat. Bei Fehlern bleibt der Dialog offen:
    // "Erneut versuchen" schreibt nochmal, "Abbrechen" liefert null (Spule bleibt "Tag fehlt").
    async start(s, { packed } = {}) {
      const body = packed !== undefined ? { packed } : {};
      while (true) {
        Object.assign(this, { open: true, spool: s, phase: "start", message: "Auftrag wird an die Waage gesendet …",
          deadline: null, released: [], conflict: null, cancellable: false, cancelled: false });
        this._tick();
        try {
          const r = await api("POST", `/api/spools/${s.id}/write-tag`, body);
          if (!r.nfc_id) throw new Error("Spoolman hat keine NFC-ID gespeichert – bitte erneut versuchen.");
          this.phase = "done";
          this.message = `UID ${r.nfc_id} ist jetzt mit Spule ${r.spool.number ? "#" + r.spool.number : r.spool.id} verknüpft (in Spoolman geprüft).`;
          this.released = r.released || [];
          window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
          return r.spool;
        } catch (e) {
          if (this.cancelled) { this.close(); return null; }
          this.phase = "error"; this.message = e.message;
          this._stop();
          const again = await new Promise((resolve) => { this._decide = resolve; });
          if (!again) return null;
        } finally {
          this.cancellable = false; this.conflict = null;
          this._stop();
        }
      }
    },
    async cancel() {
      this.cancelled = true;
      try { await api("POST", "/api/scale/assign/cancel"); } catch (e) { toast(e.message, "error"); }
    },
    async force() {
      const c = this.conflict;
      if (!c) return;
      const ok = await Alpine.store("confirm").ask({
        title: "Tag wirklich umhängen?",
        message: `${c.number ? "#" + c.number + " " : ""}${c.label} hat danach keinen Tag mehr.`,
        confirmText: "Tag umhängen", danger: true,
      });
      if (!ok) return;
      try { await api("POST", "/api/scale/assign/force", { uid: c.uid }); } catch (e) { toast(e.message, "warn"); }
    },
    retry() { if (this._decide) { const d = this._decide; this._decide = null; d(true); } },
    progress(p) {
      if (!this.open || !this.spool || p.spool_id !== this.spool.id) return;
      if (["done", "error"].includes(this.phase)) return;
      if (p.phase === "done" || p.phase === "error") return; // Ergebnis kommt über die HTTP-Antwort
      this.phase = p.phase; this.message = p.message; this.deadline = p.deadline;
      this.conflict = p.conflict || null; this.cancellable = !!p.cancellable;
    },
    _tick() {
      this._stop();
      this._timer = setInterval(() => {
        this.countdown = this.deadline ? Math.max(0, Math.ceil(this.deadline - Date.now() / 1000)) : 0;
      }, 200);
    },
    _stop() { if (this._timer) clearInterval(this._timer); this._timer = null; },
    close() {
      this.open = false; this._stop();
      if (this._decide) { const d = this._decide; this._decide = null; d(false); }
    },
  });

  Alpine.store("detail", {
    open: false, spool: null, history: [], id: null,
    async show(id) {
      this.open = true; this.id = id; this.spool = null; this.history = [];
      await this.load();
    },
    async load() {
      if (!this.id) return;
      try {
        const r = await api("GET", `/api/spools/${this.id}`);
        if (this.id === r.spool.id) { this.spool = r.spool; this.history = r.history; }
      } catch (e) { toast(e.message, "error"); this.open = false; }
    },
    close() { this.open = false; this.id = null; },
  });

  Alpine.store("picker", {
    open: false, title: "", hint: "", q: "", spools: [], empty: "", loading: false, _resolve: null,
    async choose({ title = "Spule wählen", hint = "", states = "unbeschriftet,verpackt,im_einsatz", filter = null,
      empty = "Keine passenden Spulen." } = {}) {
      Object.assign(this, { open: true, title, hint, q: "", spools: [], empty, loading: true });
      try {
        const list = (await api("GET", `/api/spools?state=${states}`)).spools;
        this.spools = filter ? list.filter(filter) : list;
      } catch (e) { toast(e.message, "error"); }
      this.loading = false;
      return new Promise((resolve) => { this._resolve = resolve; });
    },
    filtered() {
      const q = this.q.trim().toLowerCase();
      if (!q) return this.spools;
      return this.spools.filter((s) => (/^\d+$/.test(q) ? String(s.number) === q || String(s.id) === q
        : [s.vendor, s.material, s.name, s.color_hex].join(" ").toLowerCase().includes(q)));
    },
    close(v) {
      this.open = false;
      if (this._resolve) { const r = this._resolve; this._resolve = null; r(v); }
    },
  });

  // Offene Detailansicht bei Änderungen automatisch aktualisieren
  window.addEventListener("spool-changed", (ev) => {
    const d = Alpine.store("detail");
    if (d.open && d.id === ev.detail.id) d.load();
  });
  window.addEventListener("spool-updated", (ev) => {
    const d = Alpine.store("detail");
    if (d.open && ev.detail && d.id === ev.detail.id) d.load();
  });
});

// ------------------------------------------------------------------ Seiten

function scalePage() {
  return {
    spool: null, stale: null, reel: null, loading: false, loadedFor: null, timers: [], stock: null,
    init() {
      this.sync(Alpine.store("status").scale);
      window.addEventListener("scale-status", (ev) => this.sync(ev.detail.now, ev.detail.prev));
      window.addEventListener("spool-changed", (ev) => { if (this.spool && ev.detail.id === this.spool.id) this.load(this.spool.id); });
      window.addEventListener("spool-updated", (ev) => { if (this.spool && ev.detail && ev.detail.id === this.spool.id) this.spool = ev.detail; });
    },
    get scale() { return Alpine.store("status").scale; },
    get tag() { return this.scale.tag || { state: "none" }; },
    get plug() { return Alpine.store("status").plug; },
    get plugText() {
      if (this.switching) return "Schalte …";
      return this.plug.error || { true: "an", false: "aus", null: "Frage Home Assistant …" }[this.plug.on];
    },
    switching: false,
    async switchPlug(on) {
      if (this.switching) return;
      this.switching = true;
      try {
        Alpine.store("status").plug = await api("POST", "/api/scale/plug", { on });
        toast(on ? "Waage eingeschaltet" : "Waage ausgeschaltet", "success");
      } catch (e) { toast(e.message, "error"); } finally { this.switching = false; }
    },
    sync(now, prev) {
      const tag = (now && now.tag) || { state: "none" };
      if (tag.state === "spool") {
        const isNew = !prev || !prev.tag || prev.tag.spool_id !== tag.spool_id || prev.tag.ts !== tag.ts;
        if (isNew || this.loadedFor !== tag.spool_id) {
          this.load(tag.spool_id);
          // FilaMan meldet das Gewicht erst nach Stabilisierung → kurz danach nochmal laden
          this.timers.forEach(clearTimeout);
          this.timers = [3000, 7000, 12000].map((ms) => setTimeout(() => this.load(tag.spool_id, true), ms));
        }
      } else if (tag.state !== "spool" && !(now && now.job)) {
        this.spool = null; this.stale = null; this.reel = null; this.loadedFor = null;
        if (tag.state === "unknown" && tag.uid && tag.ts !== this.askedFor && now.mode === "device") {
          this.askedFor = tag.ts;
          this.writeForUnknown();  // neuer Tag: gleich nach der Spule fragen
        }
      }
    },
    askedFor: null, booking: false,
    get isDevice() { return this.scale.mode === "device"; },
    get weightText() { return this.scale.weight ? this.scale.weight.g + " g" : "–"; },
    async bookWithoutTag() {
      const s = await Alpine.store("picker").choose({
        title: "Gewicht für welche Spule?", hint: `Auf der Waage: ${this.weightText}. Das Leergewicht der Spule wird abgezogen.`,
      });
      if (!s) return;
      this.booking = true;
      try {
        const r = await api("POST", "/api/scale/measure", { spool_id: s.id });
        toast(`${r.spool.number ? "#" + r.spool.number + " " : ""}${spoolTitle(r.spool)}: ${r.grams} g gewogen`, "success");
        window.dispatchEvent(new CustomEvent("spool-updated", { detail: r.spool }));
      } catch (e) { toast(e.message, "error"); } finally { this.booking = false; }
    },
    async load(id, quiet = false) {
      if (!quiet) this.loading = true;
      try {
        const r = await api("GET", `/api/spools/${id}`, undefined, { raw: true });
        if (!(this.tag.state === "spool" && this.tag.spool_id === id)) return;
        if (r.status === 404) {
          this.spool = null; this.reel = null; this.loadedFor = id; this.stale = { id, spool: null, successor: null };
          return;
        }
        if (!r.ok) throw new Error((r.data && r.data.detail) || `Fehler ${r.status}`);
        if (r.data.spool.is_empty_reel_free) {
          // Tag einer freien Leerspule: Refill drauf → Nummer übernehmen und Tag neu zuordnen
          this.spool = null; this.stale = null; this.loadedFor = id; this.reel = r.data.spool;
          return;
        }
        this.reel = null;
        if (r.data.spool.archived) {
          // Tag zeigt auf eine archivierte Spule → evtl. hat eine neue Spule die Nummer übernommen
          const old = r.data.spool;
          let successor = null;
          if (old.number) {
            const list = await api("GET", `/api/spools?q=${old.number}`);
            successor = list.spools.find((s) => s.number === old.number && !s.archived) || null;
          }
          this.spool = null; this.loadedFor = id; this.stale = { id, spool: old, successor };
          return;
        }
        this.stale = null; this.spool = r.data.spool; this.loadedFor = id;
        this.loadStock(r.data.spool);
      } catch (e) {
        if (!quiet) toast(e.message, "error");
      } finally { this.loading = false; }
    },
    async loadStock(s) {
      if (!s || !s.filament_id || s.placeholder) { this.stock = null; return; }
      try {
        const r = await api("GET", `/api/stock/${s.filament_id}?brief=1`);
        if (this.spool && this.spool.filament_id === s.filament_id) this.stock = r.item;
      } catch (e) { this.stock = null; }
    },
    stockClass() {
      const st = this.stock;
      if (!st || !st.core) return "text-muted";
      return { low: "text-rose-600 dark:text-rose-400", ordered: "text-amber-600 dark:text-amber-400" }[st.status] || "text-emerald-600 dark:text-emerald-400";
    },
    fillReel() {
      const r = this.reel;
      return actions.fillReel({ number: r.number, reel_type: r.spulentyp, reel_type_label: r.spulentyp_label });
    },
    taring: false,
    async tare() {
      if (this.taring) return;
      if (this.tag.state !== "none") {
        // Mit Spule drauf tariert, wäre jedes spätere Gewicht um das Spulengewicht zu niedrig
        const ok = await Alpine.store("confirm").ask({
          title: "Waage wirklich tarieren?",
          message: "Auf der Waage liegt noch ein Tag. Beim Tarieren muss die Waage leer sein, sonst stimmen alle folgenden Gewichte nicht.",
          confirmText: "Trotzdem tarieren", danger: true,
        });
        if (!ok) return;
      }
      this.taring = true;
      try {
        await api("POST", "/api/scale/tare");
        toast(this.isDevice ? "Waage ist tariert" : "Waage wird tariert – Display zeigt gleich 0 g", "success");
      } catch (e) { toast(e.message, "error"); }
      finally { this.taring = false; }
    },
    async writeForUnknown() {
      const s = await Alpine.store("picker").choose({
        title: "Tag für welche Spule?", hint: "Der Tag auf der Waage wird dieser Spule zugeordnet.",
      });
      if (s) actions.writeTag(s);
    },
  };
}

function spoolsPage() {
  const params = new URLSearchParams(location.search);
  return {
    state: params.get("state") || "aktiv", q: params.get("q") || "", spools: [], counts: {}, loading: true, nextNumber: null,
    reels: [], flt: createFilters("spools-filter", "spool"),
    get shown() { return this.spools.filter((s) => this.flt.matches(s)); },
    filters: [
      { key: "aktiv", label: "Alle aktiven" }, { key: "unbeschriftet", label: "Unbeschriftet" },
      { key: "verpackt", label: "Verpackt" }, { key: "im_einsatz", label: "Im Einsatz" },
      { key: "leerspule", label: "Leerspulen" },
    ],
    init() {
      // Archivierte (leere) Spulen werden nicht angezeigt – alte Links mit ?state=leer landen bei "Alle aktiven"
      if (!this.filters.some((f) => f.key === this.state)) this.state = "aktiv";
      this.load();
      this.flt.load();
      let t = null;
      window.addEventListener("spool-changed", () => { clearTimeout(t); t = setTimeout(() => this.load(true), 600); });
      window.addEventListener("spool-updated", () => this.load(true));
      this.$watch("q", () => { clearTimeout(this._qt); this._qt = setTimeout(() => this.load(true), 250); });
    },
    count(key) {
      const c = this.counts || {};
      if (key === "aktiv") return (c.unbeschriftet || 0) + (c.verpackt || 0) + (c.im_einsatz || 0);
      return c[key] || 0;
    },
    setState(k) { this.state = k; this.load(); },
    async load(quiet = false) {
      if (!quiet) this.loading = true;
      const st = this.state === "aktiv" ? "unbeschriftet,verpackt,im_einsatz" : this.state;
      try {
        const r = await api("GET", `/api/spools?state=${st}&q=${encodeURIComponent(this.q)}`);
        this.spools = r.spools; this.counts = r.counts; this.nextNumber = r.next_number; this.reels = r.free_empty_reels;
        history.replaceState(null, "", `?state=${this.state}${this.q ? "&q=" + encodeURIComponent(this.q) : ""}`);
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
  };
}

function labelPage() {
  const params = new URLSearchParams(location.search);
  const ids = (params.get("ids") || "").split(",").map(Number).filter(Boolean);
  let refillFilter = "all";
  try { refillFilter = localStorage.getItem("label-refill-filter") || "all"; } catch (e) {}
  return {
    ids, queue: [], current: null, number: null, suggested: null, suggestion: null, packed: true, conflict: null,
    reelConflict: null, reels: [], busy: false, loading: true, done: [], parked: [], saved: false, refillFilter,
    refillFilters: [{ key: "all", label: "Alle" }, { key: "no_refill", label: "Ohne Refills" }, { key: "refill", label: "Nur Refills" }],
    matchesFilter(s, key = this.refillFilter) {
      if (key === "no_refill") return s.refill !== true;
      if (key === "refill") return s.refill === true;
      return true;
    },
    get visible() { return this.queue.filter((s) => this.matchesFilter(s)); },
    filterCount(key) { return this.queue.filter((s) => this.matchesFilter(s, key)).length; },
    setFilter(key) {
      this.refillFilter = key;
      try { localStorage.setItem("label-refill-filter", key); } catch (e) {}
    },
    async init() {
      this.$watch("number", () => { this.conflict = null; this.reelConflict = null; });
      await this.loadQueue();
      if (this.ids.length && this.queue.length) this.select(this.queue[0]);
      window.addEventListener("spool-updated", (ev) => {
        if (this.current && ev.detail && ev.detail.id === this.current.id) this.current = ev.detail;
      });
    },
    async loadQueue() {
      this.loading = true;
      try {
        let list;
        if (this.ids.length) {
          // Gezielt gewählte Spulen: alles, dem Nummer oder Tag fehlt
          const r = await api("GET", "/api/spools?state=unbeschriftet,verpackt,im_einsatz");
          list = r.spools.filter((s) => this.ids.includes(s.id) && (!s.number || !s.nfc_id))
            .sort((a, b) => this.ids.indexOf(a.id) - this.ids.indexOf(b.id));
        } else {
          list = (await api("GET", "/api/spools?state=unbeschriftet")).spools;
        }
        this.reels = (await api("GET", "/api/next-number")).free_empty_reels;
        this.queue = list.filter((s) => !this.done.some((d) => d.id === s.id));
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    get scaleOnline() { return Alpine.store("status").scale.online; },
    get manual() { return numbers.manual(this.suggestion); },
    get matchedReel() { return numbers.reelFor(this.reels, this.number); },
    async select(s) {
      this.current = s; this.conflict = null; this.reelConflict = null; this.saved = !!s.number;
      this.packed = s.has_packed_flag ? s.packed : true;
      this.number = s.number || null; this.suggested = null; this.suggestion = null;
      try {
        const r = await numbers.suggest(s);
        if (this.current && this.current.id === s.id) {
          this.current = r.spool; this.suggestion = r.suggestion; this.reels = r.reels;
          if (!numbers.manual(r.suggestion)) {
            this.suggested = r.suggestion.number;
            if (!this.number) this.number = r.suggestion.number;
          }
        }
      } catch (e) { toast(e.message, "error"); }
      this.$nextTick(() => { const el = document.getElementById("labelNumber"); if (el) el.scrollIntoView({ behavior: "smooth", block: "center" }); });
    },
    async save(withTag, archiveConflict = false, dissolveReel = false) {
      if (!(this.number > 0) || !this.current) return;
      if (archiveConflict) {
        const c = this.conflict;
        const ok = await Alpine.store("confirm").ask({
          title: `Spule #${c.number} archivieren?`,
          message: `${spoolTitle(c)} (${c.vendor}, Spule #${c.id}) wird archiviert und ihre NFC-ID geleert. Danach bekommt die neue Spule die Nummer ${this.number}.`,
          confirmText: "Archivieren & übernehmen", danger: true,
        });
        if (!ok) return;
      }
      if (dissolveReel && !(await numbers.confirmDissolve(this.reelConflict, this.number, this.current))) return;
      this.busy = true;
      try {
        let tookOver = false;
        if (!this.saved || this.current.number !== this.number) {
          const r = await numbers.post(this.current, { number: this.number, packed: this.packed,
            archive_conflict: archiveConflict, dissolve_empty_reel: dissolveReel });
          if (r.status === 499) return;
          if (r.status === 409) {
            this.conflict = r.data.conflict || null; this.reelConflict = r.data.empty_reel ? r.data : null;
            return;
          }
          if (!r.ok) throw new Error((r.data && r.data.detail) || "Speichern fehlgeschlagen");
          this.current = r.data.spool; this.conflict = null; this.reelConflict = null; this.saved = true;
          tookOver = !!(r.data.archived_conflict || r.data.took_empty_reel);
          if (r.data.took_empty_reel) this.reels = this.reels.filter((x) => x.number !== this.number);
          toast(`Nummer ${this.number} gespeichert`, "success");
        }
        if (withTag) {
          const res = await actions.writeTag(this.current, { packed: this.packed });
          if (!res) return; // Fehler steht im Dialog; Nummer bleibt gespeichert, Spule bleibt in der Liste
          this.current = res;
          this.finishCurrent();
          return;
        }
        if (this.current.nfc_id) { this.finishCurrent(); return; } // hatte schon einen Tag (nur umnummeriert)
        if (tookOver) {
          // Der vorhandene Tag zeigt noch auf die archivierte Spule → jetzt neu zuordnen
          const res = await actions.promptTag(this.current, { takeover: true });
          if (res) { this.current = res; this.finishCurrent(); return; }
        } else {
          toast(`#${this.number} bleibt unter „Beschriften“, bis der Tag zugeordnet ist.`, "info", 6000);
        }
        this.parkCurrent();
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    finishCurrent() {
      this.done.push(this.current);
      this.queue = this.queue.filter((s) => s.id !== this.current.id);
      this.current = null; this.saved = false;
      this.selectNext();
    },
    // Nummer gespeichert, Tag fehlt noch: Spule bleibt in der Liste ("Tag fehlt"), weiter mit der nächsten
    parkCurrent() {
      const cur = this.current;
      this.parked.push(cur.id);
      this.queue = this.queue.filter((s) => s.id !== cur.id).concat([cur]);
      this.current = null; this.saved = false;
      this.selectNext();
    },
    selectNext() {
      const next = this.visible.find((s) => !this.parked.includes(s.id));
      if (next) this.select(next);
    },
    skip() { this.current = null; this.saved = false; },
  };
}

function emptyReelPage() {
  return {
    step: "type", reelType: "standard", number: null, suggested: null, reels: [], error: "", conflict: null,
    busy: false, last: null, created: [],
    async init() { await this.refresh(); },
    get scaleOnline() { return Alpine.store("status").scale.online; },
    async refresh() {
      try {
        const r = await api("GET", "/api/next-number");
        this.suggested = r.next_number; this.number = r.next_number; this.reels = r.free_empty_reels;
      } catch (e) { toast(e.message, "error"); }
    },
    chooseType(t) { this.reelType = t; this.step = "number"; this.error = ""; this.conflict = null; },
    async save(withTag) {
      if (!(this.number > 0)) return;
      this.busy = true; this.error = ""; this.conflict = null;
      try {
        const r = await api("POST", "/api/empty-reels",
          { number: this.number, reel_type: this.reelType, confirm: true }, { raw: true });
        if (!r.ok) {
          this.error = (r.data && r.data.detail) || "Anlegen fehlgeschlagen";
          this.conflict = (r.data && (r.data.conflict || r.data.empty_reel)) || null;
          return;
        }
        let reel = r.data.spool;
        toast(`Leerspule #${reel.number} (${REEL_TYPE_LABELS[this.reelType]}) angelegt`, "success");
        if (withTag) {
          const res = await actions.writeTag(reel);
          if (res) reel = res;
        }
        this.last = { ...reel, tag: !!reel.nfc_id };
        this.created.push(this.last);
        this.step = "done";
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    async writeLater() {
      const res = await actions.writeTag(this.last);
      if (res) {
        this.last = { ...this.last, ...res, tag: true };
        this.created = this.created.map((c) => (c.id === res.id ? { ...c, tag: true } : c));
      }
    },
    async again() { this.step = "number"; this.error = ""; this.conflict = null; await this.refresh(); },
  };
}

function importPage() {
  return {
    files: [], text: "", busy: false, step: "input", proposals: [], currency: null, notes: null, orderDiscount: null,
    created: [], committing: false,
    init() {
      // Strg+V: Screenshots/Bilder (und PDFs aus dem Dateimanager) aus der Zwischenablage übernehmen
      window.addEventListener("paste", (ev) => {
        if (this.step !== "input" || this.busy) return;
        const items = Array.from((ev.clipboardData && ev.clipboardData.items) || []);
        const files = items.filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean)
          .filter((f) => f.type.startsWith("image/") || f.type === "application/pdf");
        if (!files.length) return; // reiner Text → normales Einfügen (z. B. ins Textfeld)
        ev.preventDefault();
        const stamp = new Date().toLocaleTimeString("de-DE").replace(/:/g, "-");
        const named = files.map((f, i) => (f.name && f.name !== "image.png") ? f
          : new File([f], `screenshot-${stamp}${files.length > 1 ? "-" + (i + 1) : ""}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type }));
        this.addFiles(named);
        toast(named.length > 1 ? `${named.length} Bilder eingefügt` : "Screenshot eingefügt", "success");
      });
    },
    addFiles(list) {
      for (const f of list) {
        if (this.files.length >= 10) { toast("Maximal 10 Dateien", "warn"); break; }
        this.files.push({ file: f, name: f.name, type: f.type, size: f.size, url: f.type.startsWith("image/") ? URL.createObjectURL(f) : null });
      }
    },
    removeFile(i) { this.files.splice(i, 1); },
    async analyze() {
      if (!this.files.length && !this.text.trim()) { toast("Bitte Bild, PDF oder Text angeben", "warn"); return; }
      this.busy = true;
      const fd = new FormData();
      this.files.forEach((f) => fd.append("files", f.file, f.name));
      fd.append("text", this.text);
      try {
        const r = await api("POST", "/api/import/analyze", fd);
        this.proposals = r.proposals.map((p) => this.decorate(p));
        this.currency = r.currency; this.notes = r.notes; this.orderDiscount = r.order_discount;
        this.step = "review";
        if (!this.proposals.length) toast("Keine Filament-Positionen erkannt", "warn");
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    decorate(p) {
      const choiceKey = this.keyOf(p.choice);
      const refillUnclear = p.item.is_refill === null || p.item.is_refill === undefined;
      p.item.is_refill = !!p.item.is_refill;
      return { ...p, include: true, choiceKey, dirty: false, refillUnclear, refillChecked: false };
    },
    keyOf(o) { return o.kind === "existing" ? `e:${o.filament_id}` : o.kind === "spoolmandb" ? `x:${o.external_id}` : "new"; },
    chosen(p) {
      if (p.choiceKey === "new") return { kind: "new", vendor: p.item.vendor, material: p.item.material, name: this.newName(p), color_hex: null, color_hexes: [] };
      return (p.options || []).find((o) => this.keyOf(o) === p.choiceKey) || p.choice;
    },
    newName(p) {
      const line = (p.item.product_line || "").trim();
      return (line && !["basic", "standard", "refill"].includes(line.toLowerCase()) ? line + " " : "") + p.item.color_name;
    },
    kindLabel(k) { return { existing: "Spoolman", spoolmandb: "SpoolmanDB", new: "Neu anlegen" }[k]; },
    kindClass(k) { return { existing: "state-im_einsatz", spoolmandb: "state-verpackt", new: "state-unbeschriftet" }[k]; },
    async rematch(p) {
      try {
        const r = await api("POST", "/api/import/match", p.item);
        p.options = r.options; p.choice = r.choice; p.choiceKey = this.keyOf(r.choice); p.dirty = false;
        toast("Zuordnung aktualisiert", "success");
      } catch (e) { toast(e.message, "error"); }
    },
    get selected() { return this.proposals.filter((p) => p.include); },
    get totalSpools() { return this.selected.reduce((n, p) => n + (parseInt(p.item.quantity) || 0), 0); },
    async commit() {
      const positions = this.selected.map((p) => {
        const c = this.chosen(p);
        return {
          kind: c.kind, filament_id: c.filament_id ?? null, external_id: c.external_id ?? null,
          vendor: p.item.vendor, material: p.item.material, name: c.kind === "new" ? this.newName(p) : c.name,
          weight: p.item.weight_g || null, quantity: parseInt(p.item.quantity) || 1,
          price: p.item.price === "" || p.item.price === null ? null : Number(p.item.price),
          article_number: p.item.article_number || null,
          refill: !!p.item.is_refill,
        };
      });
      if (!positions.length) { toast("Keine Position ausgewählt", "warn"); return; }
      const newCount = positions.filter((p) => p.kind !== "existing").length;
      const refills = positions.filter((p) => p.refill).reduce((n, p) => n + p.quantity, 0);
      const unclear = this.selected.filter((p) => p.refillUnclear && !p.refillChecked).length;
      const ok = await Alpine.store("confirm").ask({
        title: `${this.totalSpools} Spulen anlegen?`,
        message: `Es werden ${this.totalSpools} Spulen im Zustand „Unbeschriftet“ angelegt` +
          (newCount ? `, dazu ggf. ${newCount} neue Filament-Einträge.` : ".") +
          `\nDavon ${refills} Refill, ${this.totalSpools - refills} mit Spule.` +
          (unclear ? `\nAchtung: bei ${unclear} Position(en) war Refill/Spule nicht erkennbar – bitte prüfen.` : ""),
        confirmText: "Anlegen",
      });
      if (!ok) return;
      this.committing = true;
      try {
        const r = await api("POST", "/api/import/commit", { confirm: true, positions });
        this.created = r.spools; this.step = "done";
        toast(`${r.spools.length} Spulen angelegt`, "success");
      } catch (e) { toast(e.message, "error"); } finally { this.committing = false; }
    },
    labelNow() { location.href = "/beschriften?ids=" + this.created.map((s) => s.id).join(","); },
    reset() { this.files = []; this.text = ""; this.proposals = []; this.created = []; this.step = "input"; },
    fmtSize(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.round(b / 1024) + " KB"; },
  };
}

function historyPage() {
  const params = new URLSearchParams(location.search);
  return {
    entries: [], loading: true, more: true,
    f: { spool_id: params.get("spool_id") || "", number: params.get("number") || "", source: "", kind: "", since: "", until: "" },
    init() {
      this.load();
      window.addEventListener("history-entry", (ev) => { if (this.matches(ev.detail)) this.entries.unshift(ev.detail); });
    },
    matches(e) {
      const f = this.f;
      if (f.spool_id && String(e.spool_id) !== String(f.spool_id)) return false;
      if (f.number && String(e.number) !== String(f.number)) return false;
      if (f.source && e.source !== f.source) return false;
      if (f.kind && e.kind !== f.kind) return false;
      if (f.since || f.until) return false;
      return true;
    },
    query(offset) {
      const p = new URLSearchParams();
      for (const [k, v] of Object.entries(this.f)) if (v) p.set(k, v);
      p.set("limit", 100); p.set("offset", offset);
      return p.toString();
    },
    async load(append = false) {
      this.loading = true;
      try {
        const r = await api("GET", "/api/history?" + this.query(append ? this.entries.length : 0));
        this.entries = append ? this.entries.concat(r.entries) : r.entries;
        this.more = r.entries.length === 100;
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    reset() { this.f = { spool_id: "", number: "", source: "", kind: "", since: "", until: "" }; this.load(); },
    groups() {
      const out = [];
      for (const e of this.entries) {
        const day = fmtDay(e.ts);
        if (!out.length || out[out.length - 1].day !== day) out.push({ day, items: [] });
        out[out.length - 1].items.push(e);
      }
      return out;
    },
    kindIcon(e) { return e.kind; },
  };
}

// Koppeln, Kalibrieren, Update und Zustand der SpoolDesk-Waage
function scaleSettings() {
  return {
    pair: { open: false, step: 1, ip: "", code: "", url: "", busy: false, error: "" },
    cal: { step: 0, grams: 1000, busy: false, error: "" },
    scaleBusy: false,
    get dev() { return Alpine.store("status").scale; },
    openPair() {
      const own = location.protocol === "http:" && !["localhost", "127.0.0.1"].includes(location.hostname) ? location.origin : "";
      this.pair = { open: true, step: 1, ip: this.s.scale_ip || "", code: "", url: this.s.scale_server_url || own, busy: false, error: "" };
    },
    async pairNext() {
      const p = this.pair;
      p.busy = true; p.error = "";
      try {
        if (p.step === 1) {
          await api("POST", "/api/scale/pair/start", { ip: p.ip });
          p.step = 2;
        } else {
          Alpine.store("status").scale = await api("POST", "/api/scale/pair", { ip: p.ip, code: p.code, url: p.url });
          p.open = false;
          await this.load();
          toast("Gekoppelt – die Waage verbindet sich jetzt", "success");
        }
      } catch (e) { p.error = e.message; } finally { p.busy = false; }
    },
    async unpair() {
      const ok = await Alpine.store("confirm").ask({ title: "Kopplung aufheben?",
        message: "SpoolDesk nimmt dann keine Messungen dieser Waage mehr an. Zum erneuten Koppeln brauchst du den Code vom Display.",
        confirmText: "Aufheben", danger: true });
      if (!ok) return;
      await this.scaleDo(async () => { Alpine.store("status").scale = await api("POST", "/api/scale/unpair", { confirm: true }); await this.load(); }, "Kopplung aufgehoben");
    },
    async scaleDo(fn, message) {
      this.scaleBusy = true;
      try { await fn(); if (message) toast(message, "success"); } catch (e) { toast(e.message, "error"); } finally { this.scaleBusy = false; }
    },
    async updateScale() {
      const ok = await Alpine.store("confirm").ask({ title: `Waage auf ${this.dev.firmware.bundled} aktualisieren?`,
        message: "Dauert etwa eine Minute. Bitte die Waage solange nicht ausschalten. Klappt etwas nicht, startet sie wieder die alte Version.",
        confirmText: "Aktualisieren" });
      if (ok) this.scaleDo(() => api("POST", "/api/scale/update"));
    },
    toggleAutoZero() { this.scaleDo(() => api("POST", "/api/scale/auto-zero", { on: !this.dev.device.auto_zero })); },
    rebootScale() { this.scaleDo(() => api("POST", "/api/scale/reboot"), "Waage startet neu"); },
    async calNext() {
      const c = this.cal;
      const grams = Number(String(c.grams).replace(",", "."));
      if (c.step === 2 && !(grams >= 20 && grams <= 10000)) { c.error = "Bitte ein Gewicht zwischen 20 und 10000 g eintragen."; return; }
      c.busy = true; c.error = "";
      try {
        await api("POST", "/api/scale/calibrate", c.step === 1 ? { step: "zero" } : { step: "weight", grams });
        if (c.step === 2) toast("Waage ist kalibriert", "success");
        c.step = c.step === 1 ? 2 : 0;
      } catch (e) { c.error = e.message; } finally { c.busy = false; }
    },
    updateRunning() { return this.dev.update && ["running", "restarting"].includes(this.dev.update.state); },
    updateText() {
      const u = this.dev.update;
      if (!u) return "";
      return { running: `Firmware ${u.version} wird übertragen … ${u.pct} %`, restarting: "Die Waage startet mit der neuen Firmware …",
        done: `Firmware ${u.version} ist installiert.`, error: u.error }[u.state];
    },
    diagnosis() {
      const d = this.dev.device || {}, yes = (v) => (v ? "ok" : "gestört");
      const up = d.up == null ? "–" : d.up < 3600 ? `${Math.floor(d.up / 60)} min` : `${Math.floor(d.up / 3600)} h`;
      return [["Firmware", d.fw || "–"], ["Adresse", this.dev.ip || "–"], ["NFC-Leser", yes(d.nfc) + (d.nfc_resets ? ` (${d.nfc_resets}× neu gestartet)` : "")],
        ["Waagensensor", yes(d.scale) + (d.scale_errors ? ` (${d.scale_errors} Störwerte verworfen)` : "")],
        ["Kalibriert", d.cal ? "ja" : "nein"], ["WLAN", d.rssi != null ? `${d.rssi} dBm` : "–"], ["Läuft seit", up], ["Letzter Start", d.reset || "–"]];
    },
  };
}

// Wie Object.assign, erhält aber Getter
function mergePage(...parts) {
  return parts.reduce((all, part) => Object.defineProperties(all, Object.getOwnPropertyDescriptors(part)), {});
}

function settingsPage() {
  return mergePage(scaleSettings(), {
    s: null, form: { spoolman_url: "", scale_ip: "", openrouter_model: "", telegram_chat_id: "", empty_threshold_g: 10, default_min_spools: 1,
      ha_url: "", scale_plug_entity: "" },
    secretEdit: { openrouter_api_key: false, telegram_bot_token: false, ha_token: false },
    secretVal: { openrouter_api_key: "", telegram_bot_token: "", ha_token: "" },
    tests: { spoolman: null, scale: null, telegram: null, plug: null }, testing: { spoolman: false, scale: false, telegram: false, plug: false },
    pw: { current: "", new: "", new2: "" }, legacy: [], saving: false,
    async init() {
      await this.load();
      this.loadLegacy();
    },
    async load() {
      try {
        this.s = await api("GET", "/api/settings");
        this.form = { spoolman_url: this.s.spoolman_url, scale_ip: this.s.scale_ip, openrouter_model: this.s.openrouter_model,
          telegram_chat_id: this.s.telegram_chat_id, empty_threshold_g: this.s.empty_threshold_g,
          default_min_spools: this.s.default_min_spools, ha_url: this.s.ha_url, scale_plug_entity: this.s.scale_plug_entity };
      } catch (e) { toast(e.message, "error"); }
    },
    async loadLegacy() {
      try { this.legacy = (await api("GET", "/api/legacy")).spools; } catch (e) { this.legacy = []; }
    },
    async save(keys, label) {
      this.saving = true;
      const body = {};
      keys.forEach((k) => (body[k] = this.form[k] ?? ""));
      try {
        this.s = await api("PUT", "/api/settings", body);
        keys.forEach((k) => (this.form[k] = this.s[k]));
        toast(`${label} gespeichert`, "success");
      } catch (e) { toast(e.message, "error"); } finally { this.saving = false; }
    },
    async test(kind) {
      this.testing[kind] = true; this.tests[kind] = null;
      try {
        const value = kind === "spoolman" ? this.form.spoolman_url : this.form.scale_ip;
        this.tests[kind] = await api("POST", `/api/${kind}/test`, { value });
      } catch (e) { this.tests[kind] = { ok: false, error: e.message }; } finally { this.testing[kind] = false; }
    },
    async toggleTelegram() {
      try {
        this.s = await api("PUT", "/api/settings", { telegram_enabled: !this.s.telegram_enabled });
        toast(this.s.telegram_enabled ? "Telegram-Leer-Erkennung aktiv" : "Telegram-Leer-Erkennung aus", "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async toggleSetting(key, label) {
      try {
        this.s = await api("PUT", "/api/settings", { [key]: !this.s[key] });
        toast(`${label} ${this.s[key] ? "an" : "aus"}`, "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async saveDefaultMin() {
      const v = Number(String(this.form.default_min_spools).replace(",", "."));
      if (!(v >= 0)) { toast("Standard-Mindestbestand muss eine Zahl ≥ 0 sein", "warn"); return; }
      try {
        this.s = await api("PUT", "/api/settings", { default_min_spools: v });
        this.form.default_min_spools = this.s.default_min_spools;
        toast(`Standard-Mindestbestand ${String(this.s.default_min_spools).replace(".", ",")} Spulen gespeichert`, "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async saveThreshold() {
      const v = Number(this.form.empty_threshold_g);
      if (!(v >= 0)) { toast("Schwelle muss eine Zahl ≥ 0 sein", "warn"); return; }
      try {
        this.s = await api("PUT", "/api/settings", { empty_threshold_g: v });
        this.form.empty_threshold_g = this.s.empty_threshold_g;
        toast(`Schwelle ${this.s.empty_threshold_g} g gespeichert`, "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async testTelegram() {
      this.testing.telegram = true; this.tests.telegram = null;
      try {
        const r = await api("POST", "/api/telegram/test");
        this.tests.telegram = r; Alpine.store("status").telegram = r.status;
      } catch (e) { this.tests.telegram = { ok: false, error: e.message }; } finally { this.testing.telegram = false; }
    },
    async testPlug() {
      this.testing.plug = true; this.tests.plug = null;
      try { this.tests.plug = await api("POST", "/api/scale/plug/test"); }
      catch (e) { this.tests.plug = { ok: false, error: e.message }; } finally { this.testing.plug = false; }
    },
    tgStatusText() {
      const t = Alpine.store("status").telegram || {};
      if (!t.enabled) return "Aus";
      if (!t.has_token) return "Kein Bot-Token gespeichert";
      if (t.state === "online") return `Verbunden (@${t.bot || "?"})` + (t.has_chat_id ? "" : " – Chat-ID fehlt, es werden keine Fragen gesendet");
      if (t.state === "error") return `Fehler: ${t.error}`;
      if (t.state === "connecting") return "Verbinde …";
      return t.error || "Aus";
    },
    tgDot() {
      const t = Alpine.store("status").telegram || {};
      if (!t.enabled) return "bg-zinc-500";
      return t.state === "online" && t.has_chat_id ? "bg-emerald-500" : (t.state === "error" ? "bg-rose-500" : "bg-amber-500");
    },
    tgBox() {
      const t = Alpine.store("status").telegram || {};
      if (t.state === "error") return "bg-rose-500/10 text-rose-700 dark:text-rose-300";
      if (t.enabled && t.state === "online") return t.has_chat_id ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-amber-500/10 text-amber-700 dark:text-amber-300";
      return "bg-card2 text-muted";
    },
    async saveSecret(key) {
      const value = this.secretVal[key].trim();
      if (!value) { toast("Bitte einen Wert eingeben", "warn"); return; }
      try {
        this.s = await api("POST", "/api/settings/secret", { key, value });
        this.secretVal[key] = ""; this.secretEdit[key] = false;
        toast("Gespeichert", "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async clearSecret(key, label) {
      const ok = await Alpine.store("confirm").ask({ title: `${label} löschen?`, message: "Der gespeicherte Wert wird entfernt.", confirmText: "Löschen", danger: true });
      if (!ok) return;
      try { this.s = await api("POST", "/api/settings/secret", { key, value: null }); toast("Gelöscht", "success"); } catch (e) { toast(e.message, "error"); }
    },
    async changePassword() {
      if (this.pw.new !== this.pw.new2) { toast("Die neuen Passwörter stimmen nicht überein", "warn"); return; }
      try {
        await api("POST", "/api/settings/password", { current: this.pw.current, new: this.pw.new });
        this.pw = { current: "", new: "", new2: "" };
        toast("Passwort geändert – andere Geräte wurden abgemeldet", "success");
      } catch (e) { toast(e.message, "error"); }
    },
    async clearHistory() {
      const ok = await Alpine.store("confirm").ask({ title: "Verlauf löschen?", message: "Alle Verlaufseinträge werden endgültig gelöscht. Spoolman selbst bleibt unverändert.", confirmText: "Endgültig löschen", danger: true });
      if (!ok) return;
      try { await api("POST", "/api/history/clear", { confirm: true }); toast("Verlauf gelöscht", "success"); } catch (e) { toast(e.message, "error"); }
    },
    async migrateLegacy() {
      const ok = await Alpine.store("confirm").ask({
        title: `${this.legacy.length} Spulen übernehmen?`,
        message: "Spulen mit Ort „Verpackt“ bekommen verpackt = ja und einen leeren Ort. Sie erscheinen danach unter „Beschriften“.",
        confirmText: "Übernehmen",
      });
      if (!ok) return;
      try {
        const r = await api("POST", "/api/legacy/migrate", { confirm: true });
        toast(`${r.migrated.length} Spulen übernommen`, "success");
        this.loadLegacy();
      } catch (e) { toast(e.message, "error"); }
    },
  });
}

// ------------------------------------------------------------------ Bestand & Bestellung

function stockPage() {
  const saved = lsGet("stock-view", {});
  return {
    items: [], loading: true, flt: createFilters("stock-filter", "filament"),
    q: saved.q || "", status: saved.status || "", core: saved.core || "", showEmpty: !!saved.showEmpty,
    sort: saved.sort || "name",
    statusOptions: [["", "Alle"], ["low", "knapp"], ["ordered", "bestellt"], ["ok", "ok"], ["inactive", "nicht im Stammsortiment"]],
    sortOptions: [["name", "Name"], ["stock", "Bestand"], ["shortfall", "Fehlmenge"]],
    init() {
      this.load();
      this.flt.load();
      let t = null;
      const reload = () => { clearTimeout(t); t = setTimeout(() => this.load(true), 600); };
      window.addEventListener("spool-changed", reload);
      window.addEventListener("filament-changed", reload);
      window.addEventListener("spool-updated", reload);
      this.$watch(() => [this.q, this.status, this.core, this.showEmpty, this.sort].join("|"), () => this.persist());
    },
    persist() { lsSet("stock-view", { q: this.q, status: this.status, core: this.core, showEmpty: this.showEmpty, sort: this.sort }); },
    async load(quiet = false) {
      if (!quiet) this.loading = true;
      try { this.items = (await api("GET", "/api/stock")).items; } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    get visible() {
      const q = this.q.trim().toLowerCase();
      const list = this.items.filter((i) => {
        if (!this.showEmpty && !i.spool_count && !i.core) return false;
        if (this.status && i.status !== this.status) return false;
        if (this.core === "yes" && !i.core) return false;
        if (this.core === "no" && i.core) return false;
        if (q) {
          const hay = [i.label, i.vendor, i.material, i.name, i.color_hex, (i.color_hexes || []).join(" "), i.article_number].join(" ").toLowerCase();
          if (!q.split(/\s+/).every((part) => hay.includes(part))) return false;
        }
        return this.flt.matches(i);
      });
      const by = {
        name: (a, b) => a.label.localeCompare(b.label, "de"),
        stock: (a, b) => a.stock_g - b.stock_g || a.label.localeCompare(b.label, "de"),
        shortfall: (a, b) => b.shortfall_g - a.shortfall_g || a.stock_g - b.stock_g || a.label.localeCompare(b.label, "de"),
      }[this.sort];
      return list.sort(by);
    },
    hiddenEmpty() { return this.items.filter((i) => !i.spool_count && !i.core).length; },
    activeFilters() {
      return this.flt.activeCount() + (this.status ? 1 : 0) + (this.core ? 1 : 0) + (this.showEmpty ? 1 : 0);
    },
    resetAll() { this.status = ""; this.core = ""; this.showEmpty = false; this.flt.reset(); },
    open(i) { location.href = "/bestand/" + i.filament_id; },
    stockClass(i) { return i.core && i.stock_g <= 0 ? "text-rose-600 dark:text-rose-400" : (i.status === "low" ? "text-rose-600 dark:text-rose-400" : ""); },
  };
}

function stockDetailPage(fid) {
  return {
    fid, data: null, loading: true, busy: false,
    minUnit: "spools", minInput: "", extraForm: {}, dirtyExtras: false,
    init() {
      this.load();
      let t = null;
      const reload = () => { clearTimeout(t); t = setTimeout(() => this.load(true), 600); };
      window.addEventListener("spool-changed", reload);
      window.addEventListener("spool-updated", reload);
      window.addEventListener("filament-changed", (ev) => { if (ev.detail && ev.detail.id === this.fid) reload(); });
    },
    get item() { return this.data && this.data.item; },
    get weight() { return this.item && this.item.weight; },
    get editFields() { return ((this.data && this.data.fields) || []).filter((f) => !f.internal); },
    async load(quiet = false) {
      if (!quiet) this.loading = true;
      try {
        this.data = await api("GET", `/api/stock/${this.fid}`);
        document.title = `${this.item.label} · SpoolDesk`;
        this.resetMinForm();
        if (!this.dirtyExtras) this.resetExtraForm();
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    resetMinForm() {
      const it = this.item;
      if (!this.weight) this.minUnit = "g";
      if (it.min_is_default) { this.minInput = ""; return; }
      this.minInput = this.minUnit === "spools" && this.weight ? String(Math.round((it.min_g / this.weight) * 100) / 100).replace(".", ",") : String(Math.round(it.min_g));
    },
    setUnit(u) {
      if (u === this.minUnit || (u === "spools" && !this.weight)) return;
      const v = this.parseNum(this.minInput);
      if (v !== null) {
        this.minInput = u === "g" ? String(Math.round(v * this.weight)) : String(Math.round((v / this.weight) * 100) / 100).replace(".", ",");
      }
      this.minUnit = u;
    },
    parseNum(t) {
      if (t === null || t === undefined || String(t).trim() === "") return null;
      const n = Number(String(t).trim().replace(",", "."));
      return Number.isFinite(n) ? n : NaN;
    },
    minPreview() {
      const v = this.parseNum(this.minInput);
      if (v === null) return `Standard: ${this.defaultLabel()}`;
      if (Number.isNaN(v) || v < 0) return "Bitte eine Zahl ≥ 0 eingeben";
      const g = this.minUnit === "spools" ? v * this.weight : v;
      return this.weight ? `= ${String((g / this.weight).toFixed(1)).replace(".", ",")} Spulen (${fmtWeight(g)})` : `= ${fmtWeight(g)}`;
    },
    defaultLabel() {
      const d = this.data;
      const g = d.default_min_g;
      return this.weight ? `${String(d.default_min_spools).replace(".", ",")} Spulen (${fmtWeight(g)})` : fmtWeight(g);
    },
    resetExtraForm() {
      const form = {};
      for (const f of this.editFields) {
        const v = this.item.extra[f.key];
        if (f.filter === "range") form[f.key] = [v && v[0] != null ? v[0] : "", v && v[1] != null ? v[1] : ""];
        else if (f.field_type === "choice" && f.multi) form[f.key] = Array.isArray(v) ? [...v] : [];
        else if (f.field_type === "boolean") form[f.key] = v === true ? "yes" : (v === false ? "no" : "");
        else if (f.field_type === "datetime") form[f.key] = typeof v === "string" ? v.slice(0, 16) : "";
        else form[f.key] = v === null || v === undefined ? "" : v;
      }
      this.extraForm = form; this.dirtyExtras = false;
    },
    async patch(body, okText) {
      this.busy = true;
      try {
        this.data = await api("PATCH", `/api/filaments/${this.fid}/settings`, body);
        this.resetMinForm();
        toast(okText, "success");
        return true;
      } catch (e) { toast(e.message, "error"); return false; } finally { this.busy = false; }
    },
    async toggleCore() {
      const on = !this.item.core;
      await this.patch({ stammsortiment: on }, on ? "Im Stammsortiment" : "Nicht mehr im Stammsortiment");
    },
    async saveMin() {
      const v = this.parseNum(this.minInput);
      if (v !== null && (Number.isNaN(v) || v < 0)) { toast("Mindestbestand muss eine Zahl ≥ 0 sein", "warn"); return; }
      const grams = v === null ? null : Math.round((this.minUnit === "spools" ? v * this.weight : v) * 10) / 10;
      await this.patch({ mindestbestand_g: grams }, grams === null ? "Mindestbestand: Standard" : `Mindestbestand ${fmtWeight(grams)} gespeichert`);
    },
    async resetMin() { this.minInput = ""; await this.saveMin(); },
    extraValue(f) {
      const v = this.extraForm[f.key];
      if (f.filter === "range") return v[0] === "" && v[1] === "" ? null : v.map((x) => (x === "" ? null : Number(String(x).replace(",", "."))));
      if (f.field_type === "boolean") return v === "" ? null : v === "yes";
      if (f.field_type === "choice" && f.multi) return v.length ? v : null;
      if (f.field_type === "integer" || f.field_type === "float") return v === "" || v === null ? null : String(v);
      return v === "" ? null : v;
    },
    toggleChoice(f, c) {
      const list = this.extraForm[f.key];
      const i = list.indexOf(c);
      if (i >= 0) list.splice(i, 1); else list.push(c);
      this.dirtyExtras = true;
    },
    async saveExtras() {
      const extras = {};
      for (const f of this.editFields) extras[f.key] = this.extraValue(f);
      if (await this.patch({ extras }, "Extrafelder gespeichert")) this.resetExtraForm();
    },
    async ordered() {
      try { await api("POST", `/api/reorder/${this.fid}/ordered`); toast("Als bestellt markiert", "success"); this.load(true); } catch (e) { toast(e.message, "error"); }
    },
    async reopen() {
      try { await api("POST", `/api/reorder/${this.fid}/reopen`); toast("Bestellung zurückgenommen", "success"); this.load(true); } catch (e) { toast(e.message, "error"); }
    },
    spoolmanLink() { return this.data && this.data.spoolman_url ? `${this.data.spoolman_url}/filament/show/${this.fid}` : null; },
    coreValue(c) {
      if (c.value === null || c.value === undefined || c.value === "") return "–";
      if (c.key === "weight" || c.key === "spool_weight") return fmtWeight(c.value);
      if (c.key === "price") return fmtPrice(c.value);
      if (c.key === "density") return `${String(c.value).replace(".", ",")} g/cm³`;
      if (c.key === "diameter") return `${String(c.value).replace(".", ",")} mm`;
      if (c.key.startsWith("settings_")) return `${c.value} °C`;
      return String(c.value);
    },
  };
}

function orderPage() {
  return {
    low: [], ordered: [], summary: null, loading: true,
    init() {
      this.load();
      let t = null;
      const reload = () => { clearTimeout(t); t = setTimeout(() => this.load(true), 600); };
      window.addEventListener("spool-changed", reload);
      window.addEventListener("filament-changed", reload);
    },
    async load(quiet = false) {
      if (!quiet) this.loading = true;
      try {
        const r = await api("GET", "/api/reorder");
        this.low = r.low; this.ordered = r.ordered; this.summary = r.summary;
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    async mark(i) {
      try { await api("POST", `/api/reorder/${i.filament_id}/ordered`); toast(`${i.label}: als bestellt markiert`, "success"); this.load(true); } catch (e) { toast(e.message, "error"); }
    },
    async reopen(i) {
      const ok = await Alpine.store("confirm").ask({
        title: "Bestellung zurücknehmen?", message: `${i.label} gilt danach wieder als knapp.`, confirmText: "Zurücknehmen",
      });
      if (!ok) return;
      try { await api("POST", `/api/reorder/${i.filament_id}/reopen`); toast("Bestellung zurückgenommen", "success"); this.load(true); } catch (e) { toast(e.message, "error"); }
    },
    summaryText() {
      const s = this.summary;
      if (!s) return "";
      const parts = [`${s.sorts} ${s.sorts === 1 ? "Sorte" : "Sorten"}`];
      if (s.spools) parts.push(`${s.spools} ${s.spools === 1 ? "Spule" : "Spulen"} vorgeschlagen`);
      if (s.grams_only) parts.push(`${s.grams_only} ohne Spulengewicht (nur g)`);
      return parts.join(" · ");
    },
  };
}
