import { api, store, can, statusOf, deviceLabel, shortHost, ago, dateTime, pct, ms, duration, exactDuration, ipKey, toast, refreshMonitors, MONITOR_LABELS, monitorTarget, groupRule, monitorTree, hasLatency, isGateway, isPeer, isUpdates, isOmada, misleading, stateWords } from '../store.js';
import { gapLimit } from '../components.js';
import { t, tn, own } from '../i18n.js';
import { UI_COMPONENTS, MONITOR_ICONS, loadPrefs, savePrefs, memberRequired } from '../ui.js';

// ======================================================================= liste
// état simplifié d’un moniteur, pour le bandeau, les filtres et le regroupement
const stateOf = m => (!m.enabled ? 'paused' : { 1: 'up', 0: 'down', 2: 'warn', 4: 'warn', 3: 'maint' }[m.status] || 'unknown');
const STATES = [
  ['down', 'En panne', 'down'], ['warn', 'Dégradés', 'pending'], ['maint', 'Maintenance', 'maint'], ['up', 'En ligne', 'up'],
  ['paused', 'En pause', 'muted'], ['unknown', 'Inconnu', 'muted'],
];
const MON_GROUP_BY = [
  ['tree', 'Par groupe de moniteurs'], ['status', 'Par état'], ['type', 'Par type'], ['device', 'Par appareil'], ['none', 'Sans regroupement'],
];
const MON_VIEWS = [['list', '☰ Liste', 'Affichage en liste'], ['cards', '▦ Cartes', 'Affichage en cartes']];
const MON_PREFS = 'wolw-monitors';
const LAST = String.fromCharCode(0xffff);   // trié après tout le reste

export const MonitorsList = {
  components: UI_COMPONENTS,
  // id / isNew : moniteur ouvert dans le panneau d'édition, à droite de la liste (opérateurs)
  props: ['id', 'isNew'],
  data() {
    return { q: '', filter: this.$route.query.filter || 'all', type: this.$route.query.type || '',
      prefs: loadPrefs(MON_PREFS, { mode: 'list', groupBy: 'tree', collapsed: {}, closed: {} }),
      MON_GROUP_BY, MON_VIEWS, MONITOR_ICONS };
  },
  computed: {
    editing() { return can('operator') && !!(this.id || this.isNew); },
    all() { return Object.values(store.monitors).sort((a, b) => a.name.localeCompare(b.name)); },
    // carte impossible à côté du panneau d’édition : liste seulement
    mode() { return this.editing ? 'list' : this.prefs.mode; },
    counts() {
      const c = { all: this.all.length, up: 0, down: 0, warn: 0, maint: 0, paused: 0, unknown: 0 };
      for (const m of this.all) c[stateOf(m)]++;
      return c;
    },
    uptime() {
      const u = this.all.filter(m => m.enabled && m.uptime_24h != null).map(m => m.uptime_24h);
      return u.length ? u.reduce((a, b) => a + b, 0) / u.length : null;
    },
    tiles() {
      const c = this.counts, active = c.all - c.paused;
      return [
        { k: 'all', label: 'Moniteurs', n: c.all, cls: '', sub: this.uptime != null ? t('Disponibilité 24 h : {0}', pct(this.uptime)) : '' },
        { k: 'up', label: 'En ligne', n: c.up, cls: 'up', bar: active ? Math.round(100 * c.up / active) : 0 },
        { k: 'down', label: 'En panne', n: c.down, cls: c.down ? 'down' : '' },
        { k: 'warn', label: 'Dégradés', n: c.warn, cls: c.warn ? 'pending' : '', sub: 'partiels ou en attente' },
        { k: 'maint', label: 'Maintenance', n: c.maint, cls: c.maint ? 'maint' : '' },
        { k: 'paused', label: 'En pause', n: c.paused, cls: 'muted' },
      ];
    },
    types() {
      const n = {};
      for (const m of this.all) n[m.type] = (n[m.type] || 0) + 1;
      return Object.keys(n).sort((a, b) => (MONITOR_LABELS[a] || a).localeCompare(MONITOR_LABELS[b] || b)).map(k => ({ k, n: n[k] }));
    },
    filtering() { return !!(this.q.trim() || this.filter !== 'all' || this.type); },
    matches() {
      const q = this.q.trim().toLowerCase();
      return this.all.filter(m => (this.filter === 'all' || stateOf(m) === this.filter) && (!this.type || m.type === this.type)
        && (!q || [m.name, m.target, m.device_ip, m.device_name].some(v => v && v.toLowerCase().includes(q))));
    },
    // sections : [{ key, label, icon, items: [{ m, depth, n }] }] ; une seule, sans en-tête, pour l’arborescence
    sections() {
      const by = this.prefs.groupBy, flat = list => list.map(m => ({ m, depth: 0, n: 0 }));
      if (by === 'tree' && this.mode === 'list') {
        return [{ key: '', items: this.filtering ? flat(this.matches) : monitorTree(this.all, this.prefs.closed) }];
      }
      if (by === 'none') return [{ key: '', items: flat(this.matches) }];
      const secs = {}, add = (key, label, order, m, extra) => (secs[key] ||= { key, label, order, items: [], ...extra }).items.push({ m, depth: 0, n: 0 });
      const inList = new Set(this.matches.map(m => m.id));
      if (by === 'tree') {
        // cartes : une section par groupe de moniteurs de premier niveau, avec le groupe et tous ses membres
        const placed = new Set();
        for (const { m } of monitorTree(this.all)) {
          let root = m;
          while (root.parent_id && store.monitors[root.parent_id]) root = store.monitors[root.parent_id];
          if (!inList.has(m.id) || placed.has(m.id)) continue;
          placed.add(m.id);
          if (root.type === 'group') add('g' + root.id, own(root.name), '0' + root.name.toLowerCase(), m, { icon: MONITOR_ICONS.group });
          else add('~', 'Moniteurs indépendants', LAST, m);
        }
      } else {
        for (const m of this.matches) {
          if (by === 'status') { const i = STATES.findIndex(s => s[0] === stateOf(m)); add(STATES[i][0], STATES[i][1], i, m, { cls: STATES[i][2] }); }
          else if (by === 'type') add(m.type, MONITOR_LABELS[m.type] || m.type, (MONITOR_LABELS[m.type] || m.type).toLowerCase(), m, { icon: MONITOR_ICONS[m.type] });
          else if (by === 'device') {
            const label = shortHost(m.device_name) || m.device_ip;
            label ? add('d' + m.device_id, own(label), label.toLowerCase(), m) : add('~', 'Sans appareil associé', LAST, m);
          }
        }
      }
      return Object.values(secs).sort((a, b) => (a.order < b.order ? -1 : a.order > b.order ? 1 : 0)).map(s => ({ ...s,
        up: s.items.filter(x => x.m.enabled && [1, 4].includes(x.m.status)).length,
        down: s.items.filter(x => x.m.enabled && x.m.status === 0).length }));
    },
    count() { return this.sections.reduce((n, s) => n + s.items.length, 0); },
  },
  watch: {
    prefs: { deep: true, handler(p) { savePrefs(MON_PREFS, p); } },
    filter() { this.syncQuery(); },
    type() { this.syncQuery(); },
  },
  created() {
    // la page reste montée d’un moniteur à l’autre (recherche, tri et dépliage conservés) : un lien externe
    // (barre d’état, tableau de bord) qui change le filtre est appliqué ici
    this.$watch(() => this.$route.query, q => { this.filter = q.filter || 'all'; this.type = q.type || ''; });
  },
  mounted() { refreshMonitors().catch(() => {}); },
  // modifications non enregistrées : confirmation avant d'ouvrir un autre moniteur ou de quitter la page
  // (un simple changement de filtre laisse le formulaire ouvert : rien à confirmer)
  beforeRouteUpdate(to, from) { return (to.path === from.path && to.query.clone === from.query.clone) || this.mayLeave(); },
  beforeRouteLeave() { return this.mayLeave(); },
  methods: {
    statusOf, pct, ms, can, monitorTarget, stateWords,
    syncQuery() {
      const query = {};
      if (this.filter !== 'all') query.filter = this.filter;
      if (this.type) query.type = this.type;
      this.$router.replace({ path: this.$route.path, query });
    },
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    toggle(id) { if (this.prefs.closed[id]) delete this.prefs.closed[id]; else this.prefs.closed[id] = true; },
    secKey(s) { return (this.mode === 'cards' ? 'c:' : '') + this.prefs.groupBy + ':' + s.key; },
    isOpen(s) { return !this.prefs.collapsed[this.secKey(s)]; },
    toggleSec(s) { const k = this.secKey(s); if (this.prefs.collapsed[k]) delete this.prefs.collapsed[k]; else this.prefs.collapsed[k] = true; },
    allCollapsed() { return this.sections.every(s => !this.isOpen(s)); },
    toggleAllSecs() {
      const close = !this.allCollapsed(), c = { ...this.prefs.collapsed };
      for (const s of this.sections) { const k = this.secKey(s); if (close) c[k] = true; else delete c[k]; }
      this.prefs.collapsed = c;
    },
    icon(m) { return MONITOR_ICONS[m.type] || MONITOR_ICONS.ping; },
    stCls(m) { return !m.enabled ? '' : (statusOf(m).cls || '') + (m.status === 0 ? ' alert' : ''); },
    // membre obligatoire d’un groupe : info-bulle expliquant son rôle, sinon chaîne vide
    reqOf(m) { return memberRequired(m); },
    pctCls(m) { return m.enabled ? (statusOf(m).cls || 'unknown') : 'unknown'; },
    // un clic ouvre directement l'édition à droite ; lecture seule : la page du moniteur
    link(m) { return can('operator') ? `/monitors/${m.id}/edit` : `/monitors/${m.id}`; },
    go(m) { this.$router.push({ path: this.link(m), query: this.$route.query }); },
    parentName(m) { return m.parent_id && store.monitors[m.parent_id]?.name; },
    mayLeave() { return !this.$refs.form?.dirty || confirm('Abandonner les modifications non enregistrées ?'); },
  },
  setup() { return { MONITOR_LABELS }; },
  template: `
  <div>
    <div class="page-head"><h1>Moniteurs</h1>
      <div class="actions" v-if="can('operator')"><router-link to="/monitors/new" class="btn primary">+ Nouveau moniteur</router-link></div></div>
    <kpi-bar :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div :class="{ 'mon-split': editing }">
    <div class="card list-card mon-side">
      <div class="toolbar">
        <input type="search" v-model="q" placeholder="Rechercher…">
        <select v-if="types.length > 1" v-model="type" class="group-select" aria-label="Type">
          <option value="">Tous les types</option>
          <option v-for="o in types" :key="o.k" :value="o.k">{{ MONITOR_LABELS[o.k] || o.k }} ({{ o.n }})</option>
        </select>
        <select v-model="prefs.groupBy" class="group-select" aria-label="Regrouper">
          <option v-for="[k, l] in MON_GROUP_BY" :key="k" :value="k">{{ l }}</option>
        </select>
        <view-toggle v-if="!editing" v-model="prefs.mode" :options="MON_VIEWS"></view-toggle>
      </div>
      <div v-if="sections.length > 1 || sections[0]?.key" class="sec-tools">
        <span class="muted small">{{ sections.length }} section(s) · {{ count }} moniteur(s)</span>
        <button type="button" class="btn ghost sm" @click="toggleAllSecs">{{ allCollapsed() ? 'Tout déplier' : 'Tout replier' }}</button>
      </div>
      <div v-if="!count" class="empty">Aucun moniteur.</div>

      <section v-for="s in sections" :key="s.key" class="usec">
        <sec-head v-if="s.key" :label="s.label" :open="isOpen(s)" :up="s.up" :down="s.down" :total="s.items.length"
                  :icon="s.icon" @toggle="toggleSec(s)">
          <template #badges><span v-if="s.cls" class="dot" :class="s.cls"></span></template>
        </sec-head>
        <template v-if="!s.key || isOpen(s)">
          <!-- liste -->
          <div v-if="mode === 'list'" class="mon-list">
            <router-link v-for="{ m, depth, n } in s.items" :key="m.id" :to="{ path: link(m), query: $route.query }" class="mon-row mrow"
                         :class="{ 'is-group': m.type === 'group', selected: editing && String(m.id) === String(id), off: !m.enabled }"
                         :style="{ '--depth': depth }">
              <state-icon sm :path="icon(m)" :cls="stCls(m)" :title="statusOf(m).label"></state-icon>
              <div class="info">
                <div class="t">
                  <button v-if="n" class="toggle" @click.prevent.stop="toggle(m.id)" :title="prefs.closed[m.id] ? 'Déplier' : 'Replier'">{{ prefs.closed[m.id] ? '+' : '−' }}</button>
                  <span v-else-if="depth" class="muted">↳</span>
                  {{ m.name }}
                  <span v-if="reqOf(m)" class="badge req" :title="reqOf(m)">obligatoire</span>
                  <span class="badge">{{ MONITOR_LABELS[m.type] || m.type }}</span>
                  <span v-if="m.wol_enabled" class="badge info">WoL</span>
                  <span v-if="!m.enabled" class="badge">en pause</span></div>
                <div class="s">{{ monitorTarget(m) }} · {{ statusOf(m).label }}<template v-if="m.last_latency != null"> · {{ ms(m.last_latency) }}</template></div>
              </div>
              <beats :beats="m.beats" :max="editing ? 8 : 40" :words="stateWords(m)"></beats>
              <span class="pct" :class="pctCls(m)" title="Disponibilité sur 24 h">{{ pct(m.uptime_24h) }}</span>
            </router-link>
          </div>
          <!-- cartes -->
          <div v-else class="ugrid">
            <article v-for="{ m } in s.items" :key="m.id" class="ucard mcard" :class="{ off: !m.enabled, failing: m.enabled && m.status === 0 }"
                     tabindex="0" @click="go(m)" @keydown.enter="go(m)">
              <div class="uc-top">
                <state-icon :path="icon(m)" :cls="stCls(m)" :title="statusOf(m).label"></state-icon>
                <div class="uc-name"><div class="t">{{ m.name }}</div><div class="s">{{ monitorTarget(m) }}</div></div>
                <span class="pct" :class="pctCls(m)" title="Disponibilité sur 24 h">{{ pct(m.uptime_24h) }}</span>
              </div>
              <beats :beats="m.beats" :max="30" :words="stateWords(m)"></beats>
              <div class="uc-tags">
                <span class="badge">{{ MONITOR_LABELS[m.type] || m.type }}</span>
                <span v-if="m.wol_enabled" class="badge info">WoL</span>
                <span v-if="!m.enabled" class="badge">en pause</span>
                <span v-if="parentName(m)" class="badge" title="Membre du groupe">↳ {{ parentName(m) }}</span>
                <span v-if="reqOf(m)" class="badge req" :title="reqOf(m)">obligatoire</span>
              </div>
              <div class="uc-foot">
                <span><span class="dot" :class="m.enabled ? statusOf(m).cls : ''"></span> {{ statusOf(m).label }}<template v-if="m.last_latency != null"> · {{ ms(m.last_latency) }}</template></span>
                <span class="muted">7 j {{ pct(m.uptime_7d) }} · 30 j {{ pct(m.uptime_30d) }}</span>
              </div>
            </article>
          </div>
        </template>
      </section>
    </div>
    <monitor-form v-if="editing" ref="form" :key="id || 'new'" :id="id" embedded></monitor-form>
    </div>
  </div>`,
};

