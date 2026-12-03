import { api, can, ago, toast } from '../store.js';

const DEFAULTS = {
  ntfy: { server: 'https://ntfy.sh', topic: '', token: '', username: '', password: '' },
  pushover: { user_key: '', token: '', device: '', sound: '' },
};
const blank = (type = 'ntfy') => ({
  id: null, name: '', type, config: { ...DEFAULTS[type] }, enabled: true, all_monitors: true,
  on_monitor: true, on_wol: true, on_new_device: false, secrets_set: {},
});

export default {
  data: () => ({ list: [], f: null, error: '', busy: false, testing: false }),
  created() { this.load(); },
  methods: {
    ago, can,
    // type changé par l'utilisateur (et non à l'ouverture d'un autre canal) : configuration par défaut
    typeChanged() { this.f.config = { ...DEFAULTS[this.f.type] }; this.f.secrets_set = {}; },
    async load() { this.list = await api('/notifiers'); },
    edit(n) {
      this.error = '';
      if (!n) { this.f = blank(); return; }
      const { secrets_set, ...config } = n.config;
      this.f = { ...n, enabled: !!n.enabled, all_monitors: !!n.all_monitors, on_monitor: !!n.on_monitor,
                 on_wol: !!n.on_wol, on_new_device: !!n.on_new_device, config: { ...DEFAULTS[n.type], ...config },
                 secrets_set: secrets_set || {} };
    },
    body() {
      const { id, name, type, config, enabled, all_monitors, on_monitor, on_wol, on_new_device } = this.f;
      return { id, name, type, config, enabled, all_monitors, on_monitor, on_wol, on_new_device };
    },
    async save() {
      this.error = ''; this.busy = true;
      try {
        const b = this.body();
        await api(b.id ? `/notifiers/${b.id}` : '/notifiers', { method: b.id ? 'PUT' : 'POST', body: b });
        toast('Canal de notification enregistré', 'up');
        this.f = null; await this.load();
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async test() {
      this.error = ''; this.testing = true;
      try { await api('/notifiers/test', { method: 'POST', body: this.body() }); toast('Notification de test envoyée', 'up'); }
      catch (e) { this.error = e.message; }
      this.testing = false;
    },
    async remove(n) {
      if (!confirm(`Supprimer le canal « ${n.name} » ?`)) return;
      await api(`/notifiers/${n.id}`, { method: 'DELETE' });
      if (this.f?.id === n.id) this.f = null;
      this.load();
    },
    events(n) {
      return [n.on_monitor && 'moniteurs', n.on_wol && 'Wake-on-LAN', n.on_new_device && 'nouveaux appareils']
        .filter(Boolean).join(' · ') || 'aucun événement';
    },
    secretHint(k) { return this.f.secrets_set?.[k] ? 'enregistré — laisser vide pour conserver' : ''; },
  },
  template: `
  <div>
    <div class="page-head"><h1>Notifications</h1>
      <div class="actions" v-if="can('admin')"><button class="btn primary" @click="edit(null)">+ Nouveau canal</button></div></div>

    <div class="grid" :class="{ 'two-col': f }">
      <div class="card">
        <div v-if="!list.length" class="empty">Aucun canal de notification.<br>
          Ajoutez ntfy (gratuit, application mobile) ou Pushover pour être prévenu sur votre téléphone.</div>
        <div class="mon-list">
          <div v-for="n in list" :key="n.id" class="mon-row" style="grid-template-columns:auto minmax(0,1fr) auto">
            <span class="dot" :class="!n.enabled ? '' : n.last_error ? 'down' : 'up'"></span>
            <div class="info">
              <div class="t">{{ n.name }} <span class="badge">{{ n.type === 'ntfy' ? 'ntfy' : 'Pushover' }}</span>
                <span v-if="!n.enabled" class="badge">désactivé</span></div>
              <div class="s">{{ events(n) }} ·
                {{ n.all_monitors ? 'tous les moniteurs' : (n.monitors.length + ' moniteur(s)') }}
                <template v-if="n.last_sent"> · dernier envoi {{ ago(n.last_sent) }}</template></div>
              <div v-if="n.last_error" class="s" style="color:var(--down)">{{ n.last_error }}</div>
            </div>
            <div v-if="can('admin')" style="display:flex;gap:6px">
              <button class="btn sm" @click="edit(n)">✎ Modifier</button>
              <button class="btn sm danger" @click="remove(n)">Supprimer</button>
            </div>
          </div>
        </div>
      </div>

      <form v-if="f" class="card card-pad form" @submit.prevent="save">
        <h2>{{ f.id ? 'Modifier le canal' : 'Nouveau canal' }}</h2>
        <div class="form-grid">
          <label class="field"><span>Nom</span><input type="text" v-model="f.name" placeholder="ex. Téléphone" required></label>
          <label class="field"><span>Service</span>
            <select v-model="f.type" @change="typeChanged"><option value="ntfy">ntfy</option><option value="pushover">Pushover</option></select></label>
        </div>

        <template v-if="f.type === 'ntfy'">
          <div class="form-grid">
            <label class="field"><span>Serveur</span><input type="text" class="mono" v-model="f.config.server" placeholder="https://ntfy.sh" required></label>
            <label class="field"><span>Sujet (topic)</span><input type="text" class="mono" v-model="f.config.topic" required>
              <span class="hint">Sur ntfy.sh, choisissez un nom difficile à deviner : le sujet sert de mot de passe.</span></label>
          </div>
          <div class="form-grid">
            <label class="field"><span>Jeton d'accès (facultatif)</span>
              <input type="password" class="mono" v-model="f.config.token" autocomplete="off" :placeholder="secretHint('token') || 'tk_…'"></label>
            <label class="field"><span>Utilisateur (facultatif)</span><input type="text" v-model="f.config.username" autocomplete="off"></label>
            <label class="field"><span>Mot de passe</span>
              <input type="password" v-model="f.config.password" autocomplete="new-password" :placeholder="secretHint('password')"></label>
          </div>
        </template>
        <template v-else>
          <div class="form-grid">
            <label class="field"><span>Clé utilisateur</span><input type="text" class="mono" v-model="f.config.user_key" maxlength="30" required></label>
            <label class="field"><span>Jeton d'application</span>
              <input type="password" class="mono" v-model="f.config.token" maxlength="30" autocomplete="off"
                     :placeholder="secretHint('token')" :required="!f.secrets_set.token">
              <span class="hint">Créez une application sur pushover.net/apps/build.</span></label>
            <label class="field"><span>Appareil (facultatif)</span><input type="text" v-model="f.config.device" placeholder="tous les appareils"></label>
            <label class="field"><span>Son (facultatif)</span><input type="text" v-model="f.config.sound" placeholder="pushover, siren…"></label>
          </div>
        </template>

        <fieldset>
          <legend>Événements</legend>
          <div class="form">
            <label class="check"><input type="checkbox" v-model="f.on_monitor"> Moniteur hors ligne / de nouveau en ligne</label>
            <label class="check"><input type="checkbox" v-model="f.on_wol"> Réveil Wake-on-LAN par le watchdog (et échec du réveil)</label>
            <label class="check"><input type="checkbox" v-model="f.on_new_device"> Nouvel appareil détecté sur le réseau</label>
            <label class="check"><input type="checkbox" v-model="f.all_monitors"> Pour tous les moniteurs
              <span class="muted small">(sinon, à cocher dans chaque moniteur)</span></label>
            <label class="check"><input type="checkbox" v-model="f.enabled"> Canal actif</label>
          </div>
        </fieldset>

        <div v-if="error" class="error-box">{{ error }}</div>
        <div class="form-foot">
          <button type="button" class="btn" @click="f = null">Annuler</button>
          <button type="button" class="btn" @click="test" :disabled="testing">{{ testing ? 'Envoi…' : 'Envoyer un test' }}</button>
          <button class="btn primary" :disabled="busy">Enregistrer</button>
        </div>
      </form>
    </div>
  </div>`,
};
