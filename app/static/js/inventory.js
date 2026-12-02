/* SpoolDesk – Inventurmodus (nur auf /inventur geladen) */
"use strict";

const INV_CHOICES = [
  { key: "minus_bag", label: "Messung − Beutel", short: "− Beutel" },
  { key: "raw", label: "Messung ohne Abzug", short: "ohne Abzug" },
  { key: "before", label: "Wert vor Inventur", short: "vorher" },
];

const INV_CARD = {
  idle: { cls: "bg-zinc-700 text-white", title: "Warte auf Spule", hint: "Spule mit Tag auf die Waage legen" },
  reading: { cls: "bg-amber-400 text-zinc-950", title: "Liegen lassen", hint: "Tag gelesen – wiegt …" },
  again: { cls: "bg-sky-500 text-white", title: "Schon erfasst", hint: "Neue Messung überschreibt die alte" },
  measured: { cls: "bg-emerald-500 text-white", title: "Fertig – runternehmen", hint: "Messung angekommen" },
  timeout: { cls: "bg-orange-500 text-white", title: "Nochmal auflegen", hint: "Tag gelesen, aber keine Messung nach 15 s" },
  error: { cls: "bg-rose-600 text-white", title: "Problem", hint: "" },
};

// Kurze Töne per WebAudio (kein Audio-File nötig)
const invSound = {
  ctx: null,
  unlock() {
    try {
      if (!this.ctx) this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      if (this.ctx.state === "suspended") this.ctx.resume();
    } catch (e) { this.ctx = null; }
  },
  tone(freq, start, dur, type = "sine", gain = 0.18) {
    const c = this.ctx; if (!c) return;
    const o = c.createOscillator(); const g = c.createGain();
    o.type = type; o.frequency.value = freq;
    g.gain.setValueAtTime(gain, c.currentTime + start);
    g.gain.exponentialRampToValueAtTime(0.001, c.currentTime + start + dur);
    o.connect(g); g.connect(c.destination);
    o.start(c.currentTime + start); o.stop(c.currentTime + start + dur + 0.02);
  },
  ok() { this.tone(880, 0, 0.12); this.tone(1320, 0.14, 0.16); },
  bad() { this.tone(196, 0, 0.45, "sawtooth", 0.12); },
};