// ======================================================================= webhook : lien et commandes
export const PushHelp = {
  props: { m: Object },
  emits: ['updated'],
  data: () => ({ os: 'linux' }),
  computed: {
    base() { return (store.publicUrl || location.origin).replace(/\/$/, ''); },
    url() { return `${this.base}/api/push/${this.m.push_token}`; },
    // 3 battements par délai : un appel en retard ou perdu ne compte pas comme une panne
    every() { return Math.floor(this.m.interval / 3); },
    // une tâche planifiée passe au mieux une fois par minute : en dessous, il faut une boucle
    tooShort() { return this.every < 60; },
    commands() {
      const u = this.url, s = this.every, n = Math.floor(s / 60), h = Math.floor(n / 60);
      const cron = h ? [t('Toutes les {0} h (cron : crontab -e)', h), `0 */${h} * * *`] : [t('Toutes les {0} min (cron : crontab -e)', n), `*/${n} * * * *`];
      return {
        linux: [
          ['Test immédiat', `curl -fsS -m 10 "${u}"`],
          this.tooShort
            ? [t('Toutes les {0} s (boucle à lancer au démarrage de la machine)', s), `while true; do curl -fsS -m 10 "${u}" > /dev/null 2>&1; sleep ${s}; done`]
            : [cron[0], `${cron[1]} curl -fsS -m 10 --retry 3 "${u}" > /dev/null 2>&1`],
          ['Signaler un problème', `curl -fsS -m 10 "${u}?status=down&msg=Disque%20plein"`],
        ],
        windows: [
          ['Test immédiat (PowerShell)', `Invoke-RestMethod -Uri "${u}"`],
          this.tooShort
            ? [t('Toutes les {0} s (boucle PowerShell à lancer au démarrage de la machine)', s), `while ($true) { try { Invoke-RestMethod -Uri "${u}" } catch {}; Start-Sleep -Seconds ${s} }`]
            : [t('Toutes les {0} min (tâche planifiée, invite de commandes administrateur)', n),
           `schtasks /create /tn "WakeMyLAN" /sc minute /mo ${n} /ru SYSTEM /f /tr "powershell -NoProfile -WindowStyle Hidden -Command Invoke-RestMethod -Uri '${u}'"`],
        ],
        other: [
          ['Lien à appeler (GET ou POST)', u],
          ['Paramètres facultatifs', `${u}?status=up&msg=OK&ping=12`],
        ],
      }[this.os];
    },
  },
  methods: {
    exactDuration,
    async copy(text, ev) {
      try { await navigator.clipboard.writeText(text); toast('Copié', 'up'); }
      catch (e) {                                   // http sur le réseau local : pas d'API presse-papiers
        const pre = ev.target.closest('.cmd').querySelector('code');
        const r = document.createRange(); r.selectNodeContents(pre);
        const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
        toast('Texte sélectionné : Ctrl+C pour le copier');
      }
    },
    async regenerate() {
      if (this.m.push_token && !confirm("Générer un nouveau lien ? L'ancien cessera immédiatement de fonctionner : il faudra mettre à jour la machine surveillée.")) return;
      this.$emit('updated', await api(`/monitors/${this.m.id}/push-token`, { method: 'POST' }));
      toast('Nouveau lien généré', 'up');
    },
  },
  template: `
  <div v-if="!m.push_token" class="push-help">
    <p class="note" style="margin:0 0 10px">Ce moniteur n'a pas encore de lien : il ne peut recevoir aucun battement.</p>
    <button v-if="can('operator')" type="button" class="btn sm" @click="regenerate">Générer le lien</button>
  </div>
  <div v-else class="push-help">
    <p v-if="tooShort" class="note" style="margin:0 0 10px">⚠ Délai très court : une tâche planifiée passe au mieux une fois par minute et ne
      suffirait pas. Choisissez un délai d'au moins 3 minutes, ou gardez la boucle ci-dessous toujours active.</p>
    <p class="muted small" style="margin:0 0 10px">La machine surveillée appelle ce lien régulièrement. Sans appel pendant
      <b>{{ exactDuration(m.interval) }}</b>, elle est considérée hors ligne. Lien secret : ne le partagez pas.</p>
    <div class="chips" style="margin-bottom:10px">
      <button type="button" class="chip" :class="{ active: os === 'linux' }" @click="os = 'linux'">Linux / macOS</button>
      <button type="button" class="chip" :class="{ active: os === 'windows' }" @click="os = 'windows'">Windows</button>
      <button type="button" class="chip" :class="{ active: os === 'other' }" @click="os = 'other'">Autre (box, NAS, script…)</button>
    </div>
    <div v-for="[label, cmd] in commands" :key="label" class="cmd">
      <div class="small muted">{{ label }}</div>
      <div class="cmd-row"><code>{{ cmd }}</code><button type="button" class="btn sm" @click="copy(cmd, $event)">Copier</button></div>
    </div>
    <div style="margin-top:10px" v-if="can('operator')"><button type="button" class="btn sm" @click="regenerate">↻ Nouveau lien</button></div>
  </div>`,
  setup() { return { can }; },
};

