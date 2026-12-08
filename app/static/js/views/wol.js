import { api, store, can, deviceLabel, dateTime, duration, ipKey, toast } from '../store.js';

export default {
  data: () => ({ log: [], deviceId: '', mac: '', broadcast: '', busy: false, error: '' }),
  computed: {
    devices() { return Object.values(store.devices).filter(d => !d.is_self).sort((a, b) => ipKey(a.ip) - ipKey(b.ip)); },
  },
  watch: { deviceId(id) { if (id) this.mac = store.devices[id].mac; } },
  mounted() { this.load(); this.timer = setInterval(() => { if (!document.hidden) this.load(); }, 15000); },
  beforeUnmount() { clearInterval(this.timer); },
  methods: {
    deviceLabel, dateTime, duration, can,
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
    result: w => w.result === 1 ? ['up', 'Réveillé'] : w.result === 0 ? ['down', 'Sans effet'] : ['', w.monitor_id ? 'En attente' : 'Non vérifié'],
  },
  template: `
  <div>
    <div class="page-head"><h1>Wake-on-LAN</h1></div>
    <div class="grid" :class="{ 'two-col': can('operator') }">
      <div class="card">
        <div class="card-head"><h2>Journal des réveils</h2></div>
        <div v-if="!log.length" class="empty">Aucun paquet envoyé pour l'instant.</div>
        <div class="table-wrap" v-else>
          <table>
            <thead><tr><th>Date</th><th>Machine</th><th>Déclencheur</th><th>Résultat</th></tr></thead>
            <tbody><tr v-for="w in log" :key="w.id">
              <td style="white-space:nowrap">{{ dateTime(w.ts) }}</td>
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
