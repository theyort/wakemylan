import { api, store, can, deviceLabel, dateTime, ago, duration, ipKey, toast } from '../store.js';
import { t } from '../i18n.js';
import { UI_COMPONENTS, UI_ICONS } from '../ui.js';

const kindOf = w => (w.result === 1 ? 'ok' : w.result === 0 ? 'fail' : 'pending');

export default {
  components: UI_COMPONENTS,
  data: () => ({ log: [], deviceId: '', mac: '', broadcast: '', busy: false, error: '', q: '', filter: 'all', UI_ICONS }),
  computed: {
    devices() { return Object.values(store.devices).filter(d => !d.is_self).sort((a, b) => ipKey(a.ip) - ipKey(b.ip)); },
    // machines hors ligne mises en favori : réveil en un clic
    quick() { return this.devices.filter(d => d.favorite && !d.online); },
    rows() {
      const q = this.q.trim().toLowerCase();
      return this.log.filter(w => (this.filter === 'all' || kindOf(w) === this.filter)
        && (!q || [w.device_label, w.monitor_name, w.mac, w.trigger].some(v => v && v.toLowerCase().includes(q))));
    },
    tiles() {
      const n = k => this.log.filter(w => kindOf(w) === k).length, day = Date.now() / 1000 - 86400;
      const waits = this.log.filter(w => w.woke_at).map(w => w.woke_at - w.ts);
      const ok = n('ok'), fail = n('fail'), checked = ok + fail;
      return [
        { k: 'all', label: 'Réveils', n: this.log.length, cls: '', sub: t('{0} sur 24 h', this.log.filter(w => w.ts > day).length) },
        { k: 'ok', label: 'Réussis', n: ok, cls: 'up', bar: checked ? Math.round(100 * ok / checked) : null,
          sub: waits.length ? t('en {0} en moyenne', duration(waits.reduce((a, b) => a + b, 0) / waits.length)) : '' },
        { k: 'fail', label: 'Sans effet', n: fail, cls: fail ? 'down' : '' },
        { k: 'pending', label: 'Non vérifiés', n: n('pending'), cls: 'muted', sub: 'sans moniteur pour le confirmer' },
      ];
    },
  },
  watch: { deviceId(id) { if (id) this.mac = store.devices[id].mac; } },
  mounted() { this.load(); this.timer = setInterval(() => { if (!document.hidden) this.load(); }, 15000); },
  beforeUnmount() { clearInterval(this.timer); },
  methods: {
    deviceLabel, dateTime, ago, duration, can,
    async load() { this.log = await api('/wol/log'); },
    async send() {
      this.error = ''; this.busy = true;
      try {
        await api('/wol', { method: 'POST', body: { mac: this.mac, broadcast: this.broadcast || null } });
        toast(`Paquet magique envoyé à ${this.mac}`, 'up');
        this.load();
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    wakeTitle(d) { return t('Envoyer un Wake-on-LAN à {0}', deviceLabel(d)); },
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    async wakeDev(d) {
      try { await api(`/devices/${d.id}/wake`, { method: 'POST' }); toast(`Paquet magique envoyé à ${d.mac}`, 'up'); this.load(); }
      catch (e) { toast(e.message, 'down'); }
    },
    stCls: w => (w.result === 1 ? 'up' : w.result === 0 ? 'down' : ''),
    result: w => w.result === 1 ? ['up', 'Réveillé'] : w.result === 0 ? ['down', 'Sans effet'] : ['', w.monitor_id ? 'En attente' : 'Non vérifié'],
  },
  template: `
  <div>
    <div class="page-head"><h1>Wake-on-LAN</h1></div>
    <kpi-bar :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div v-if="quick.length && can('operator')" class="card list-card fav-card">
      <div class="card-head"><h2>Réveil rapide</h2><span class="muted small">favoris hors ligne</span></div>
      <div class="fav-grid">
        <button v-for="d in quick" :key="d.id" type="button" class="fav" @click="wakeDev(d)" :title="wakeTitle(d)">
          <state-icon sm :path="UI_ICONS.power" cls="down"></state-icon>
          <div class="fav-name"><div class="t">{{ deviceLabel(d) }}</div><div class="s">vu {{ ago(d.last_seen) }}</div></div>
          <i class="i-power"></i>
        </button>
      </div>
    </div>
    <div class="grid" :class="{ 'two-col': can('operator') }">
      <div class="card list-card">
        <div class="card-head"><h2>Journal des réveils</h2>
          <input v-if="log.length" type="search" v-model="q" placeholder="Rechercher…" style="margin-left:auto;max-width:220px"></div>
        <div v-if="!log.length" class="empty">Aucun paquet envoyé pour l'instant.</div>
        <div v-else-if="!rows.length" class="empty">Aucun réveil.</div>
        <div class="table-wrap" v-else>
          <table>
            <thead><tr><th>Date</th><th>Machine</th><th>Déclencheur</th><th>Résultat</th></tr></thead>
            <tbody><tr v-for="w in rows" :key="w.id">
              <td style="white-space:nowrap"><div class="name-cell"><state-icon sm :path="UI_ICONS.power" :cls="stCls(w)"></state-icon>
                <div><div>{{ dateTime(w.ts) }}</div><div class="muted small">{{ ago(w.ts) }}</div></div></div></td>
              <td><router-link v-if="w.device_id" :to="'/devices/' + w.device_id" style="color:var(--accent)">{{ w.device_label }}</router-link>
                <span v-else-if="w.monitor_name">{{ w.monitor_name }}</span>
                <div class="mono muted small">{{ w.mac }}</div></td>
              <td>{{ w.trigger }}<div v-if="w.monitor_name" class="muted small">moniteur : {{ w.monitor_name }}</div></td>
              <td><span class="badge" :class="result(w)[0]">{{ result(w)[1] }}</span>
                <div v-if="w.woke_at" class="muted small">en {{ duration(w.woke_at - w.ts) }}</div></td>
            </tr></tbody>
          </table>
        </div>
      </div>
      <form v-if="can('operator')" class="card card-pad form" @submit.prevent="send">
        <h2>Réveil manuel</h2>
        <label class="field"><span>Appareil connu</span>
          <select v-model="deviceId"><option value="">— Saisie manuelle —</option>
            <option v-for="d in devices" :key="d.id" :value="d.id">{{ deviceLabel(d) }} ({{ d.mac }})</option></select></label>
        <label class="field"><span>Adresse MAC</span><input type="text" class="mono" v-model="mac" placeholder="aa:bb:cc:dd:ee:ff" required></label>
        <label class="field"><span>Adresse de broadcast (facultatif)</span>
          <input type="text" class="mono" v-model="broadcast" :placeholder="store.scan?.interface?.broadcast || '192.168.1.255'">
          <span class="hint">Le paquet part toujours vers le broadcast du réseau local et 255.255.255.255, ainsi qu'en trame Ethernet brute.</span></label>
        <div v-if="error" class="error-box">{{ error }}</div>
        <button class="btn primary" :disabled="busy"><i class="i-power"></i> Envoyer le paquet magique</button>
        <p class="note">Côté machine cible, le Wake-on-LAN doit être activé dans le BIOS/UEFI et dans les options
          de la carte réseau (Windows : « Autoriser ce périphérique à sortir l'ordinateur de la veille »,
          désactiver le « démarrage rapide »). Il fonctionne de façon fiable avec une connexion filaire.</p>
      </form>
    </div>
  </div>`,
  setup() { return { store }; },
};
