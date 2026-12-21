import { api, store, can, statusOf, deviceLabel, shortHost, ago, pct, ms, toast, EVENT_INFO, monitorTree } from '../store.js';
import { t } from '../i18n.js';
import { TYPES, ICONS, guessType } from './diagram.js';
import { UI_COMPONENTS, MONITOR_ICONS, loadPrefs, savePrefs } from '../ui.js';

const PREFS_KEY = 'wolw-dashboard';               // présentation, mémorisée dans le navigateur
const VIEWS = [['list', '☰ Liste', "Tous les moniteurs, les pannes d'abord"], ['groups', '▤ Par groupe', 'Chaque moniteur sous son groupe']];
// destination de chaque compteur du bandeau
const TILE_ROUTES = {
  devices: { path: '/devices', query: { filter: 'online' } }, new: { path: '/devices', query: { filter: 'new' } },
  up: { path: '/monitors', query: { filter: 'up' } }, down: { path: '/monitors', query: { filter: 'down' } },
  warn: { path: '/monitors', query: { filter: 'warn' } }, wol: { path: '/wol' },
};

export default {
  components: UI_COMPONENTS,
  data() {
    // ancienne clé (liste ou groupes) reprise une fois
    let legacy = null;
    try { legacy = localStorage.getItem('wolw-dash-monitors'); } catch (e) { /* stockage indisponible */ }
    return { wol24: { sent: 0, woke: 0 }, backupAlert: false, VIEWS, ICONS, MONITOR_ICONS, TYPES,
      prefs: loadPrefs(PREFS_KEY, { monView: legacy === 'groups' ? 'groups' : 'list', closed: {} }) };
  },
  computed: {
    devices() { return Object.values(store.devices); },
    online() { return this.devices.filter(d => d.online).length; },
    unknown() { return this.devices.filter(d => !d.known).length; },
    gatewayId() { const gw = store.scan?.interface?.gateway; return this.devices.find(x => x.ip === gw)?.id; },
    favorites() {
      return this.devices.filter(d => d.favorite).sort((a, b) => deviceLabel(a).localeCompare(deviceLabel(b)));
    },
    monitors() {
      const order = { 0: 0, 4: 1, 2: 2, 1: 3, 3: 4 };
      return Object.values(store.monitors).sort((a, b) =>
        (a.enabled ? order[a.status] ?? 3 : 4) - (b.enabled ? order[b.status] ?? 3 : 4) || a.name.localeCompare(b.name));
    },
    // liste à plat, ou rangée par groupe de moniteurs (membres sous leur groupe)
    rows() {
      return this.prefs.monView === 'groups' ? monitorTree(this.monitors, this.prefs.closed) : this.monitors.map(m => ({ m, depth: 0, n: 0 }));
    },
    active() { return this.monitors.filter(m => m.enabled); },
    up() { return this.active.filter(m => m.status === 1).length; },
    failing() { return this.active.filter(m => m.status === 0); },
    warn() { return this.active.filter(m => m.status === 2 || m.status === 4).length; },
    uptime() {
      const u = this.active.filter(m => m.uptime_24h != null).map(m => m.uptime_24h);
      return u.length ? u.reduce((a, b) => a + b, 0) / u.length : null;
    },
    tiles() {
      const n = this.devices.length, a = this.active.length;
      return [
        { k: 'devices', label: 'Appareils en ligne', n: this.online, suffix: ` / ${n}`, cls: 'up', bar: n ? Math.round(100 * this.online / n) : 0 },
        { k: 'new', label: 'Non reconnus', n: this.unknown, cls: this.unknown ? 'info' : '' },
        { k: 'up', label: 'Moniteurs en ligne', n: this.up, suffix: ` / ${a}`, cls: 'up', bar: a ? Math.round(100 * this.up / a) : 0 },
        { k: 'down', label: 'En panne', n: this.failing.length, cls: this.failing.length ? 'down' : '',
          sub: this.uptime != null ? t('Disponibilité 24 h : {0}', pct(this.uptime)) : '' },
        { k: 'warn', label: 'Dégradés', n: this.warn, cls: this.warn ? 'pending' : '' },
        { k: 'wol', label: 'Réveils WoL (24 h)', n: this.wol24.sent, cls: 'maint', sub: t('{0} réussi(s)', this.wol24.woke) },
      ];
    },
    events() { return store.events.slice(0, 25); },
    scan() { return store.scan; },
  },
  watch: { prefs: { deep: true, handler(p) { savePrefs(PREFS_KEY, p); } } },
  async mounted() {
    try { const r = await api('/dashboard'); this.wol24 = r.wol_24h; this.backupAlert = !!r.backup_alert; } catch (e) { /* ignoré */ }
  },
  methods: {
    statusOf, ago, pct, ms, deviceLabel, shortHost, can,
    // appareil d'un événement, lu au moment de l'affichage (un nouvel appareil arrive juste après son événement)
    devOf(e) { return store.devices[e.device_id] || { name: e.label || '?' }; },
    ev: t => EVENT_INFO[t] || { icon: '•', label: t },
    go(k) { this.$router.push(TILE_ROUTES[k]); },
    toggle(id) { if (this.prefs.closed[id]) delete this.prefs.closed[id]; else this.prefs.closed[id] = true; },
    icon(m) { return MONITOR_ICONS[m.type] || MONITOR_ICONS.ping; },
    stCls(m) { return !m.enabled ? '' : (statusOf(m).cls || '') + (m.status === 0 ? ' alert' : ''); },
    typeOf(d) { return guessType(d, this.gatewayId); },
    async wake(d) {
      try { await api(`/devices/${d.id}/wake`, { method: 'POST' }); } catch (e) { toast(e.message, 'down'); }
    },
    async scanNow() { store.scan = await api('/scan', { method: 'POST' }); },
  },
  template: `
  <div>
    <div class="page-head">
      <h1>Tableau de bord</h1>
      <div class="actions">
        <span v-if="scan" class="muted small" style="align-self:center">
          <template v-if="scan.scanning">Scan en cours…</template>
          <template v-else-if="scan.last_scan">Dernier scan {{ ago(scan.last_scan) }}</template>
        </span>
        <button v-if="can('operator')" class="btn" @click="scanNow" :disabled="scan && scan.scanning">↻ Scanner le réseau</button>
      </div>
    </div>
    <div v-if="scan && scan.error" class="error-box" style="margin-bottom:16px">{{ scan.error }}</div>
    <div v-if="backupAlert" class="error-box" style="margin-bottom:16px">Les sauvegardes ne sont plus copiées hors de la carte SD depuis plusieurs jours.
      <router-link to="/settings?tab=backup" style="color:inherit;text-decoration:underline">Vérifier les paramètres →</router-link></div>

    <!-- état général -->
    <div v-if="monitors.length" class="health card" :class="failing.length ? 'bad' : warn ? 'warn' : 'good'">
      <span class="health-ic">{{ failing.length ? '!' : '✓' }}</span>
      <div class="health-body">
        <b v-if="failing.length">{{ failing.length }} moniteur(s) en panne</b>
        <b v-else-if="warn">Tout répond, {{ warn }} moniteur(s) dégradé(s)</b>
        <b v-else>Tous les moniteurs sont en ligne</b>
        <div v-if="failing.length" class="health-list">
          <router-link v-for="m in failing" :key="m.id" :to="'/monitors/' + m.id" class="health-chip">
            <state-icon sm :path="icon(m)" cls="down"></state-icon>{{ m.name }}
            <span v-if="m.last_msg" class="muted small health-msg">{{ m.last_msg }}</span></router-link>
        </div>
        <div v-else class="muted small">{{ online }} appareil(s) en ligne sur {{ devices.length }}<template v-if="uptime != null"> · disponibilité moyenne sur 24 h : {{ pct(uptime) }}</template></div>
      </div>
    </div>

    <kpi-bar :tiles="tiles" @pick="go"></kpi-bar>

    <div v-if="favorites.length" class="card list-card fav-card">
      <div class="card-head"><h2>Favoris</h2><router-link :to="{ path: '/devices', query: { filter: 'favorite' } }" class="muted small" style="margin-left:auto">Tout voir →</router-link></div>
      <div class="fav-grid">
        <router-link v-for="d in favorites" :key="d.id" :to="'/devices/' + d.id" class="fav" :class="{ off: !d.online }">
          <state-icon sm :path="ICONS[typeOf(d)] || ICONS.other" :cls="d.online ? 'up' : 'down'" :title="d.online ? 'En ligne' : 'Hors ligne'"></state-icon>
          <div class="fav-name"><div class="t">{{ deviceLabel(d) }}</div><div class="s">{{ d.online ? d.ip : 'vu ' + ago(d.last_seen) }}</div></div>
          <button v-if="!d.online && !d.is_self && can('operator')" class="btn ghost icon" title="Envoyer un Wake-on-LAN" @click.prevent.stop="wake(d)"><i class="i-power"></i></button>
        </router-link>
      </div>
    </div>

    <div class="grid two-col">
      <div class="card list-card">
        <div class="card-head"><h2>Moniteurs</h2>
          <div class="actions">
            <view-toggle v-if="monitors.length" v-model="prefs.monView" :options="VIEWS"></view-toggle>
            <router-link v-if="can('operator')" to="/monitors/new" class="btn sm primary">+ Ajouter</router-link></div></div>
        <div v-if="!monitors.length" class="empty">Aucun moniteur.<br>
          Ouvrez un appareil dans <router-link to="/devices" style="color:var(--accent)">Réseau</router-link> pour le surveiller et activer le Wake-on-LAN.</div>
        <div class="mon-list">
          <router-link v-for="{ m, depth, n } in rows" :key="m.id" :to="'/monitors/' + m.id" class="mon-row mrow"
                       :class="{ 'is-group': prefs.monView === 'groups' && m.type === 'group', off: !m.enabled }" :style="{ '--depth': depth }">
            <state-icon sm :path="icon(m)" :cls="stCls(m)" :title="statusOf(m).label"></state-icon>
            <div class="info">
              <div class="t">
                <button v-if="n" class="toggle" @click.prevent.stop="toggle(m.id)" :title="prefs.closed[m.id] ? 'Déplier' : 'Replier'">{{ prefs.closed[m.id] ? '+' : '−' }}</button>
                <span v-else-if="depth" class="muted">↳</span>
                {{ m.name }} <span v-if="m.wol_enabled" class="badge info" title="Watchdog Wake-on-LAN actif">WoL</span></div>
              <div class="s">{{ statusOf(m).label }} · {{ ms(m.last_latency) }} · {{ m.last_msg || '' }}</div>
            </div>
            <beats :beats="m.beats" :max="30"></beats>
            <span class="pct" :class="m.enabled ? (statusOf(m).cls || 'unknown') : 'unknown'" title="Disponibilité sur 24 h">{{ pct(m.uptime_24h) }}</span>
          </router-link>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h2>Activité du réseau</h2><span class="live" :class="{ on: store.wsOnline }"></span></div>
        <div v-if="!events.length" class="empty">Aucun événement pour l'instant.</div>
        <ul class="feed">
          <li v-for="e in events" :key="e.id">
            <span class="ic" :class="e.type">{{ ev(e.type).icon }}</span>
            <div class="body">
              <router-link :to="'/devices/' + e.device_id"><b>{{ deviceLabel(devOf(e)) }}</b></router-link>
              <div class="muted small">{{ ev(e.type).label }}<template v-if="e.detail"> · {{ e.detail }}</template></div>
            </div>
            <span class="when">{{ ago(e.ts) }}</span>
          </li>
        </ul>
      </div>
    </div>
  </div>`,
  setup() { return { store }; },
};