function inventoryPage() {
  let feedback = true;
  try { feedback = localStorage.getItem("inv-feedback") !== "off"; } catch (e) {}
  return {
    loading: true, busy: false, active: null, counts: {}, card: { phase: "idle" }, recent: [], items: [], events: [],
    params: { bag_weight: 0, threshold: 20 }, lastReport: null, feedback,
    keypad: "", lookupResult: null, noNumberOpen: false, confirming: null, abortOpen: false, abortReset: true,
    ev: null, onlyDeviations: true, applyResult: null, wakeLock: null, wakeHint: false, _reloadTimer: null,

    async init() {
      await this.load();
      window.addEventListener("inventory-state", (e) => this.onState(e.detail));
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") { this.load(); this.requestWakeLock(); }
      });
      this.requestWakeLock();
    },

    // ---------------------------------------------------------------- Laden
    get phase() { return this.active ? this.active.phase : null; },
    async load() {
      try {
        const s = await api("GET", "/api/inventory");
        this.apply(s);
        this.items = s.items || []; this.events = s.events || []; this.lastReport = s.last_report;
        if (this.phase === "evaluate" || this.phase === "result") await this.loadEvaluation();
      } catch (e) { toast(e.message, "error"); } finally { this.loading = false; }
    },
    apply(s) {
      this.active = s.active; this.counts = s.counts || {}; this.card = s.card || { phase: "idle" };
      this.recent = s.recent || []; if (s.params) this.params = { ...s.params };
    },
    onState(s) {
      const prevTs = this.card && this.card.ts;
      const phaseBefore = this.phase;
      this.apply(s);
      if (this.card && this.card.ts !== prevTs) this.signal(this.card.phase);
      // Listen (Offen, ohne Nummer) etwas verzögert nachladen
      clearTimeout(this._reloadTimer);
      this._reloadTimer = setTimeout(() => this.reloadItems(), 400);
      if (!this.active && phaseBefore) this.load();
    },
    async reloadItems() {
      if (!this.active) return;
      try {
        const s = await api("GET", "/api/inventory");
        this.items = s.items || []; this.events = s.events || [];
      } catch (e) { /* still */ }
    },

    // ---------------------------------------------------------------- Feedback
    toggleFeedback() {
      this.feedback = !this.feedback;
      try { localStorage.setItem("inv-feedback", this.feedback ? "on" : "off"); } catch (e) {}
      if (this.feedback) { invSound.unlock(); invSound.ok(); }
    },
    signal(phase) {
      if (!this.feedback) return;
      if (phase === "measured") {
        invSound.ok();
        if (navigator.vibrate) navigator.vibrate(80);
      } else if (phase === "error") {
        invSound.bad();
        if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
      }
    },
    async requestWakeLock() {
      if (this.phase !== "capture") return;
      if ("wakeLock" in navigator && window.isSecureContext) {
        try { this.wakeLock = await navigator.wakeLock.request("screen"); } catch (e) { this.wakeLock = null; }
        return;
      }
      let shown = false;
      try { shown = localStorage.getItem("inv-wakelock-hint") === "1"; } catch (e) {}
      if (!shown) {
        this.wakeHint = true;
        try { localStorage.setItem("inv-wakelock-hint", "1"); } catch (e) {}
      }
    },

    // ---------------------------------------------------------------- Start / Phasen
    async start() {
      const ok = await Alpine.store("confirm").ask({
        title: "Inventur starten?",
        message: "Der aktuelle Stand aller nicht archivierten Spulen wird eingefroren. Danach jede Spule auf die Waage legen oder manuell bestätigen.\nWährend des Erfassens wird nichts korrigiert.",
        confirmText: "Starten",
      });
      if (!ok) return;
      invSound.unlock();
      this.busy = true;
      try { const s = await api("POST", "/api/inventory/start"); this.apply(s); this.items = s.items || []; this.events = s.events || []; this.requestWakeLock(); }
      catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    async setPhase(phase) {
      this.busy = true;
      try {
        const s = await api("POST", "/api/inventory/phase", { phase });
        this.apply(s);
        if (phase === "evaluate") await this.loadEvaluation(); else this.requestWakeLock();
        window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },

    // ---------------------------------------------------------------- Erfassen
    get progress() {
      const c = this.counts; const total = c.total || 0;
      return total ? Math.round(((c.weighed || 0) + (c.confirmed || 0) + (c.archived || 0)) / total * 100) : 0;
    },
    get cardStyle() { return INV_CARD[this.card.phase] || INV_CARD.idle; },
    get openItems() {
      return this.items.filter((i) => i.state === "open")
        .sort((a, b) => (a.number ?? 1e9) - (b.number ?? 1e9) || a.spool_id - b.spool_id);
    },
    get openWithoutNumber() { return this.openItems.filter((i) => !i.number); },
    key(k) {
      if (k === "del") this.keypad = this.keypad.slice(0, -1);
      else if (k === "ok") this.lookup();
      else if (this.keypad.length < 5) this.keypad += k;
      if (k !== "ok") this.lookupResult = null;
    },
    async lookup() {
      if (!this.keypad) return;
      try {
        const r = await api("GET", `/api/inventory/lookup?number=${this.keypad}`);
        this.lookupResult = r.items;
        if (!r.items.length) toast(`Keine Spule mit Nummer ${this.keypad} in dieser Inventur`, "warn");
      } catch (e) { toast(e.message, "error"); }
    },
    async confirmItem(item) {
      if (this.confirming) return;
      this.confirming = item.spool_id;
      try {
        await api("POST", `/api/inventory/items/${item.spool_id}/confirm`);
        toast(`${item.number ? "#" + item.number : spoolTitle(item)} bestätigt`, "success");
        this.keypad = ""; this.lookupResult = null;
        // sofort aus "Offen" nehmen, Server-Stand kommt per SSE hinterher
        const local = this.items.find((i) => i.spool_id === item.spool_id);
        if (local) local.state = "confirmed";
        await this.reloadItems();
      } catch (e) { toast(e.message, "error"); } finally { this.confirming = null; }
    },
    async undo(item) {
      try {
        await api("POST", `/api/inventory/items/${item.spool_id}/undo`);
        toast(`${item.number ? "#" + item.number : spoolTitle(item)} wieder offen`, "info");
        await this.reloadItems();
      } catch (e) { toast(e.message, "error"); }
    },
    stateLabel(s) { return { open: "offen", weighed: "gewogen", confirmed: "bestätigt", archived: "archiviert" }[s] || s; },
    async archiveItem(item) {
      const name = item.number ? "#" + item.number : spoolTitle(item);
      const ok = await Alpine.store("confirm").ask({
        title: `${name} archivieren?`,
        message: `${spoolTitle(item)} (${item.vendor || "ohne Hersteller"}, ${fmtWeight(item.before_remaining)}) wird sofort in Spoolman archiviert. ` +
          "Die Nummer wird frei und die NFC-ID geleert.\nDas passiert jetzt – nicht erst beim Übernehmen.",
        confirmText: "Archivieren", danger: true,
      });
      if (!ok || this.confirming) return;
      this.confirming = item.spool_id;
      try {
        await api("POST", `/api/inventory/items/${item.spool_id}/archive-now`, { confirm: true });
        toast(`${name} archiviert`, "success");
        const local = this.items.find((i) => i.spool_id === item.spool_id);
        if (local) local.state = "archived";
        await this.reloadItems();
      } catch (e) { toast(e.message, "error"); } finally { this.confirming = null; }
    },

    // ---------------------------------------------------------------- Auswerten
    async loadEvaluation() {
      try { this.ev = await api("GET", "/api/inventory/evaluation"); } catch (e) { toast(e.message, "error"); }
    },
    async saveParams() {
      try {
        const bag = this.params.bag_weight === "" || this.params.bag_weight === null ? 0 : Number(this.params.bag_weight);
        const thr = this.params.threshold === "" || this.params.threshold === null ? 0 : Number(this.params.threshold);
        this.params = await api("POST", "/api/inventory/params", { bag_weight: bag, threshold: thr });
        await this.loadEvaluation();
      } catch (e) { toast(e.message, "error"); }
    },
    paramsChanged() { clearTimeout(this._pt); this._pt = setTimeout(() => this.saveParams(), 350); },
    get visibleRows() {
      if (!this.ev) return [];
      if (!this.onlyDeviations) return this.ev.rows;
      return this.ev.rows.filter((r) => r.deviates || r.heavier_than_start || r.changed_elsewhere || r.choice !== r.default_choice);
    },
    async setChoice(row, choice) {
      row.choice = choice;
      try { await api("POST", "/api/inventory/choice", { choice, spool_ids: [row.spool_id] }); await this.loadEvaluation(); }
      catch (e) { toast(e.message, "error"); }
    },
    async setAll(choice) {
      try { await api("POST", "/api/inventory/choice", { choice }); await this.loadEvaluation(); toast("Auswahl für alle gesetzt", "success"); }
      catch (e) { toast(e.message, "error"); }
    },
    async setArchive(row, value) {
      row.archive = value;
      try { await api("POST", `/api/inventory/items/${row.spool_id}/archive`, { archive: value }); await this.loadEvaluation(); }
      catch (e) { toast(e.message, "error"); }
    },
    summaryText() {
      if (!this.ev) return "";
      const c = this.ev.counts;
      return `${c.minus_bag} Messung − Beutel, ${c.before} vor Inventur, ${c.raw} ohne Abzug, ${this.ev.archive_count} archivieren`;
    },
    fmtDelta(d) { if (d === null || d === undefined) return "–"; const r = Math.round(d); return (r > 0 ? "+" : "") + r + " g"; },
    eventLabel(k) {
      return { empty_tag: "Leerer/unlesbarer Tag", unknown_tag: "Unbekannter Tag", archived_spool: "Archivierte Spule",
        unknown_spool: "Spule existiert nicht" }[k] || k;
    },

    // ---------------------------------------------------------------- Übernehmen
    async applyAll() {
      await this.loadEvaluation();
      const ok = await Alpine.store("confirm").ask({
        title: "Inventur übernehmen?",
        message: `${this.summaryText()}.\nRestgewicht gesamt: ${fmtWeight(this.ev.sum_before)} → ${fmtWeight(this.ev.sum_after)}.\nNur bestätigte Spulen und fehlende ohne Haken bleiben unverändert.`,
        confirmText: "Übernehmen",
      });
      if (!ok) return;
      this.busy = true;
      try {
        const r = await api("POST", "/api/inventory/apply", { confirm: true });
        this.applyResult = r;
        toast(r.ok ? "Inventur übernommen" : `${r.errors} Fehler beim Übernehmen`, r.ok ? "success" : "warn", 6000);
        await this.load();
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    async retry() {
      this.busy = true;
      try {
        const r = await api("POST", "/api/inventory/apply/retry");
        this.applyResult = r;
        toast(r.ok ? "Alles übernommen" : `Weiterhin ${r.errors} Fehler`, r.ok ? "success" : "warn");
        await this.load();
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },
    async closeWithErrors() {
      const ok = await Alpine.store("confirm").ask({ title: "Trotz Fehlern abschließen?", message: "Fehlgeschlagene Spulen bleiben in Spoolman unverändert. Der Bericht vermerkt die Fehler.", confirmText: "Abschließen", danger: true });
      if (!ok) return;
      try { await api("POST", "/api/inventory/close"); await this.load(); } catch (e) { toast(e.message, "error"); }
    },

    // ---------------------------------------------------------------- Abbrechen
    async abort() {
      this.busy = true;
      try {
        const r = await api("POST", "/api/inventory/abort", { confirm: true, reset: this.abortReset });
        this.abortOpen = false; this.ev = null; this.applyResult = null;
        toast(r.ok ? "Inventur abgebrochen" : `Abgebrochen, ${r.errors.length} Spulen konnten nicht zurückgesetzt werden`, r.ok ? "info" : "warn", 6000);
        await this.load();
      } catch (e) { toast(e.message, "error"); } finally { this.busy = false; }
    },

    // ---------------------------------------------------------------- Bericht
    async copyReport(text) {
      try { await navigator.clipboard.writeText(text); toast("Bericht kopiert", "success"); }
      catch (e) {
        const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select();
        try { document.execCommand("copy"); toast("Bericht kopiert", "success"); } catch (e2) { toast("Kopieren nicht möglich", "error"); }
        ta.remove();
      }
    },
  };
}