// ======================================================================= détail
export const MonitorDetail = {
  components: { PushHelp, ...UI_COMPONENTS },
  props: ['id'],
  setup() { return { MONITOR_LABELS, MONITOR_ICONS, store }; },
  data: () => ({ HTTP_AUTHS, full: null, hours: 24, history: [], states: null, gaps: null, error: '', PERIODS: [[1, '1 h'], [6, '6 h'], [24, '24 h'], [168, '7 j'], [720, '30 j']] }),
  computed: {
    m() { return store.monitors[this.id] ? { ...this.full, ...store.monitors[this.id] } : this.full; },
    st() { return statusOf(this.m); },
    members() { return Object.values(store.monitors).filter(x => x.parent_id === Number(this.id)).sort((a, b) => a.name.localeCompare(b.name)); },
    gone() { return !!this.full && Object.keys(store.monitors).length > 0 && !store.monitors[this.id]; },
    tiles() {
      const m = this.m, wl = this.full?.wol_log || [];
      const cls = v => v == null ? 'muted' : v >= 0.99 ? 'up' : v >= 0.95 ? 'pending' : 'down';
      const up = (k, label, v) => ({ k, label, n: pct(v), cls: cls(v), bar: v == null ? null : v * 100, title: 'Afficher cette période' });
      const tiles = [];
      if (m.type === 'group') {
        const on = this.members.filter(x => x.enabled && [1, 2, 4].includes(x.status)).length;
        tiles.push({ k: 'members', label: 'Membres', n: this.members.length, cls: on < this.members.length ? 'pending' : 'up',
                     sub: t('{0} en ligne', on), title: 'Voir les membres' });
      } else if (this.showLatency) {
        tiles.push({ k: 'lat', static: true, label: isGateway(m) ? 'Latence de la passerelle' : 'Réponse actuelle', n: ms(m.last_latency),
                     cls: 'muted', sub: t('moyenne 24 h : {0}', ms(m.avg_latency_24h)) });
      } else if (m.type === 'push') {
        tiles.push({ k: 'beat', static: true, text: true, label: 'Dernier battement', n: ago(m.last_push), cls: 'muted',
                     sub: t('délai maximal : {0}', exactDuration(m.interval)), title: m.last_push ? dateTime(m.last_push) : '' });
      } else tiles.push(this.stateTile);
      tiles.push(up('24', 'Disponibilité 24 h', m.uptime_24h), up('168', 'Disponibilité 7 j', m.uptime_7d),
                 up('720', 'Disponibilité 30 j', m.uptime_30d));
      tiles.push({ k: 'check', static: true, text: true, label: 'Dernière vérification', n: m.last_check ? ago(m.last_check) : '—',
                   cls: 'muted', sub: t('toutes les {0}', exactDuration(m.interval)), title: m.last_check ? dateTime(m.last_check) : '' });
      if (m.type !== 'group' && (m.wol_enabled || wl.length)) {
        tiles.push({ k: 'wol', label: 'Réveils WoL', n: wl.length, cls: wl.length ? 'info' : 'muted', static: !wl.length,
                     sub: wl.length ? t('{0} réussi(s)', wl.filter(w => w.result === 1).length) : 'aucun réveil', title: 'Voir les réveils' });
      }
      return tiles;
    },
    // courbe en ms : seulement si le moniteur mesure un temps, sinon l’état et ses changements
    showLatency() { return hasLatency(this.m) || (this.m.type === 'push' && this.history.some(b => b.latency != null)); },
    words() { return stateWords(this.m); },
    // moniteur sans temps de réponse : état actuel et depuis quand
    stateTile() {
      const m = this.m, w = this.words, since = this.full?.state_since, last = m.beats?.at(-1)?.ts;
      const tile = { k: 'state', static: true, text: true, label: w.title, cls: 'muted', n: statusOf(m).label };
      if (!m.enabled || m.status == null || m.status === -1) return tile;
      if (m.status === 1) tile.n = w.up;
      if (m.status === 0) tile.n = w.down;
      if (m.status === 4 && w.tile) tile.n = w.tile;            // (mot court : la tuile est étroite)
      tile.cls = { 0: 'down', 1: 'up', 2: 'pending', 4: 'pending' }[m.status] || 'muted';
      // source muette (pare-feu ou contrôleur injoignable) : l’état affiché est le dernier connu
      if (last && store.now - last > gapLimit(m.interval)) return { ...tile, cls: 'pending', sub: t('dernière lecture {0}', ago(last)) };
      if (since) {
        tile.sub = t(this.full.state_since_min ? 'depuis au moins {0}' : 'depuis {0}', duration(Math.max(0, store.now - since)));
        tile.title = dateTime(since);
      }
      return tile;
    },
  },
  watch: {
    id: { immediate: true, handler() { this.states = null; this.history = []; this.load(); } },
    hours() { this.states = null; this.loadHistory(); },
    'm.last_push'(v, old) { if (v && old && this.m.type === 'push') this.loadGaps(); },
    // reconnexion : ce qui n'est pas dans la mémoire commune (historique, réveils, « depuis ») est relu aussi
    'store.syncs'() { this.load(); },
    'm.last_check'(v) {
      if (!v || !this.m || !this.full) return;       // (toute première vérification comprise)
      const last = this.m.beats?.at(-1), prev = this.m.beats?.at(-2);
      // changement d’état en direct : la durée affichée repart de cette vérification
      const alike = isUpdates(this.m) ? [1, 2] : [1, 2, 4], kind = s => alike.includes(s) ? 1 : s;
      if (this.full && last && last.ts === v && (!prev || kind(prev.status) !== kind(last.status))) {
        Object.assign(this.full, { state_since: v, state_since_min: false });
      }
      // fenêtre glissante : une fiche laissée ouverte des jours (écran mural) ne grossit pas indéfiniment
      const since = v - this.hours * 3600;
      if (last && last.ts === v) this.history = Vue.markRaw([...this.history.filter(b => b.ts >= since), Vue.toRaw(last)]);
      // même état : la période en cours continue ; sinon les périodes sont relues
      const s = this.states, cur = s?.periods.at(-1);
      if (last && last.ts === v && s) {
        if (cur && cur.status === last.status && v - s.last <= s.limit) this.states = Vue.markRaw({ ...s, last: v });
        else this.loadStates();
      }
    },
  },
  methods: {
    statusOf, ago, dateTime, pct, ms, duration, exactDuration, can, monitorTarget, groupRule, isGateway, misleading, stateWords,
    pick(k) {
      if (/^\d+$/.test(k)) this.hours = Number(k);
      else this.$refs[k]?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    },
    icon: m => MONITOR_ICONS[m.type] || MONITOR_ICONS.ping,
    stCls: m => !m.enabled ? '' : (statusOf(m).cls || '') + (m.status === 0 ? ' alert' : ''),
    async load() {
      const id = this.id;
      try {
        const full = await api(`/monitors/${id}`), known = store.monitors[id];
        if (id !== this.id) return;                      // autre fiche ouverte entre-temps
        this.full = full;
        // statistiques recalculées par le serveur : celles gardées en mémoire datent de l’ouverture de l’application
        if (known) for (const k of ['uptime_24h', 'uptime_7d', 'uptime_30d', 'avg_latency_24h']) known[k] = full[k];
        this.loadHistory();
      } catch (e) { this.error = e.message; }
    },
    async loadStates() {
      const id = this.id, hours = this.hours, states = await api(`/monitors/${id}/states?hours=${hours}`).catch(() => null);
      if (states && id === this.id && hours === this.hours) this.states = Vue.markRaw(states);
    },
    async loadHistory() {
      const id = this.id, hours = this.hours;
      this.loadStates();
      // jusqu'à 1 500 points, jamais modifiés sur place (remplacés) : pas de suivi réactif profond
      const history = await api(`/monitors/${id}/heartbeats?hours=${hours}`);
      if (id !== this.id || hours !== this.hours) return;          // autre période ou autre fiche choisie entre-temps
      this.history = Vue.markRaw(history);
      if (this.m?.type === 'push') this.loadGaps(); else this.gaps = null;
    },
    async loadGaps() { this.gaps = await api(`/monitors/${this.id}/push-gaps?hours=${this.hours}`); },
    async toggle() { store.monitors[this.id] = await api(`/monitors/${this.id}/toggle`, { method: 'POST' }); },
    async wake() {
      try { await api(`/monitors/${this.id}/wake`, { method: 'POST' }); setTimeout(this.load, 800); }
      catch (e) { toast(e.message, 'down'); }
    },
    async remove() {
      if (!confirm(tn`Supprimer le moniteur « ${this.m.name} » et son historique ?`)) return;
      await api(`/monitors/${this.id}`, { method: 'DELETE' });
      this.$router.push('/monitors');
    },
    result: w => w.result === 1 ? ['up', 'Réveillé'] : w.result === 0 ? ['down', 'Sans effet'] : ['pending', 'En attente'],
  },
  template: `
  <div v-if="m">
    <div v-if="gone" class="error-box" style="margin-bottom:14px">Ce moniteur vient d'être supprimé.
      <router-link to="/monitors" style="color:inherit;font-weight:600">Retour à la liste</router-link></div>
    <div class="page-head">
      <router-link to="/monitors" class="btn ghost icon">←</router-link>
      <state-icon :path="icon(m)" :cls="stCls(m)" :title="st.label"></state-icon>
      <h1>{{ m.name }}</h1>
      <status-badge :status="st"></status-badge>
      <div class="actions" v-if="can('operator')">
        <button v-if="m.wol_mac" class="btn" @click="wake"><i class="i-power"></i> Réveiller</button>
        <button class="btn" @click="toggle"><i :class="m.enabled ? 'i-pause' : 'i-play'"></i> {{ m.enabled ? 'Pause' : 'Reprendre' }}</button>
        <router-link :to="'/monitors/' + id + '/edit'" class="btn">✎ Modifier</router-link>
        <router-link :to="{ path: '/monitors/new', query: { clone: id } }" class="btn" title="Nouveau moniteur reprenant ces réglages">❐ Cloner</router-link>
        <button class="btn danger" @click="remove">Supprimer</button>
      </div>
    </div>
    <p class="muted detail-sub">
      <span>{{ MONITOR_LABELS[m.type] || m.type }}</span>
      <router-link v-if="m.device_id" :to="'/devices/' + m.device_id" style="color:var(--accent)">{{ m.device_name || m.device_ip }} ({{ monitorTarget(m) }})</router-link>
      <a v-else-if="m.type === 'http'" :href="m.target" target="_blank" rel="noopener" class="mono" style="color:var(--accent)">{{ m.target }}</a>
      <span v-else :class="{ mono: m.type !== 'group' }">{{ monitorTarget(m).replace(/^OPNsense · /, '') }}</span>
      <span v-if="m.type === 'http' && m.config?.auth && m.config.auth !== 'none'">{{ HTTP_AUTHS[m.config.auth] }}</span>
      <span v-if="m.parent_id && store.monitors[m.parent_id]">groupe
        <router-link :to="'/monitors/' + m.parent_id" style="color:var(--accent)">{{ store.monitors[m.parent_id].name }}</router-link></span>
      <span v-if="!m.enabled" class="badge">en pause</span></p>

    <kpi-bar :tiles="tiles" :active="String(hours)" @pick="pick"></kpi-bar>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>Dernières vérifications</h2></div>
      <div class="card-pad"><beats :beats="m.beats" :max="60" :words="words" big></beats>
        <div v-if="m.last_msg" class="muted small" style="margin-top:8px">{{ m.last_msg }}</div>
        <p v-if="misleading(m)" class="note" style="margin:10px 0 0">⚠ {{ misleading(m) }}</p></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>Historique</h2>
        <div class="actions chips">
          <button v-for="[h, l] in PERIODS" :key="h" class="chip" :class="{ active: hours === h }" @click="hours = h">{{ l }}</button>
        </div></div>
      <div class="card-pad">
        <h3 class="sub-title">Disponibilité</h3>
        <state-timeline :states="states" :beats="history" :hours="hours" :interval="m.interval" :words="words"></state-timeline>
        <template v-if="m.type === 'push'">
          <h3 class="sub-title">Régularité des battements</h3>
          <p class="muted small" style="margin:-4px 0 8px">Chaque barre : temps écoulé depuis le battement précédent. Au-delà de la
            ligne pointillée (délai maximal), le moniteur passe hors ligne.</p>
          <beat-gaps :data="gaps"></beat-gaps>
        </template>
        <template v-if="showLatency">
          <h3 class="sub-title">{{ isGateway(m) ? 'Latence de la passerelle' : 'Temps de réponse' }}</h3>
          <p v-if="isGateway(m)" class="muted small" style="margin:-4px 0 8px">Mesurée par le pare-feu, pas depuis WakeMyLAN.</p>
          <latency-chart :beats="history" :hours="hours"></latency-chart>
        </template>
        <template v-else-if="m.type !== 'push'">
          <h3 class="sub-title">Changements d’état</h3>
          <state-log :states="states" :hours="hours" :words="words"></state-log>
        </template>
      </div>
    </div>

    <div v-if="m.type === 'push' && (m.push_token || can('operator'))" class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>Lien Push HTTP</h2>
        <span class="muted small" style="margin-left:auto">{{ m.last_push ? 'dernier battement ' + ago(m.last_push) : 'en attente du premier battement' }}</span></div>
      <div class="card-pad"><push-help :m="m" @updated="full = $event"></push-help></div>
    </div>

    <div v-if="m.type === 'group'" class="card" style="margin-bottom:16px" ref="members">
      <div class="card-head"><h2>Membres du groupe</h2>
        <span class="muted small" style="margin-left:auto">{{ groupRule(m) }}</span></div>
      <div v-if="!members.length" class="empty">Aucun membre. <router-link v-if="can('operator')" :to="'/monitors/' + id + '/edit'"
        style="color:var(--accent)">Ajouter des moniteurs →</router-link></div>
      <div class="mon-list">
        <router-link v-for="x in members" :key="x.id" :to="'/monitors/' + x.id" class="mon-row mrow" :class="{ off: !x.enabled }">
          <state-icon sm :path="icon(x)" :cls="stCls(x)" :title="statusOf(x).label"></state-icon>
          <div class="info"><div class="t">{{ x.name }} <span class="badge">{{ MONITOR_LABELS[x.type] || x.type }}</span>
            <span class="badge" :class="x.group_required ? 'req' : ''">{{ x.group_required ? 'obligatoire' : 'facultatif' }}</span></div>
            <div class="s">{{ statusOf(x).label }} · {{ x.last_msg || '' }}</div></div>
          <beats :beats="x.beats" :max="30" :words="stateWords(x)"></beats>
          <span class="pct" :class="x.enabled ? (statusOf(x).cls || 'unknown') : 'unknown'" title="Disponibilité sur 24 h">{{ pct(x.uptime_24h) }}</span>
        </router-link>
      </div>
    </div>

    <div v-if="m.type !== 'group'" class="card" ref="wol">
      <div class="card-head"><h2>Watchdog Wake-on-LAN</h2>
        <span class="badge" :class="m.wol_enabled ? 'up' : ''">{{ m.wol_enabled ? 'actif' : 'désactivé' }}</span></div>
      <div class="card-pad" v-if="m.wol_enabled">
        <dl class="kv">
          <dt>Adresse MAC</dt><dd class="mono">{{ m.wol_mac }}</dd>
          <dt>Déclenchement</dt><dd>après {{ m.wol_after }} échec(s) consécutif(s)</dd>
          <dt>Délai entre réveils</dt><dd>{{ exactDuration(m.wol_cooldown) }}</dd>
          <dt>Tentatives max.</dt><dd>{{ m.wol_max_attempts }} (avant de renoncer jusqu'au prochain retour en ligne)</dd>
          <dt>Plage horaire</dt><dd>{{ m.wol_window_start ? m.wol_window_start + ' – ' + m.wol_window_end : 'à toute heure' }}</dd>
          <dt>État actuel</dt><dd>{{ m.fails || 0 }} échec(s) consécutif(s) · {{ m.wol_attempts || 0 }} tentative(s) en cours</dd>
        </dl>
      </div>
      <div v-else class="empty">Activez le Wake-on-LAN dans les paramètres du moniteur pour réveiller automatiquement la machine.</div>
      <div class="table-wrap" v-if="full && full.wol_log && full.wol_log.length">
        <table><thead><tr><th>Date</th><th>Déclencheur</th><th>Résultat</th></tr></thead>
          <tbody><tr v-for="w in full.wol_log" :key="w.id">
            <td>{{ dateTime(w.ts) }}</td><td>{{ w.trigger }}</td>
            <td><span class="badge" :class="result(w)[0]">{{ result(w)[1] }}</span>
              <span v-if="w.woke_at" class="muted small"> en {{ duration(w.woke_at - w.ts) }}</span></td>
          </tr></tbody></table>
      </div>
    </div>
  </div>
  <div v-else-if="error" class="error-box">{{ error }}</div>`,
};

