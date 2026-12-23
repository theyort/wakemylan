// Journal en temps réel : requêtes HTTP, journaux applicatifs et audit (administrateurs).
import { api, store, dateTime, dtf, LOG_MAX } from '../store.js';
import { t } from '../i18n.js';
import { UI_COMPONENTS, downloadBlob } from '../ui.js';
// heure à la seconde (identique à toLocaleTimeString(…, { hour12: false }))
const TIME = { hour: 'numeric', minute: 'numeric', second: 'numeric', hour12: false };

const SOURCES = [['http', 'HTTP'], ['app', 'Application'], ['audit', 'Audit']];
const LEVELS = [['INFO', 'Info'], ['WARNING', 'Avertissement'], ['ERROR', 'Erreur']];
const CODES = ['2xx', '3xx', '4xx', '5xx'];
const NO_SHORTCUT = ['input', 'textarea', 'select', 'button', 'a', '[role=button]', '[contenteditable]'].join(',');

export default {
  components: UI_COMPONENTS,
  data: () => ({
    sources: { http: true, app: true, audit: true },
    levels: { INFO: true, WARNING: true, ERROR: true },
    codes: { '2xx': true, '3xx': true, '4xx': true, '5xx': true },
    q: '', paused: false, frozen: null, follow: true, hideStatic: true, loaded: false,
    SOURCES, LEVELS, CODES,
  }),
  async created() {
    // historique récent, fusionné avec les lignes déjà reçues en direct (sans doublon)
    const r = await api('/logs?limit=' + LOG_MAX);
    const byId = new Map([...r.entries, ...store.logs].map(e => [e.id, Vue.markRaw(e)]));
    store.logs = [...byId.values()].sort((a, b) => a.id - b.id).slice(-LOG_MAX);
    this.loaded = true;
    this.$nextTick(this.scrollEnd);
  },
  mounted() { window.addEventListener('keydown', this.onKey); },
  beforeUnmount() { window.removeEventListener('keydown', this.onKey); },
  computed: {
    lastId() { return store.logs.length ? store.logs[store.logs.length - 1].id : 0; },
    rows() {
      const src = this.frozen || store.logs;
      const q = this.q.trim().toLowerCase();
      const out = src.filter(e => {
        if (!this.sources[e.source]) return false;
        const lvl = e.level === 'CRITICAL' ? 'ERROR' : e.level;
        if (this.levels[lvl] === false) return false;
        if (e.source === 'http') {
          const fam = `${String(e.http?.status || 0)[0]}xx`;
          if (this.codes[fam] === false) return false;
          if (this.hideStatic && /^GET \/api\/(settings\/(influx|mqtt|syslog)\/status|logs)/.test(e.msg)) return false;
        }
        return !q || (e.msg + ' ' + e.logger + ' ' + (e.http?.client || '') + ' ' + (e.http?.user || '')).toLowerCase().includes(q);
      });
      return out.slice(-1500);                   // affichage borné : le reste reste téléchargeable
    },
    counts() {
      const c = { http: 0, app: 0, audit: 0, ERROR: 0, WARNING: 0, httpErr: 0, recent: 0 };
      const since = Date.now() / 1000 - 300;
      for (const e of store.logs) {
        c[e.source]++;
        if (e.level === 'ERROR' || e.level === 'CRITICAL') c.ERROR++; else if (e.level === 'WARNING') c.WARNING++;
        if (e.http?.status >= 400) c.httpErr++;
        if (e.ts >= since) c.recent++;
      }
      return c;
    },
    // tuile correspondant aux filtres en cours (aucune si la combinaison est personnalisée)
    activeTile() {
      const on = g => Object.keys(this[g]).filter(k => this[g][k]);
      const src = on('sources'), lvl = on('levels');
      if (src.length === 3 && lvl.length === 3) return 'all';
      if (src.length === 1 && lvl.length === 3) return src[0];
      if (src.length === 3 && lvl.length === 1 && lvl[0] !== 'INFO') return lvl[0];
      return '';
    },
    tiles() {
      const c = this.counts, a = store.logs.length;
      return [
        { k: 'all', label: 'Lignes en mémoire', n: a, cls: '', sub: t('{0} sur 5 min', c.recent) },
        { k: 'http', label: 'Requêtes HTTP', n: c.http, cls: 'info', sub: c.httpErr ? t('{0} en erreur (4xx, 5xx)', c.httpErr) : '' },
        { k: 'app', label: 'Application', n: c.app, cls: 'up' },
        { k: 'audit', label: 'Audit', n: c.audit, cls: '' },
        { k: 'WARNING', label: 'Avertissements', n: c.WARNING, cls: c.WARNING ? 'pending' : '' },
        { k: 'ERROR', label: 'Erreurs', n: c.ERROR, cls: c.ERROR ? 'down' : '' },
      ];
    },
  },
  watch: {
    // dernier identifiant (et non la longueur, qui ne bouge plus une fois la mémoire pleine)
    lastId() { if (!this.paused && this.follow) this.$nextTick(this.scrollEnd); },
  },
  methods: {
    time(ts) { return dtf(TIME).format(ts * 1000) + '.' + String(Math.floor((ts % 1) * 1000)).padStart(3, '0'); },
    dateTime,
    scrollEnd() { const el = this.$refs.box; if (el) el.scrollTop = el.scrollHeight; },
    onScroll() {
      const el = this.$refs.box;
      if (!el) return;                              // défilement signalé après avoir quitté la page
      this.follow = el.scrollHeight - el.scrollTop - el.clientHeight < 40;   // remonter pour lire = suivi suspendu
    },
    togglePause() {
      this.paused = !this.paused;
      this.frozen = this.paused ? [...store.logs] : null;
      if (!this.paused) this.$nextTick(this.scrollEnd);
    },
    only(group, key) {                            // clic droit : ne garder que ce filtre
      for (const k of Object.keys(this[group])) this[group][k] = k === key;
    },
    all(group) { for (const k of Object.keys(this[group])) this[group][k] = true; },
    pick(k) {                                     // tuile : une source ou un niveau seul ; second clic = tout afficher
      const reset = this.activeTile === k || k === 'all';
      this.all('sources'); this.all('levels');
      if (reset) return;
      if (k in this.sources) this.only('sources', k); else this.only('levels', k);
    },
    clearView() { store.logs = []; this.frozen = this.paused ? [] : null; },
    download() {
      const lines = this.rows.map(e => `${new Date(e.ts * 1000).toISOString()} ${e.level.padEnd(7)} ${e.source.padEnd(5)} ${e.logger}: ${e.msg}`);
      downloadBlob(lines.join('\n') + '\n', `wakemylan-journal-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.txt`);
    },
    onKey(ev) {
      // champ de saisie, ou bouton / lien qui a le focus (Espace et Entrée doivent l'activer) : pas de raccourci
      if (ev.target.closest(NO_SHORTCUT) || ev.ctrlKey || ev.metaKey || ev.altKey) {
        if (ev.key === 'Escape' && ev.target === this.$refs.search) { this.q = ''; ev.target.blur(); }
        return;
      }
      const k = ev.key.toLowerCase();
      if (k === ' ') { ev.preventDefault(); this.togglePause(); }
      else if (k === '/') { ev.preventDefault(); this.$refs.search.focus(); }
      else if (k === '1') this.sources.http = !this.sources.http;
      else if (k === '2') this.sources.app = !this.sources.app;
      else if (k === '3') this.sources.audit = !this.sources.audit;
      else if (k === 'e') { const onlyErr = this.levels.ERROR && !this.levels.INFO && !this.levels.WARNING; onlyErr ? this.all('levels') : this.only('levels', 'ERROR'); }
      else if (k === 'w') { this.levels.INFO = !this.levels.INFO; }
      else if (k === 'a') { this.all('sources'); this.all('levels'); this.all('codes'); this.q = ''; }
      else if (k === 'end') { this.follow = true; this.scrollEnd(); }
    },
    lvlClass: e => ({ ERROR: 'down', CRITICAL: 'down', WARNING: 'pending' }[e.level] || ''),
    codeClass: s => (s >= 500 ? 'down' : s >= 400 ? 'pending' : s >= 300 ? 'info' : 'up'),
  },
  setup() { return { store }; },
  template: `
  <div class="logs-page">
    <div class="page-head"><h1>Journal</h1>
      <span class="live" :class="{ on: store.wsOnline && !paused }">{{ paused ? 'En pause' : 'En direct' }}</span>
      <div class="actions">
        <button class="btn" :class="{ primary: paused }" @click="togglePause" title="Raccourci : Espace"><i :class="paused ? 'i-play' : 'i-pause'"></i> {{ paused ? 'Reprendre' : 'Pause' }}</button>
        <button class="btn" @click="download">⇩ Télécharger</button>
        <button class="btn" @click="clearView">Effacer l'affichage</button>
      </div>
    </div>

    <kpi-bar :tiles="tiles" :active="activeTile" @pick="pick"></kpi-bar>
    <div class="card">
      <div class="toolbar log-filters">
        <input ref="search" type="search" v-model="q" placeholder="Filtrer (texte, IP, utilisateur…)  —  touche /">
        <div class="chips" title="Clic droit : ne garder que celui-ci">
          <button v-for="([k, l], i) in SOURCES" :key="k" class="chip" :class="{ active: sources[k] }"
                  @click="sources[k] = !sources[k]" @contextmenu.prevent="only('sources', k)">{{ l }} <span class="muted">{{ counts[k] }}</span><kbd>{{ i + 1 }}</kbd></button>
        </div>
        <div class="chips">
          <button v-for="[k, l] in LEVELS" :key="k" class="chip" :class="['lvl-' + k, { active: levels[k] }]"
                  @click="levels[k] = !levels[k]" @contextmenu.prevent="only('levels', k)">{{ l }}
            <span v-if="counts[k]" class="muted">{{ counts[k] }}</span></button>
        </div>
        <div class="chips" v-if="sources.http">
          <button v-for="c in CODES" :key="c" class="chip mono" :class="{ active: codes[c] }"
                  @click="codes[c] = !codes[c]" @contextmenu.prevent="only('codes', c)">{{ c }}</button>
        </div>
        <label class="check small"><input type="checkbox" v-model="hideStatic"> Masquer les rafraîchissements automatiques</label>
      </div>
      <div ref="box" class="log-box mono" @scroll="onScroll">
        <div v-if="loaded && !rows.length" class="empty">Aucune ligne ne correspond aux filtres.</div>
        <div v-for="e in rows" :key="e.id" v-memo="[e]" class="log-line" :class="'src-' + e.source">
          <span class="lt" :title="dateTime(e.ts)">{{ time(e.ts) }}</span>
          <span class="badge ls" :class="lvlClass(e)">{{ e.source === 'http' ? 'HTTP' : e.source === 'audit' ? 'AUDIT' : e.level }}</span>
          <template v-if="e.http">
            <span class="badge" :class="codeClass(e.http.status)">{{ e.http.status }}</span>
            <span class="lm"><b>{{ e.http.method }}</b> {{ e.http.path }}</span>
            <span class="muted lx">{{ e.http.ms }} ms · {{ e.http.client }}<template v-if="e.http.user"> · {{ e.http.user }}</template></span>
          </template>
          <template v-else>
            <span class="muted ll">{{ e.logger }}</span>
            <span class="lm">{{ e.msg }}</span>
          </template>
        </div>
      </div>
      <div class="log-foot muted small">
        <span>{{ rows.length }} ligne(s) affichée(s) · {{ store.logs.length }} en mémoire</span>
        <button v-if="!follow && !paused" class="btn sm" @click="follow = true; scrollEnd()">↓ Revenir au direct</button>
        <span class="keys">Raccourcis : <kbd>Espace</kbd> pause · <kbd>/</kbd> recherche · <kbd>1</kbd><kbd>2</kbd><kbd>3</kbd> sources ·
          <kbd>E</kbd> erreurs seules · <kbd>W</kbd> masquer les infos · <kbd>A</kbd> tout afficher</span>
      </div>
    </div>
  </div>`,
};
