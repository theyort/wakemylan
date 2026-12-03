import { api, store, toast, statusOf } from '../store.js';
import { PERIODS, WIDTHS, GRID_COLS, MAX_ROWS, svcBodyHtml, uptimeText } from '../status-common.js';

const blank = () => ({ id: null, title: '', description: '', show_latency: true, enabled: true,
  period_days: 90, page_width: 'normal', monitors: [] });
const DEFAULT_W = { normal: 12, wide: 6, full: 4 };          // largeur d'un bloc ajouté
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export default {
  data: () => ({ list: [], f: null, error: '', busy: false, add: '', preview: {}, drag: null, resizing: null,
    PERIODS, WIDTHS, GRID_COLS }),
  created() { this.load(); },
  beforeUnmount() { clearTimeout(this.previewTimer); this.endPointer?.(); },
  computed: {
    available() {
      const used = new Set(this.f?.monitors.map(m => m.id));
      return Object.values(store.monitors).filter(m => !used.has(m.id)).sort((a, b) => a.name.localeCompare(b.name));
    },
    previewKey() { return this.f ? `${this.f.period_days}|${this.f.monitors.map(m => m.id).join(',')}` : ''; },
  },
  watch: {
    previewKey(k) {
      clearTimeout(this.previewTimer);
      if (k) this.previewTimer = setTimeout(() => this.loadPreview(), 250);
    },
  },
  methods: {
    async load() { this.list = await api('/status-pages'); },
    url(p) { return location.origin + p.path; },
    edit(p) {
      this.error = ''; this.add = ''; this.preview = {};
      this.f = p ? { ...blank(), ...p, show_latency: !!p.show_latency, enabled: !!p.enabled,
        monitors: p.monitors.map(m => ({ w: GRID_COLS, h: 1, show_chart: false, ...m })) } : blank();
      window.scrollTo({ top: 0 });
    },
    async loadPreview() {
      if (!this.f?.monitors.length) { this.preview = {}; return; }
      try {
        this.preview = await api(`/status-pages/preview?period=${this.f.period_days}&ids=${this.f.monitors.map(m => m.id).join(',')}`);
      } catch (e) { /* aperçu indisponible : la disposition reste modifiable */ }
    },
    name(id) { return store.monitors[id]?.name || `moniteur #${id}`; },
    st(id) { return statusOf(store.monitors[id]); },
    hasLat(id) { return !!this.preview[id]?.has_latency; },
    body(m) {
      const p = this.preview[m.id];
      return p ? svcBodyHtml(p.blocks, p.bucket, this.f.period_days, m.show_chart) : '';
    },
    uptime(m) { const p = this.preview[m.id]; return p ? uptimeText(p, this.f.period_days) : ''; },
    addMonitor() {
      if (this.add) this.f.monitors.push({ id: Number(this.add), label: '', w: DEFAULT_W[this.f.page_width] || 12, h: 1, show_chart: false });
      this.add = '';
    },
    chartToggled(m) { if (m.show_chart && m.h < 2) m.h = 2; },
    // ---- souris : déplacer un bloc (poignée) ou le redimensionner (coin bas-droit)
    track(e, move, done) {
      e.preventDefault();
      const up = () => { this.endPointer(); done(); };
      this.endPointer = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up);
        removeEventListener('pointercancel', up); this.endPointer = null; };
      addEventListener('pointermove', move); addEventListener('pointerup', up); addEventListener('pointercancel', up);
    },
    startDrag(e, i) {
      this.drag = i;
      this.track(e, ev => {
        const el = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.sp-editor [data-idx]');
        if (!el) return;
        const j = Number(el.dataset.idx);
        if (j === this.drag) return;
        const arr = this.f.monitors;
        arr.splice(j, 0, arr.splice(this.drag, 1)[0]);
        this.drag = j;
      }, () => { this.drag = null; });
    },
    startResize(e, i) {
      const grid = this.$refs.grid, gs = getComputedStyle(grid);
      const gap = parseFloat(gs.columnGap) || 14;
      const colW = (grid.clientWidth - gap * (GRID_COLS - 1)) / GRID_COLS + gap;
      const rowH = (parseFloat(gs.gridAutoRows) || 96) + (parseFloat(gs.rowGap) || gap);
      const m = this.f.monitors[i], x0 = e.clientX, y0 = e.clientY, w0 = m.w, h0 = m.h;
      this.resizing = i;
      this.track(e, ev => {
        m.w = clamp(Math.round(w0 + (ev.clientX - x0) / colW), 3, GRID_COLS);
        m.h = clamp(Math.round(h0 + (ev.clientY - y0) / rowH), m.show_chart ? 2 : 1, MAX_ROWS);
      }, () => { this.resizing = null; });
    },
    async save() {
      this.error = ''; this.busy = true;
      const { id, title, description, show_latency, enabled, period_days, page_width, monitors } = this.f;
      try {
        await api(id ? `/status-pages/${id}` : '/status-pages', { method: id ? 'PUT' : 'POST',
          body: { title, description: description || null, show_latency, enabled, period_days, page_width,
            monitors: monitors.map(({ id, label, w, h, show_chart }) => ({ id, label, w, h, show_chart })) } });
        toast('Page de statut enregistrée', 'up');
        this.f = null; await this.load();
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async regenerate(p) {
      if (!confirm("Générer un nouveau lien ? L'ancien lien cessera immédiatement de fonctionner.")) return;
      await api(`/status-pages/${p.id}/regenerate`, { method: 'POST' });
      toast('Nouveau lien généré', 'up'); this.load();
    },
    async remove(p) {
      if (!confirm(`Supprimer la page « ${p.title} » ?`)) return;
      await api(`/status-pages/${p.id}`, { method: 'DELETE' });
      if (this.f?.id === p.id) this.f = null;
      this.load();
    },
    async copy(p, ev) {
      const text = this.url(p);
      try { await navigator.clipboard.writeText(text); toast('Lien copié', 'up'); }
      catch (e) {                                   // http sur le réseau local : pas d'API presse-papiers
        const input = ev.target.closest('.link-row').querySelector('input');
        input.select(); toast('Lien sélectionné : Ctrl+C pour le copier');
      }
    },
  },
  template: `
  <div>
    <template v-if="!f">
      <div class="page-head"><h1>Pages de statut</h1>
        <div class="actions"><button class="btn primary" @click="edit(null)">+ Nouvelle page</button></div></div>
      <p class="muted" style="margin:-8px 0 18px">Une page de statut se consulte <b>sans compte</b>, via un lien secret impossible
        à deviner. Elle n'affiche que le nom choisi pour chaque moniteur, son état et sa disponibilité : jamais d'adresse IP ni d'URL.</p>
      <div class="card">
        <div v-if="!list.length" class="empty">Aucune page de statut.</div>
        <div class="mon-list">
          <div v-for="p in list" :key="p.id" class="mon-row" style="grid-template-columns:minmax(0,1fr)">
            <div class="info">
              <div class="t">{{ p.title }} <span v-if="!p.enabled" class="badge">désactivée</span>
                <span class="badge">{{ p.monitors.length }} moniteur(s)</span>
                <span class="badge">{{ PERIODS[p.period_days] }}</span></div>
              <div class="link-row" style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">
                <input type="text" class="mono" :value="url(p)" readonly style="flex:1;min-width:220px" @focus="$event.target.select()">
                <button class="btn sm" @click="copy(p, $event)">Copier</button>
                <a class="btn sm" :href="p.path" target="_blank" rel="noopener">Ouvrir ↗</a>
              </div>
              <div style="display:flex;gap:6px;margin-top:8px">
                <button class="btn sm" @click="edit(p)">✎ Personnaliser</button>
                <button class="btn sm" @click="regenerate(p)">↻ Nouveau lien</button>
                <button class="btn sm danger" @click="remove(p)">Supprimer</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <form v-else class="form" @submit.prevent="save">
      <div class="page-head"><h1>{{ f.id ? 'Personnaliser la page' : 'Nouvelle page de statut' }}</h1>
        <div class="actions">
          <a v-if="f.path" class="btn" :href="f.path" target="_blank" rel="noopener">Ouvrir la page ↗</a>
          <button type="button" class="btn" @click="f = null">Annuler</button>
          <button class="btn primary" :disabled="busy">Enregistrer</button>
        </div></div>
      <div v-if="error" class="error-box">{{ error }}</div>

      <div class="card card-pad form">
        <div class="form-grid">
          <label class="field"><span>Titre</span><input type="text" v-model="f.title" placeholder="ex. Services de la maison" required></label>
          <label class="field"><span>Durée d'observation</span>
            <select v-model.number="f.period_days"><option v-for="(l, d) in PERIODS" :key="d" :value="Number(d)">{{ l }}</option></select>
            <span class="hint">Historique en barres et graphiques sur cette durée.</span></label>
          <label class="field"><span>Largeur de la page</span>
            <select v-model="f.page_width"><option v-for="(l, k) in WIDTHS" :key="k" :value="k">{{ l }}</option></select></label>
        </div>
        <label class="field"><span>Description (facultatif)</span><textarea v-model="f.description" rows="2"></textarea></label>
        <div style="display:flex;gap:18px;flex-wrap:wrap">
          <label class="check"><input type="checkbox" v-model="f.show_latency"> Afficher le dernier temps de réponse</label>
          <label class="check"><input type="checkbox" v-model="f.enabled"> Page accessible</label>
        </div>
      </div>

      <div class="card card-pad form">
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <h2 style="margin:0;flex:1">Disposition</h2>
          <select v-model="add" style="max-width:320px"><option value="">— Ajouter un moniteur —</option>
            <option v-for="m in available" :key="m.id" :value="m.id">{{ m.name }}</option></select>
          <button type="button" class="btn" @click="addMonitor" :disabled="!add">Ajouter</button>
        </div>
        <p class="muted small" style="margin:0">Glissez la poignée ⋮⋮ pour déplacer un bloc, tirez son coin inférieur droit pour
          le redimensionner (largeur en douzièmes de page, hauteur en rangées). Le nom public peut être modifié directement.</p>

        <div class="sp-editor" :class="f.page_width">
          <div v-if="!f.monitors.length" class="empty">Ajoutez des moniteurs pour composer la page.</div>
          <div class="sp-grid" ref="grid">
            <div v-for="(m, i) in f.monitors" :key="m.id" class="card svc" :data-idx="i"
                 :class="{ dragging: drag === i, resizing: resizing === i }"
                 :style="{ gridColumn: 'span ' + m.w, gridRow: 'span ' + m.h }">
              <div class="svc-head">
                <span class="grip" title="Glisser pour déplacer" @pointerdown="startDrag($event, i)">⋮⋮</span>
                <input class="label-in" v-model="m.label" :placeholder="name(m.id)" maxlength="100" :title="'Nom public — moniteur : ' + name(m.id)">
                <span class="badge" :class="st(m.id).cls"><span class="dot" :class="st(m.id).cls"></span>{{ st(m.id).label }}</span>
                <span class="u">{{ uptime(m) }}</span>
                <div class="tools">
                  <label class="check small" :title="hasLat(m.id) ? 'Courbe du temps de réponse sur la période' : 'Pas de temps de réponse mesuré pour cette sonde sur la période'">
                    <input type="checkbox" v-model="m.show_chart" :disabled="!hasLat(m.id) && !m.show_chart" @change="chartToggled(m)"> Graphique</label>
                  <button type="button" class="btn ghost icon sm danger" @click="f.monitors.splice(i, 1)" title="Retirer de la page">✕</button>
                </div>
              </div>
              <div style="display:contents" v-html="body(m)"></div>
              <span class="size">{{ m.w }}/12 × {{ m.h }}</span>
              <span class="resize" title="Tirer pour redimensionner" @pointerdown="startResize($event, i)"></span>
            </div>
          </div>
        </div>
      </div>
    </form>
  </div>`,
};