// ======================================================================= formulaire
const CONFIG_DEFAULTS = {
  http: { method: 'GET', expected_status: '200-399', keyword: '', keyword_absent: false, verify_tls: true, follow_redirects: true,
    auth: 'none', username: '', password: '', domain: '', token_url: '', token_auth: 'header', scope: '', audience: '',
    tls_cert: '', tls_key: '', tls_ca: '' },
  tcp: { port: 22 },
  opnsense: { max_age: 5 },
  dns: { server: '', rtype: 'A', expected: '' },
  group: { up_min: null, down_below: 1 },
  mysql: { port: 3306, username: '', password: '', database: '', query: '', tls: false, verify_tls: true },
  mssql: { port: 1433, username: '', password: '', database: '', query: '' },
  mongodb: { port: 27017, username: '', password: '', database: 'admin', tls: false, verify_tls: true },
  postgres: { port: 5432, username: '', password: '', database: 'postgres', query: '', tls: false, verify_tls: true },
  redis: { port: 6379, username: '', password: '', tls: false, verify_tls: true },
  mqtt: { port: 1883, username: '', password: '', tls: false, verify_tls: true, topic: '', check: 'keyword', keyword: '', keyword_absent: false, json_path: '', expected: '' },
  ntp: { port: 123, max_offset_ms: 1000 },
  smtp: { port: 25, security: 'none', username: '', password: '', verify_tls: true },
  imap: { port: 143, security: 'none', username: '', password: '', verify_tls: true },
  pop: { port: 110, security: 'none', username: '', password: '', verify_tls: true },
};
const HTTP_AUTHS = { none: 'Aucune', basic: 'Authentification de base HTTP', bearer: 'Jeton Bearer', oauth2: 'OAuth2 (client credentials)',
  ntlm: 'NTLM', mtls: 'mTLS (certificat client)' };
const SERVICE_TYPES = ['mysql', 'mssql', 'mongodb', 'postgres', 'redis', 'mqtt', 'ntp', 'smtp', 'imap', 'pop'];
const DB_TYPES = ['mysql', 'mssql', 'mongodb', 'postgres'];
const MAIL_TYPES = ['smtp', 'imap', 'pop'];
// ports usuels selon la sécurité (changés automatiquement si le port n'a pas été personnalisé)
const MAIL_PORTS = { smtp: { none: 25, starttls: 587, ssl: 465 }, imap: { none: 143, starttls: 143, ssl: 993 }, pop: { none: 110, starttls: 110, ssl: 995 } };
const DEVICE_TYPES = ['ping', 'arp', 'omada', 'omada_device', 'tcp', ...SERVICE_TYPES];
const DNS_TYPES = ['A', 'AAAA', 'CNAME', 'MX', 'TXT', 'NS', 'PTR', 'SRV', 'SOA'];
const TYPE_HINTS = {
  mysql: 'Sans identifiant : vérifie que le serveur répond (version). Avec : connexion et requête (SELECT 1 par défaut).',
  postgres: 'Sans identifiant : vérifie que le serveur répond. Avec : connexion et requête (SELECT 1 par défaut).',
  mssql: 'Sans identifiant : vérifie que le serveur répond (version). Avec : connexion et requête (SELECT 1 par défaut).',
  mongodb: 'Sans identifiant : vérifie que le serveur répond. Avec : connexion authentifiée et commande ping.',
  redis: 'Envoie PING (et AUTH si un mot de passe est indiqué).',
  smtp: 'Vérifie que le serveur d\'envoi répond, avec STARTTLS ou SSL et connexion en option.',
  imap: 'Vérifie que le serveur IMAP répond, avec STARTTLS ou SSL et connexion en option.',
  pop: 'Vérifie que le serveur POP3 répond, avec STARTTLS ou SSL et connexion en option.',
  mqtt: 'Se connecte au broker MQTT et, si vous indiquez un sujet, contrôle le message reçu.',
  ntp: 'Interroge le serveur de temps et contrôle le décalage d\'horloge.',
  push: 'La machine surveillée envoie elle-même un battement de cœur en appelant un lien secret (curl, PowerShell…).',
  group: 'Un service rendu par plusieurs moniteurs : chaque membre est obligatoire ou facultatif ; le groupe est en ligne, partiel ou en défaut.',
  ping: 'Si la machine bloque le ping (Windows par défaut), choisissez « Présence ARP ».',
  arp: 'Pour les machines qui bloquent le ping (pare-feu Windows). Réseau local uniquement.',
  opnsense: 'Lu sur le pare-feu par son API : service arrêté, passerelle hors ligne, pair WireGuard déconnecté ou mise à jour disponible. Pare-feu à régler dans Paramètres → Intégrations.',
  omada: 'Lit la liste des clients du contrôleur TP-Link Omada : aucun paquet n\'est envoyé à l\'appareil, qui n\'est donc pas réveillé (caméras, objets sur batterie). Contrôleur à régler dans Paramètres → Réseau. Pour une borne ou un switch, choisissez plutôt « Équipement Omada ».',
  omada_device: 'État d\'une borne, d\'un switch ou d\'un routeur TP-Link donné par le contrôleur Omada, sans ping. Contrôleur à régler dans Paramètres → Réseau.',
  tcp: 'Vérifie qu\'un service écoute sur un port (SSH 22, RDP 3389, SMB 445…).',
  http: 'Vérifie qu\'une page web répond avec le bon code, et éventuellement contient un mot-clé.',
  dns: 'Vérifie qu\'un nom se résout, sur le résolveur système ou un serveur DNS précis (ex. AdGuard).',
};

// équipements du contrôleur Omada, dans l’ordre proposé
const EQUIP_KINDS = [['ap', 'Bornes Wi-Fi'], ['switch', 'Switchs'], ['gateway', 'Routeurs'], ['other', 'Autres équipements']];
const macKey = mac => (mac || '').toLowerCase().replace(/[^0-9a-f]/g, '');

const EMPTY = {
  name: '', type: 'ping', target: '', device_id: null, parent_id: null, group_required: false, members: [], config: {}, notifiers: [], interval: 60, retries: 2, timeout: 30, enabled: true,
  wol_enabled: false, wol_mac: '', wol_after: 3, wol_cooldown: 600, wol_max_attempts: 3,
  wol_window_start: '', wol_window_end: '',
};

