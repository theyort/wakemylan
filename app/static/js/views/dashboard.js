import { api, store, can, statusOf, deviceLabel, ago, pct, ms, EVENT_INFO, monitorTree } from '../store.js';

const VIEW_KEY = 'wolw-dash-monitors';           // présentation des moniteurs, mémorisée dans le navigateur
const savedView = () => { try { return localStorage.getItem(VIEW_KEY) === 'groups' ? 'groups' : 'list'; } catch (e) { return 'list'; } };

export default {
  data: () => ({ wol24: { sent: 0, woke: 0 }, backupAlert: false, monView: savedView(), closed: {} }),
  computed: {
    devices() { return Object.values(store.devices); },
    online() { return this.devices.filter(d => d.online).length; },
    unknown() { return this.devices.filter(d => !d.known).length; },
    monitors() {
      const order = { 0: 0, 4: 1, 2: 2, 1: 3, 3: 4 };
      return Object.values(store.monitors).sort((a, b) =>
        (a.enabled ? order[a.status] ?? 3 : 4) - (b.enabled ? order[b.status] ?? 3 : 4) || a.name.localeCompare(b.name));
    },
    // liste à plat, ou rangée par groupe de moniteurs (membres sous leur groupe)
    rows() {
      return this.monView === 'groups' ? monitorTree(this.monitors, this.closed) : this.monitors.map(m => ({ m, depth: 0, n: 0 }));
    },
    hasGroups() { return this.monitors.some(m => m.type === 'group'); },
    up() { return this.monitors.filter(m => m.enabled && m.status === 1).length; },
    down() { return this.monitors.filter(m => m.enabled && m.status === 0).length; },
    events() { return store.events.slice(0, 25); },
    scan() { return store.scan; },
  },
  async mounted() {
    try { const r = await api('/dashboard'); this.wol24 = r.wol_24h; this.backupAlert = !!r.backup_alert; } catch (e) { /* ignoré */ }
  },
  methods: {
    statusOf, ago, pct, ms, deviceLabel, can,
    // appareil d'un événement, lu au moment de l'affichage (un nouvel appareil arrive juste après son événement)
    devOf(e) { return store.devices[e.device_id] || { name: e.label || '?' }; },
    ev: t => EVENT_INFO[t] || { icon: '•', label: t },
    setView(v) {
      this.monView = v;
      try { localStorage.setItem(VIEW_KEY, v); } catch (e) { /* stockage indisponible */ }
    },
    toggle(id) { this.closed[id] = !this.closed[id]; },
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

    <div class="grid stats">
      <router-link to="/devices" class="card stat"><div class="label">Appareils en ligne</div>
        <div class="value">{{ online }} <small>/ {{ devices.length }}</small></div></router-link>
      <router-link :to="{ path: '/devices', query: { filter: 'new' } }" class="card stat"><div class="label">Appareils non reconnus</div>
        <div class="value" :style="unknown ? 'color:var(--info)' : ''">{{ unknown }}</div></router-link>
      <router-link to="/monitors" class="card stat"><div class="label">Moniteurs</div>
        <div class="value"><span style="color:var(--up)">{{ up }}</span> <small>en ligne</small>
          <template v-if="down"> · <span style="color:var(--down)">{{ down }}</span> <small>hors ligne</small></template></div></router-link>
      <router-link to="/wol" class="card stat"><div class="label">Réveils WoL (24 h)</div>
        <div class="value">{{ wol24.sent }} <small>envoyés · {{ wol24.woke }} réussis</small></div></router-link>
    </div>

    <div class="grid two-col">
      <div class="card">
        <div class="card-head"><h2>Moniteurs</h2>
          <div class="actions">
            <div v-if="monitors.length" class="chips" role="group" aria-label="Présentation des moniteurs">
              <button class="chip" :class="{ active: monView === 'list' }" @click="setView('list')" title="Tous les moniteurs, les pannes d'abord">Liste</button>
              <button class="chip" :class="{ active: monView === 'groups' }" @click="setView('groups')"
                      :title="hasGroups ? 'Chaque moniteur sous son groupe' : 'Aucun groupe de moniteurs : créez un moniteur de type Groupe'">Par groupe</button>
            </div>
            <router-link v-if="can('operator')" to="/monitors/new" class="btn sm primary">+ Ajouter</router-link></div></div>
        <div v-if="!monitors.length" class="empty">Aucun moniteur.<br>
          Ouvrez un appareil dans <router-link to="/devices" style="color:var(--accent)">Réseau</router-link> pour le surveiller et activer le Wake-on-LAN.</div>
        <div class="mon-list">
          <router-link v-for="{ m, depth, n } in rows" :key="m.id" :to="'/monitors/' + m.id" class="mon-row"
                       :class="{ 'is-group': monView === 'groups' && m.type === 'group' }" :style="depth ? { paddingLeft: (18 + depth * 28) + 'px' } : null">
            <span class="pct" :class="m.enabled ? (statusOf(m).cls || 'unknown') : 'unknown'">{{ pct(m.uptime_24h) }}</span>
            <div class="info">
              <div class="t">
                <button v-if="n" class="toggle" @click.prevent.stop="toggle(m.id)" :title="closed[m.id] ? 'Déplier' : 'Replier'">{{ closed[m.id] ? '+' : '−' }}</button>
                <span v-else-if="depth" class="muted">↳</span>
                {{ m.name }} <span v-if="m.wol_enabled" class="badge info" title="Watchdog Wake-on-LAN actif">WoL</span></div>
              <div class="s">{{ statusOf(m).label }} · {{ ms(m.last_latency) }} · {{ m.last_msg || '' }}</div>
            </div>
            <beats :beats="m.beats" :max="30"></beats>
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