// Fréquence proposée à la création. Réseau, web et DNS : 60 s. Une API, une base ou une messagerie travaille et remplit
// son journal à chaque vérification : plus rarement, avec un essai de moins pour que l’alerte ne tarde pas trop.
const USUAL = { interval: 60, retries: 2 }, API = { interval: 180, retries: 1 }, DATABASE = { interval: 120, retries: 1 },
  MAIL = { interval: 300, retries: 1 };
const USUAL_BY_TYPE = {
  omada: API, omada_device: API, opnsense: API, mysql: DATABASE, mssql: DATABASE, mongodb: DATABASE, postgres: DATABASE, redis: DATABASE, mqtt: DATABASE,
  smtp: MAIL, imap: MAIL, pop: MAIL, ntp: MAIL,
  push: { interval: 300, retries: 2 },     // plusieurs appels d’une tâche planifiée à la minute dans chaque délai
  group: { interval: 60, retries: 0 },     // les membres ont déjà leurs propres essais
};
// mises à jour du pare-feu : il ne cherche une nouvelle version qu’une fois par nuit
const usualOf = f => (isUpdates(f) ? { interval: 3600, retries: 1 } : USUAL_BY_TYPE[f.type] || USUAL);

export const MonitorForm = {
  components: { PushHelp },
  props: ['id', 'embedded'],
  data: () => ({ snap: null, f: { ...EMPTY, config: {}, notifiers: [], members: [] }, thresholdsTouched: false, mode: 'device', useWindow: false, pushToken: null, error: '', saving: false, cloneOf: null, cloneName: '',
                 notifiers: [], opn: null, opnError: '', equip: null, equipError: '', savedAuth: 'none', DNS_TYPES, TYPE_HINTS, HTTP_AUTHS, SERVICE_TYPES, DB_TYPES, MAIL_TYPES }),
  computed: {
    devices() { return Object.values(store.devices).filter(d => !d.is_self).sort((a, b) => ipKey(a.ip) - ipKey(b.ip)); },
    device() { return store.devices[this.f.device_id]; },
    deviceCapable() { return DEVICE_TYPES.includes(this.f.type); },
    isGroup() { return this.f.type === 'group'; },
    isOpn() { return this.f.type === 'opnsense'; },
    isPeer() { return isPeer(this.f); },
    isOmada() { return isOmada(this.f); },
    // équipement choisi : par sa fiche s’il est dans l’inventaire (le moniteur apparaît alors dessus), sinon par sa MAC
    isEquip() { return this.f.type === 'omada_device' && !this.restricted; },
    picksEquip() { return this.isEquip && !!this.equip; },
    equipGroups() {
      return EQUIP_KINDS.map(([kind, label]) => ({ label, list: this.equip.filter(x => x.kind === kind) })).filter(g => g.list.length);
    },
    equipMac() {
      const { device_id: id, target } = this.f;
      const x = this.equip.find(e => (this.mode === 'device' ? id && e.device_id === id : macKey(e.mac) === macKey(target)));
      return x ? x.mac : (this.mode === 'device' ? this.device?.mac : /^([0-9a-f]{2}[:-]?){5}[0-9a-f]{2}$/i.test(target || '') && target) || '';
    },
    equipKnown() { return this.equip.some(x => x.mac === this.equipMac); },
    usual() { return usualOf(this.f); },
    // secret déjà enregistré pour cette méthode d’authentification : le champ peut rester vide
    secretKept() {
      const c = this.f.config;
      return c.auth === this.savedAuth && !!(c.auth === 'mtls' ? c.tls_key_set : c.password_set);
    },
    secretHint() { return this.secretKept ? '•••••••• (enregistré, laisser vide pour le garder)' : ''; },
    opnAll() {
      const o = this.opn;
      return !o ? [] : [...o.services, ...o.gateways, ...o.peers, ...(o.updates ? [{ ...o.updates, label: t('Mises à jour OPNsense') }] : [])];
    },
    opnKnown() { return this.opnAll.some(x => x.id === this.f.target); },
    // groupes parents possibles : pas lui-même ni l'un de ses descendants
    descendants() {
      const out = new Set(this.id ? [Number(this.id)] : []);
      let grew = true;
      while (grew) {
        grew = false;
        for (const m of Object.values(store.monitors)) if (m.parent_id && out.has(m.parent_id) && !out.has(m.id)) { out.add(m.id); grew = true; }
      }
      return out;
    },
    ancestors() {
      const out = new Set();
      let p = this.f.parent_id;
      while (p && !out.has(p)) { out.add(p); p = store.monitors[p]?.parent_id; }
      return out;
    },
    groupChoices() {
      return Object.values(store.monitors).filter(m => m.type === 'group' && !this.descendants.has(m.id))
        .sort((a, b) => a.name.localeCompare(b.name));
    },
    memberChoices() {
      const self = this.id ? Number(this.id) : null;
      return Object.values(store.monitors).filter(m => m.id !== self && !this.ancestors.has(m.id))
        .sort((a, b) => (b.type === 'group') - (a.type === 'group') || a.name.localeCompare(b.name));
    },
    memberCount() { return this.f.members.length; },
    optCount() { return this.f.members.filter(x => !x.required).length; },
    reqCount() { return this.f.members.filter(x => x.required).length; },
    // aperçu : état du groupe pour chaque nombre de facultatifs en ligne (obligatoires tous en ligne)
    preview() {
      const n = this.optCount, c = this.f.config;
      const upMin = c.up_min == null ? n : Math.min(c.up_min, n);
      const downBelow = c.down_below == null ? n : Math.min(c.down_below, upMin);
      const rows = [];
      for (let k = n; k >= 0; k--) {
        const state = k < downBelow ? 'down' : k < upMin ? 'partial' : 'up';
        rows.push({ k, state, label: { up: 'En ligne', partial: 'Partiel', down: 'En défaut' }[state] });
      }
      return rows;
    },
    restricted() { return store.user?.role !== 'admin' && !store.user?.all_devices; },
    // saisie modifiée depuis l'ouverture ou le dernier enregistrement
    dirty() { return this.snap !== null && this.snapshot() !== this.snap; },
  },
  watch: {
    'f.type'(t, old) {
      if (this.loading) return;          // chargement d'un moniteur existant : sa configuration est gardée telle quelle
      const def = CONFIG_DEFAULTS[t] || {};
      // le port, la base et la sécurité sont propres à chaque service : on reprend les valeurs par défaut
      const own = old && old !== t ? ['port', 'database', 'query', 'security', 'password_set'] : [];
      this.f.config = Object.fromEntries(Object.keys(def).map(k => [k, own.includes(k) ? def[k] : (this.f.config?.[k] ?? def[k])]));
    },
    isOpn(v) { if (v && !this.opn) this.loadOpn(); },
    isEquip(v) { if (v && !this.equip) this.loadEquip(); },
    // création : fréquence adaptée au type choisi, sauf valeur déjà modifiée à la main
    usual(now, old) {
      if (this.loading || this.id) return;
      for (const k of ['interval', 'retries']) if (this.f[k] === old[k]) this.f[k] = now[k];
    },
    'f.device_id'(id, old) {
      if (this.loading) return;
      const d = store.devices[id];
      if (!d) return;
      if (!this.f.name || (old && this.f.name === deviceLabel(store.devices[old] || {}))) this.f.name = deviceLabel(d);
      if (!this.f.wol_mac || (old && this.f.wol_mac === store.devices[old]?.mac)) this.f.wol_mac = d.mac;
    },
  },
  async created() {
    if (can('operator')) api('/notifiers').then(n => { this.notifiers = n; }).catch(() => {});
    const clone = !this.id && this.$route.query.clone ? Number(this.$route.query.clone) : null;
    if (this.id || clone) {
      let m;
      try { m = await api(`/monitors/${this.id || clone}`); } catch (e) { this.error = e.message; return; }
      this.loading = true;
      Object.keys(EMPTY).forEach(k => { this.f[k] = m[k] ?? EMPTY[k]; });
      if (clone) {
        // copie : mêmes réglages, nouveau nom ; un groupe cloné part sans membres (ils restent dans l'original)
        this.cloneOf = clone; this.cloneName = m.name;
        this.f.name = t('{0} (copie)').replace('{0}', m.name);   // nom enregistré : dans la langue de l'utilisateur
        m.members = [];
      }
      this.f.config = { ...(CONFIG_DEFAULTS[m.type] || {}), ...(m.config || {}) };
      this.savedAuth = this.f.config.auth;
      this.f.enabled = !!m.enabled; this.f.wol_enabled = !!m.wol_enabled; this.f.group_required = m.group_required !== 0;
      this.f.members = (m.members || []).map(x => ({ ...x }));
      this.pushToken = clone ? null : (m.push_token || null);
      this.thresholdsTouched = true;
      this.mode = m.device_id ? 'device' : 'manual';
      this.useWindow = !!m.wol_window_start;
      await this.$nextTick();            // observateurs passés : les saisies suivantes sont traitées normalement
      this.loading = false;
      this.snap = clone ? '' : this.snapshot();      // copie pas encore enregistrée : confirmation avant de la quitter
      return;
    } else if (this.$route.query.device) {
      const d = store.devices[Number(this.$route.query.device)];
      this.f.device_id = Number(this.$route.query.device);
      this.f.wol_enabled = true;
      if (d) { this.f.name = deviceLabel(d); this.f.wol_mac = d.mac; }
    } else if (!(store.user?.role !== 'admin' && !store.user?.all_devices)) {
      this.mode = 'manual';
    }
    await this.$nextTick();              // valeurs déduites de l'appareil choisi (nom, MAC) comprises
    this.snap = this.snapshot();
  },
  setup() { return { store, MONITOR_LABELS }; },
  methods: {
    deviceLabel, can, statusOf, isUpdates, misleading, own, exactDuration,
    async loadOpn() {
      this.opnError = '';
      try { this.opn = { peers: [], updates: null, missing: [], ...await api('/opnsense/targets') }; } catch (e) { this.opnError = e.message; }
    },
    async loadEquip() {
      this.equipError = '';
      try { this.equip = await api('/omada/devices'); } catch (e) { this.equipError = e.message; }
    },
    pickEquip(mac) {
      const x = this.equip.find(e => e.mac === mac);
      if (!x) return;
      if (!this.f.name || this.equip.some(e => e.name === this.f.name)) this.f.name = x.name;
      this.mode = x.device_id ? 'device' : 'manual';
      this.f.device_id = x.device_id;
      this.f.target = x.device_id ? '' : x.mac;
    },
    // nom proposé d’après le service choisi, tant que l’utilisateur ne l’a pas changé
    opnName() {
      const all = this.opnAll, x = all.find(o => o.id === this.f.target);
      if (x && (!this.f.name || all.some(o => o.label === this.f.name))) this.f.name = x.label;
    },
    snapshot() { return JSON.stringify([this.f, this.mode, this.useWindow]); },
    // pause / reprise immédiate, sans enregistrer les autres modifications en cours
    async togglePause() {
      try {
        const m = await api(`/monitors/${this.id}/toggle`, { method: 'POST' });
        store.monitors[m.id] = m;
        const wasDirty = this.dirty;
        this.f.enabled = !!m.enabled;
        if (!wasDirty) this.snap = this.snapshot();
        else { const s = JSON.parse(this.snap); s[0].enabled = this.f.enabled; this.snap = JSON.stringify(s); }
        toast(m.enabled ? tn`${m.name} : surveillance reprise` : tn`${m.name} : en pause`, 'up');
      } catch (e) { toast(e.message, 'down'); }
    },
    clone() { this.$router.push({ path: '/monitors/new', query: { clone: this.id } }); },
    async remove() {
      if (!confirm(tn`Supprimer le moniteur « ${this.f.name} » et son historique ?`)) return;
      try {
        await api(`/monitors/${this.id}`, { method: 'DELETE' });
        delete store.monitors[this.id];
        refreshMonitors().catch(() => {});
        this.snap = null;
        toast(tn`${this.f.name} supprimé`, 'up');
        this.$router.push('/monitors');
      } catch (e) { toast(e.message, 'down'); }
    },
    mailPort() {
      const ports = MAIL_PORTS[this.f.type];
      if (ports && Object.values(ports).includes(this.f.config.port)) this.f.config.port = ports[this.f.config.security];
    },
    member(id) { return this.f.members.find(x => x.id === id); },
    toggleMember(id, on) {
      if (on && !this.member(id)) this.f.members.push({ id, required: false });
      if (!on) this.f.members = this.f.members.filter(x => x.id !== id);
      this.autoThresholds();
    },
    setRequired(id, required) { const x = this.member(id); if (x) x.required = required; this.autoThresholds(); },
    // valeur par défaut tant que l'utilisateur n'a pas réglé les seuils :
    // avec un membre obligatoire, les facultatifs seuls ne mettent pas le groupe en défaut
    autoThresholds() {
      if (this.thresholdsTouched) return;
      this.f.config.down_below = this.reqCount ? 0 : 1;
    },
    setUpMin(v) {
      this.thresholdsTouched = true;
      this.f.config.up_min = v === '' || v === 'all' ? null : Number(v);
      const c = this.f.config;
      if (c.up_min != null && (c.down_below == null || c.down_below > c.up_min)) c.down_below = c.up_min;
    },
    setDownBelow(v) { this.thresholdsTouched = true; this.f.config.down_below = v === 'all' ? null : Number(v); },
    async save() {
      this.error = ''; this.saving = true;
      const body = { ...this.f };
      if (this.cloneOf) body.clone_of = this.cloneOf;      // le serveur reprend le mot de passe enregistré
      if (this.restricted) { delete body.parent_id; delete body.group_required; }   // appartenance gérée par un administrateur
      if (this.isGroup) { body.target = null; body.wol_enabled = false; } else delete body.members;
      if (!this.deviceCapable) body.device_id = null;
      else if (this.mode === 'device') body.target = null; else body.device_id = null;
      if (!this.useWindow) { body.wol_window_start = null; body.wol_window_end = null; }
      if (!body.wol_mac) body.wol_mac = null;
      try {
        const m = await api(this.id ? `/monitors/${this.id}` : '/monitors', { method: this.id ? 'PUT' : 'POST', body });
        store.monitors[m.id] = m;
        if (m.type === 'group' || 'parent_id' in body) await refreshMonitors().catch(() => {});   // appartenance des membres
        toast('Moniteur enregistré', 'up');
        this.snap = this.snapshot();
        // nouveau moniteur : il reste ouvert dans le panneau, sous son adresse définitive
        if (!this.id) this.$router.replace(`/monitors/${m.id}/edit`);
        else this.pushToken = m.push_token || this.pushToken;
      } catch (e) { this.error = e.message; }
      this.saving = false;
    },
  },
  template: `
  <form class="form mon-editor" @submit.prevent="save">
    <div class="page-head">
      <h2>{{ id ? 'Modifier le moniteur' : cloneOf ? 'Cloner le moniteur' : 'Nouveau moniteur' }}</h2>
      <span v-if="id && !store.monitors[id]?.enabled && snap !== null" class="badge">en pause</span>
      <div class="actions">
        <template v-if="id && snap !== null">
          <button type="button" class="btn sm" @click="togglePause"
                  :title="store.monitors[id]?.enabled ? 'Arrêter la surveillance (historique et réglages conservés)' : 'Relancer la surveillance'">
            <i :class="store.monitors[id]?.enabled ? 'i-pause' : 'i-play'"></i> {{ store.monitors[id]?.enabled ? 'Pause' : 'Reprendre' }}</button>
          <button type="button" class="btn sm" @click="clone" title="Nouveau moniteur reprenant ces réglages">❐ Cloner</button>
        </template>
        <router-link v-if="id" :to="'/monitors/' + id" class="btn sm" title="Graphiques, historique et réveils">Historique →</router-link>
        <router-link to="/monitors" class="btn sm ghost icon" title="Fermer">✕</router-link>
      </div>
    </div>

    <p v-if="cloneOf" class="note" style="margin:0">Copie de « {{ cloneName }} » : modifiez ce qui doit changer (nom, cible…),
      puis enregistrez. L'original n'est pas modifié.</p>

    <fieldset>
      <legend>Cible</legend>
      <div class="form">
        <label class="field"><span>Type de vérification</span>
          <select v-model="f.type">
            <optgroup label="Réseau">
              <option value="ping">Ping (ICMP)</option>
              <option value="arp">Présence ARP</option>
              <option value="omada">Présence Wi-Fi (Omada)</option>
              <option value="omada_device">Équipement Omada (borne, switch, routeur)</option>
              <option value="tcp">Port TCP</option>
            </optgroup>
            <optgroup v-if="!restricted" label="Pare-feu">
              <option value="opnsense">OPNsense (services, passerelles, WireGuard, mises à jour)</option>
            </optgroup>
            <optgroup v-if="!restricted" label="Web et DNS">
              <option value="http">HTTP(S)</option>
              <option value="dns">Résolution DNS</option>
            </optgroup>
            <optgroup label="Bases de données">
              <option value="mysql">MariaDB / MySQL</option>
              <option value="postgres">PostgreSQL</option>
              <option value="mssql">SQL Server</option>
              <option value="mongodb">MongoDB</option>
              <option value="redis">Redis</option>
            </optgroup>
            <optgroup label="Messagerie et services">
              <option value="smtp">SMTP (envoi de courriel)</option>
              <option value="imap">IMAP (boîte aux lettres)</option>
              <option value="pop">POP3 (boîte aux lettres)</option>
              <option value="mqtt">MQTT (broker)</option>
              <option value="ntp">NTP (serveur de temps)</option>
            </optgroup>
            <optgroup v-if="!restricted" label="Passif et regroupement">
              <option value="push">Push HTTP</option>
              <option value="group">Groupe (service)</option>
            </optgroup>
          </select>
          <span class="hint">{{ TYPE_HINTS[f.type] }}</span></label>

        <label v-if="picksEquip" class="field"><span>Équipement</span>
          <select :value="equipMac" required @change="pickEquip($event.target.value)">
            <option value="" disabled>— Choisir —</option>
            <option v-if="equipMac && !equipKnown" :value="equipMac">{{ equipMac }} (absent du contrôleur)</option>
            <optgroup v-for="g in equipGroups" :key="g.label" :label="g.label">
              <option v-for="x in g.list" :key="x.mac" :value="x.mac">{{ own(x.name + (x.model ? ' — ' + x.model : '')) }}{{ x.up ? '' : ' — ' + $t('déconnecté') }}</option>
            </optgroup>
          </select>
          <span class="hint">Liste lue sur le contrôleur. Rien n'est envoyé à l'équipement.</span></label>
        <template v-else-if="deviceCapable">
          <p v-if="f.type === 'omada_device' && equipError" class="note">{{ equipError }}</p>
          <div class="chips" v-if="!restricted">
            <button type="button" class="chip" :class="{ active: mode === 'device' }" @click="mode = 'device'">Appareil du réseau</button>
            <button type="button" class="chip" :class="{ active: mode === 'manual' }" @click="mode = 'manual'"><template v-if="isOmada">Adresse MAC</template><template v-else>Adresse IP / nom d'hôte</template></button>
          </div>
          <label v-if="mode === 'device'" class="field"><span>Appareil</span>
            <select v-model.number="f.device_id" required>
              <option :value="null" disabled>— Choisir un appareil —</option>
              <option v-for="d in devices" :key="d.id" :value="d.id">{{ deviceLabel(d) }} — {{ d.ip }} ({{ d.mac }})</option>
            </select>
            <span v-if="f.type === 'omada'" class="hint">L'adresse MAC de l'appareil est recherchée parmi les clients du contrôleur.</span>
            <span v-else-if="isOmada" class="hint">L'adresse MAC de l'appareil est recherchée parmi les équipements du contrôleur.</span>
            <span v-else class="hint">L'IP actuelle de l'appareil est utilisée : le moniteur suit les changements d'adresse DHCP.</span></label>
          <label v-else-if="isOmada" class="field"><span>Adresse MAC</span>
            <input type="text" class="mono" v-model="f.target" placeholder="00:00:5e:00:53:01" required>
            <span v-if="f.type === 'omada'" class="hint">Pour un appareil que WakeMyLAN ne voit pas lui-même (autre réseau Wi-Fi, VLAN).</span></label>
          <label v-else class="field"><span>Adresse</span>
            <input type="text" v-model="f.target" placeholder="192.168.1.50 ou serveur.lan" required></label>
        </template>
        <template v-else-if="isGroup"></template>
        <template v-else-if="f.type === 'opnsense'">
          <label v-if="opn" class="field"><span>À surveiller</span>
            <select v-model="f.target" required @change="opnName">
              <option value="" disabled>— Choisir —</option>
              <option v-if="f.target && !opnKnown" :value="f.target">{{ f.target }} (absent du pare-feu)</option>
              <optgroup v-if="opn.gateways.length" label="Passerelles">
                <option v-for="x in opn.gateways" :key="x.id" :value="x.id">{{ x.label }}{{ x.label !== x.name ? ' (' + x.name + ')' : '' }}</option>
              </optgroup>
              <optgroup v-if="opn.peers.length" label="Pairs WireGuard">
                <option v-for="x in opn.peers" :key="x.id" :value="x.id">{{ own(x.instance + ' / ' + x.label) }}{{ x.up ? '' : ' — ' + $t('déconnecté') }}</option>
              </optgroup>
              <optgroup v-if="opn.updates" label="Pare-feu">
                <option :value="opn.updates.id">Mises à jour OPNsense</option>
              </optgroup>
              <optgroup v-if="opn.services.length" label="Services">
                <option v-for="x in opn.services" :key="x.id" :value="x.id">{{ x.label }} ({{ x.id }}){{ x.running ? '' : ' — ' + $t('arrêté') }}</option>
              </optgroup>
            </select>
            <span class="hint" v-if="isUpdates(f)">Signale une nouvelle version, sans rien installer. Le pare-feu la cherche lui-même chaque
              nuit ; les mises à jour d'extensions n'apparaissent qu'après une recherche lancée dans OPNsense.</span>
            <span class="hint" v-else-if="!isPeer">Liste lue sur le pare-feu. Une passerelle donne aussi la latence et les pertes de paquets.</span>
            <span class="hint" v-if="opn.missing.length">Pour en proposer plus, ajoutez ces droits à l'utilisateur de la clé d'API :
              <b>{{ own(opn.missing.join(', ')) }}</b></span></label>
          <template v-else>
            <p v-if="opnError" class="note">{{ opnError }}</p>
            <label class="field"><span>Identifiant du service</span>
              <input type="text" class="mono" v-model.trim="f.target" placeholder="unbound, kea-dhcp4, gw:WAN_DHCP" required>
              <span class="hint">Liste indisponible : saisissez l'identifiant (préfixe gw: pour une passerelle).</span></label>
          </template>
          <p v-if="misleading(f)" class="note">⚠ {{ misleading(f) }}</p>
          <label v-if="isPeer" class="field"><span>Déconnecté après (sans échange)</span>
            <duration-input v-model="f.config.max_age" :min="3" :max="10080" :base="60"></duration-input>
            <span class="hint">Un tunnel WireGuard n'échange rien tant qu'il ne sert pas : un pair inactif paraît alors déconnecté.
              Pour un site distant, réglez <b>Keepalive interval</b> à 25 sur le pair ; pour un téléphone, augmentez plutôt ce délai.</span></label>
        </template>
        <template v-else-if="f.type === 'push'">
          <push-help v-if="id && (pushToken || store.monitors[id]?.type === 'push')" :m="{ ...f, id: Number(id), push_token: pushToken }" @updated="pushToken = $event.push_token"></push-help>
          <p v-else class="note">Après l'enregistrement, la fiche du moniteur affichera le lien secret et les commandes à
            reporter sur la machine (curl pour Linux, PowerShell pour Windows).</p>
        </template>
        <label v-else-if="f.type === 'http'" class="field"><span>URL</span>
          <input type="text" class="mono" v-model="f.target" placeholder="https://nas.lan:5001/" required></label>
        <label v-else class="field"><span>{{ f.config.rtype === 'PTR' ? 'Adresse IP (recherche inverse)' : 'Nom à résoudre' }}</span>
          <input type="text" class="mono" v-model="f.target" :placeholder="f.config.rtype === 'PTR' ? '192.168.1.50' : 'nas.home.lan'" required></label>

        <div class="form-grid">
          <label class="field"><span>Nom</span><input type="text" v-model="f.name" required></label>
          <label v-if="f.type === 'tcp'" class="field"><span>Port</span>
            <input type="number" v-model.number="f.config.port" min="1" max="65535" required></label>
        </div>

        <template v-if="f.type === 'http'">
          <div class="form-grid">
            <label class="field"><span>Méthode</span>
              <select v-model="f.config.method"><option>GET</option><option>HEAD</option><option>POST</option></select></label>
            <label class="field"><span>Codes HTTP acceptés</span>
              <input type="text" class="mono" v-model="f.config.expected_status" placeholder="200-399" required>
              <span class="hint">Plages ou liste : 200-299, 301, 401…</span></label>
            <label class="field"><span>Mot-clé (facultatif)</span>
              <input type="text" v-model="f.config.keyword" placeholder="texte attendu dans la page"></label>
          </div>
          <label v-if="f.config.keyword" class="check"><input type="checkbox" v-model="f.config.keyword_absent"> Hors ligne si le mot-clé est <b>présent</b> (au lieu d'absent)</label>
          <div class="form-grid">
            <label class="field"><span>Authentification</span>
              <select v-model="f.config.auth"><option v-for="(l, k) in HTTP_AUTHS" :key="k" :value="k">{{ l }}</option></select></label>
            <template v-if="f.config.auth === 'oauth2'">
              <label class="field"><span>URL du jeton</span>
                <input type="text" class="mono" v-model.trim="f.config.token_url" maxlength="500" placeholder="https://sso.lan/oauth2/token" required></label>
              <label class="field"><span>Identifiant du client (client ID)</span>
                <input type="text" v-model.trim="f.config.username" maxlength="500" autocomplete="off" required></label>
              <label class="field"><span>Secret du client</span>
                <input type="password" v-model="f.config.password" autocomplete="new-password" :placeholder="secretHint" :required="!secretKept"></label>
              <label class="field"><span>Envoi du secret</span>
                <select v-model="f.config.token_auth">
                  <option value="header">En-tête Authorization</option>
                  <option value="body">Corps de la requête</option>
                </select></label>
              <label class="field"><span>Portée (scope, facultatif)</span>
                <input type="text" class="mono" v-model.trim="f.config.scope" maxlength="500" autocomplete="off"></label>
              <label class="field"><span>Audience (facultatif)</span>
                <input type="text" class="mono" v-model.trim="f.config.audience" maxlength="500" autocomplete="off"></label>
            </template>
            <label v-else-if="f.config.auth === 'bearer'" class="field"><span>Jeton</span>
              <input type="password" v-model="f.config.password" autocomplete="new-password" :placeholder="secretHint" :required="!secretKept"></label>
            <template v-else-if="f.config.auth === 'basic' || f.config.auth === 'ntlm'">
              <label class="field"><span>Nom d'utilisateur</span>
                <input type="text" v-model.trim="f.config.username" maxlength="500" autocomplete="off" required></label>
              <label class="field"><span>Mot de passe</span>
                <input type="password" v-model="f.config.password" autocomplete="new-password" :placeholder="secretHint" :required="!secretKept"></label>
              <label v-if="f.config.auth === 'ntlm'" class="field"><span>Domaine (facultatif)</span>
                <input type="text" v-model.trim="f.config.domain" maxlength="500" autocomplete="off" placeholder="ENTREPRISE"></label>
            </template>
          </div>
          <template v-if="f.config.auth === 'mtls'">
            <label class="field"><span>Certificat client (PEM)</span>
              <textarea class="mono" rows="4" v-model="f.config.tls_cert" spellcheck="false" placeholder="-----BEGIN CERTIFICATE-----" required></textarea></label>
            <label class="field"><span>Clé privée (PEM, sans phrase secrète)</span>
              <textarea class="mono" rows="4" v-model="f.config.tls_key" spellcheck="false" autocomplete="off"
                        :placeholder="secretHint || '-----BEGIN PRIVATE KEY-----'" :required="!secretKept"></textarea></label>
            <label class="field"><span>Certificat de l'autorité (PEM, facultatif)</span>
              <textarea class="mono" rows="4" v-model="f.config.tls_ca" spellcheck="false" placeholder="-----BEGIN CERTIFICATE-----"></textarea>
              <span class="hint">Pour un serveur dont le certificat vient de votre propre autorité.</span></label>
          </template>
          <p v-if="f.config.auth !== 'none'" class="note">Certaines pages répondent même sans authentification : ajoutez un mot-clé
            visible seulement une fois connecté. Le secret est conservé par WakeMyLAN et n'est jamais renvoyé au navigateur.
            <template v-if="/^http:/i.test(f.target || '') && ['basic', 'bearer', 'oauth2'].includes(f.config.auth)"><br>⚠ Avec une adresse
              en http://, il circule en clair sur le réseau.</template></p>
          <label class="check"><input type="checkbox" v-model="f.config.verify_tls"> Vérifier le certificat TLS
            <span class="muted small">(décochez pour un certificat auto-signé)</span></label>
          <label class="check"><input type="checkbox" v-model="f.config.follow_redirects"> Suivre les redirections</label>
        </template>

        <template v-if="isGroup">
          <div class="field"><span>Membres ({{ memberCount }}) — importance dans le groupe</span>
            <div class="gm-list">
              <div v-for="m in memberChoices" :key="m.id" class="member-row" :class="{ on: member(m.id) }">
                <label class="check"><input type="checkbox" :checked="!!member(m.id)" @change="toggleMember(m.id, $event.target.checked)">
                  <span class="dot" :class="statusOf(m).cls"></span> {{ m.name }}
                  <span class="badge">{{ MONITOR_LABELS[m.type] || m.type }}</span></label>
                <div v-if="member(m.id)" class="chips importance">
                  <button type="button" class="chip" :class="{ active: member(m.id).required }" @click="setRequired(m.id, true)"
                          title="Hors ligne = groupe en défaut">Obligatoire</button>
                  <button type="button" class="chip" :class="{ active: !member(m.id).required }" @click="setRequired(m.id, false)"
                          title="Compté dans les seuils ci-dessous">Facultatif</button>
                </div>
                <span v-else-if="m.parent_id && m.parent_id !== Number(id) && store.monitors[m.parent_id]" class="muted small">
                  dans « {{ store.monitors[m.parent_id].name }} »</span>
              </div>
              <div v-if="!memberChoices.length" class="muted small">Aucun autre moniteur : créez d'abord les moniteurs à regrouper.</div>
            </div>
            <span class="hint">Obligatoire : s'il est hors ligne, le groupe est en défaut. Facultatif : compté dans les seuils ci-dessous.
              Un moniteur n'appartient qu'à un seul groupe.</span></div>

          <template v-if="optCount">
            <div class="form-grid">
              <label class="field"><span>En ligne si au moins … facultatifs répondent</span>
                <select :value="f.config.up_min == null ? 'all' : f.config.up_min" @change="setUpMin($event.target.value)">
                  <option value="all">tous ({{ optCount }})</option>
                  <option v-for="k in optCount - 1" :key="k" :value="optCount - k">{{ optCount - k }}</option>
                </select>
                <span class="hint">En dessous : partiel.</span></label>
              <label class="field"><span>En défaut si moins de … facultatifs répondent</span>
                <select :value="f.config.down_below == null ? 'all' : f.config.down_below" @change="setDownBelow($event.target.value)">
                  <option :value="0">jamais (les facultatifs seuls ne mettent pas en défaut)</option>
                  <option v-for="k in optCount" :key="k" :value="k">{{ k }}{{ k === 1 ? ' (défaut quand tous sont hors ligne)' : '' }}</option>
                </select></label>
            </div>
            <div class="preview">
              <div class="muted small">Aperçu{{ reqCount ? ' (obligatoires en ligne ; un obligatoire hors ligne = en défaut)' : '' }} :</div>
              <div class="preview-rows">
                <div v-for="r in preview" :key="r.k" class="preview-row">
                  <span>{{ r.k }}/{{ optCount }} facultatif(s) en ligne</span>
                  <span class="badge" :class="r.state">{{ r.label }}</span>
                </div>
              </div>
            </div>
          </template>
          <p v-else-if="reqCount" class="note">Tous les membres sont obligatoires : le groupe est en défaut dès qu'un seul est hors ligne.</p>
          <p class="note">Membres en maintenance ou en pause : ignorés. Un membre « partiel » compte comme en ligne.</p>
        </template>

        <div v-if="!restricted && groupChoices.length" class="form-grid">
          <label class="field"><span>{{ isGroup ? 'Groupe parent (facultatif)' : 'Fait partie du groupe (facultatif)' }}</span>
            <select v-model="f.parent_id">
              <option :value="null">— aucun —</option>
              <option v-for="g in groupChoices" :key="g.id" :value="g.id">{{ g.name }}</option>
            </select></label>
          <div v-if="f.parent_id" class="field"><span>Importance dans ce groupe</span>
            <div class="chips">
              <button type="button" class="chip" :class="{ active: f.group_required }" @click="f.group_required = true">Obligatoire</button>
              <button type="button" class="chip" :class="{ active: !f.group_required }" @click="f.group_required = false">Facultatif</button>
            </div></div>
        </div>

        <template v-if="SERVICE_TYPES.includes(f.type)">
          <div class="form-grid">
            <label class="field"><span>Port</span><input type="number" v-model.number="f.config.port" min="1" max="65535" required></label>
            <label v-if="MAIL_TYPES.includes(f.type)" class="field"><span>Sécurité</span>
              <select v-model="f.config.security" @change="mailPort">
                <option value="none">Aucune</option><option value="starttls">STARTTLS</option><option value="ssl">SSL / TLS</option>
              </select></label>
            <label v-if="f.type === 'ntp'" class="field"><span>Décalage maximal (ms)</span>
              <input type="number" v-model.number="f.config.max_offset_ms" min="0">
              <span class="hint">Hors ligne si l'horloge du serveur s'écarte davantage (0 = pas de limite).</span></label>
            <template v-if="f.type !== 'ntp'">
              <label class="field"><span>Utilisateur{{ f.type === 'redis' ? ' (Redis 6+, facultatif)' : ' (facultatif)' }}</span>
                <input type="text" v-model="f.config.username" autocomplete="off"></label>
              <label class="field"><span>Mot de passe</span>
                <input type="password" v-model="f.config.password" autocomplete="new-password"
                       :placeholder="f.config.password_set ? '•••••••• (enregistré, laisser vide pour le garder)' : 'facultatif'"></label>
            </template>
            <label v-if="DB_TYPES.includes(f.type)" class="field"><span>{{ f.type === 'mongodb' ? 'Base d\\'authentification' : 'Base de données' }}</span>
              <input type="text" v-model="f.config.database" :placeholder="f.type === 'mongodb' ? 'admin' : 'facultatif'"></label>
            <label v-if="'query' in f.config" class="field"><span>Requête (facultatif)</span>
              <input type="text" class="mono" v-model="f.config.query" placeholder="SELECT 1">
              <span class="hint">Exécutée avec l'identifiant indiqué ; le moniteur tombe si elle échoue.</span></label>
          </div>
          <label v-if="'tls' in f.config" class="check"><input type="checkbox" v-model="f.config.tls"> Connexion chiffrée (TLS)</label>
          <label v-if="'verify_tls' in f.config && (MAIL_TYPES.includes(f.type) ? f.config.security !== 'none' : f.config.tls)" class="check">
            <input type="checkbox" v-model="f.config.verify_tls"> Vérifier le certificat TLS</label>
          <template v-if="f.type === 'mqtt'">
            <div class="form-grid">
              <label class="field"><span>Sujet MQTT (facultatif)</span>
                <input type="text" class="mono" v-model.trim="f.config.topic" maxlength="500" placeholder="zigbee2mqtt/bridge/state">
                <span class="hint">Un seul sujet, sans + ni #. Vide : seule la connexion au broker est vérifiée.</span></label>
              <label class="field"><span>Type de vérification du message</span>
                <select v-model="f.config.check">
                  <option value="keyword">Contient un mot-clé</option>
                  <option value="json">Valeur d'un champ JSON</option>
                  <option value="any">Message reçu, quel que soit son contenu</option>
                </select></label>
              <label v-if="f.config.check === 'keyword'" class="field"><span>Mot-clé attendu</span>
                <input type="text" v-model="f.config.keyword" maxlength="500" placeholder="online" :required="!!f.config.topic">
                <span class="hint">Majuscules et minuscules comptent. Attention : « connected » se trouve aussi dans « disconnected ».</span></label>
              <template v-if="f.config.check === 'json'">
                <label class="field"><span>Champ JSON</span>
                  <input type="text" class="mono" v-model.trim="f.config.json_path" maxlength="500" placeholder="state" :required="!!f.config.topic">
                  <span class="hint">Sous-champ : batterie.niveau ; élément d'une liste : capteurs[0].etat</span></label>
                <label class="field"><span>Valeur attendue</span>
                  <input type="text" class="mono" v-model.trim="f.config.expected" maxlength="500" placeholder="online" :required="!!f.config.topic"></label>
              </template>
            </div>
            <label v-if="f.config.check === 'keyword'" class="check"><input type="checkbox" v-model="f.config.keyword_absent"> Hors ligne si le mot-clé est <b>présent</b> (au lieu d'absent)</label>
            <p class="note">Le premier message lu décide de l'état. Si le broker en conserve un (option « retain »),
              il est lu tout de suite, même si l'appareil ne publie plus. Sinon, un message doit arriver pendant le délai d'attente réglé plus bas.</p>
          </template>
          <p v-if="DB_TYPES.includes(f.type) || MAIL_TYPES.includes(f.type)" class="note">Conseil : utilisez un compte dédié en lecture
            seule. Le mot de passe est conservé par WakeMyLAN et n'est jamais renvoyé au navigateur.</p>
        </template>

        <div v-if="f.type === 'dns'" class="form-grid">
          <label class="field"><span>Type d'enregistrement</span>
            <select v-model="f.config.rtype"><option v-for="t in DNS_TYPES" :key="t">{{ t }}</option></select></label>
          <label class="field"><span>Serveur DNS (facultatif)</span>
            <input type="text" class="mono" v-model="f.config.server" placeholder="résolveur système">
            <span class="hint">Adresse IP, ex. votre AdGuard.</span></label>
          <label class="field"><span>Réponse attendue (facultatif)</span>
            <input type="text" class="mono" v-model="f.config.expected" placeholder="ex. 192.168.1.50">
            <span class="hint">Hors ligne si aucune réponse ne contient ce texte.</span></label>
        </div>
      </div>
    </fieldset>

    <fieldset>
      <legend>Fréquence</legend>
      <div class="form-grid">
        <label class="field"><span>{{ f.type === 'push' ? 'Délai maximal sans battement' : 'Intervalle' }}</span>
          <duration-input v-model="f.interval" :min="10" :max="86400"></duration-input>
          <span v-if="f.type === 'push'" class="hint">Hors ligne si la machine n'a pas appelé le lien depuis ce délai. Au moins 3 minutes avec une tâche planifiée.</span>
          <span v-else-if="f.interval < usual.interval" class="hint">Conseillé pour ce type : {{ exactDuration(usual.interval) }} ou plus.</span></label>
        <label class="field"><span>Nouveaux essais avant « hors ligne »</span><input type="number" v-model.number="f.retries" min="0" max="20" required></label>
        <label v-if="f.type !== 'push'" class="field"><span>Délai d'attente (s)</span><input type="number" v-model.number="f.timeout" min="0.2" max="120" step="0.1" required></label>
      </div>
      <label class="check" style="margin-top:14px"><input type="checkbox" v-model="f.enabled"> Moniteur actif</label>
    </fieldset>

    <fieldset v-if="!isGroup">
      <legend>Watchdog Wake-on-LAN</legend>
      <div class="form">
        <label class="check"><input type="checkbox" v-model="f.wol_enabled"> Réveiller automatiquement la machine quand elle ne répond plus</label>
        <template v-if="f.wol_enabled">
          <div class="form-grid">
            <label class="field"><span>Adresse MAC à réveiller</span>
              <input type="text" class="mono" v-model="f.wol_mac" placeholder="aa:bb:cc:dd:ee:ff" required></label>
            <label class="field"><span>Après N échecs consécutifs</span><input type="number" v-model.number="f.wol_after" min="1" max="100" required></label>
            <label class="field"><span>Délai entre deux réveils</span><duration-input v-model="f.wol_cooldown" :min="30" :max="86400"></duration-input>
              <span class="hint">Laisser le temps à la machine de démarrer.</span></label>
            <label class="field"><span>Tentatives maximum</span><input type="number" v-model.number="f.wol_max_attempts" min="1" max="50" required></label>
          </div>
          <label class="check"><input type="checkbox" v-model="useWindow"> Limiter à une plage horaire</label>
          <div class="form-grid" v-if="useWindow">
            <label class="field"><span>De</span><input type="time" v-model="f.wol_window_start" required></label>
            <label class="field"><span>À</span><input type="time" v-model="f.wol_window_end" required>
              <span class="hint">Peut passer minuit (ex. 22:00 → 06:00).</span></label>
          </div>
          <p class="note">⚠ Le Wake-on-LAN réveille une machine éteinte ou en veille. Il ne peut rien contre une machine plantée.
            Si vous éteignez volontairement cette machine, utilisez la plage horaire ou mettez le moniteur en pause.</p>
        </template>
      </div>
    </fieldset>

    <fieldset>
      <legend>Notifications</legend>
      <div class="form">
        <div v-if="!notifiers.length" class="note">Aucun canal de notification configuré.
          <router-link v-if="can('admin')" to="/notifications" style="color:var(--accent)">Configurer les notifications →</router-link></div>
        <template v-for="n in notifiers" :key="n.id">
          <label v-if="n.all_monitors" class="check"><input type="checkbox" checked disabled>
            {{ n.name }} <span class="badge">{{ n.type }}</span> <span class="muted small">— envoyé pour tous les moniteurs</span></label>
          <label v-else class="check"><input type="checkbox" :value="n.id" v-model="f.notifiers">
            {{ n.name }} <span class="badge">{{ n.type }}</span>
            <span v-if="!n.on_monitor" class="muted small">— alertes de moniteur désactivées sur ce canal</span></label>
        </template>
      </div>
    </fieldset>

    <div v-if="error" class="error-box">{{ error }}</div>
    <div class="form-foot">
      <button v-if="id" type="button" class="btn danger" style="margin-right:auto" @click="remove">Supprimer</button>
      <router-link to="/monitors" class="btn">{{ dirty ? 'Annuler' : 'Fermer' }}</router-link>
      <button class="btn primary" :disabled="saving || (id && !dirty)">Enregistrer</button>
    </div>
  </form>`,
};

// panneau d'édition de la liste (MonitorForm est défini plus bas)
MonitorsList.components = { ...UI_COMPONENTS, MonitorForm };
