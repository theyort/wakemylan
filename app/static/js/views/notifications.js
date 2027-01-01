import { api, can, ago, toast } from '../store.js';
import { t, tn } from '../i18n.js';
import ScheduleEditor, { scheduleLabel } from '../components/schedule-editor.js';
import { UI_COMPONENTS, UI_ICONS } from '../ui.js';

// services classés par catégorie (même ordre dans le choix du service et dans la liste des canaux)
const CATEGORIES = [
  ['push', 'Applications de notification', ['ntfy', 'pushover', 'gotify']],
  ['chat', 'Messageries', ['telegram', 'discord', 'whatsapp', 'signal']],
  ['integration', 'Intégrations', ['webhook']],
];
const CAT_ICON = { push: UI_ICONS.bell, chat: UI_ICONS.chat, integration: UI_ICONS.link };
const catOf = type => (CATEGORIES.find(c => c[2].includes(type)) || CATEGORIES[2])[0];
// état d'un canal : désactivé, en erreur (dernier envoi échoué) ou opérationnel
const stateKey = n => (!n.enabled ? 'off' : n.last_error ? 'error' : 'ok');
const LABELS = { ntfy: 'ntfy', pushover: 'Pushover', gotify: 'Gotify', telegram: 'Telegram', discord: 'Discord',
                 whatsapp: 'WhatsApp', signal: 'Signal', webhook: 'Webhook' };
const DEFAULTS = {
  ntfy: { server: 'https://ntfy.sh', topic: '', token: '', username: '', password: '' },
  pushover: { user_key: '', token: '', device: '', sound: '', priority: '', ttl: '', title: '' },
  gotify: { server: '', token: '' },
  telegram: { bot_token: '', chat_id: '', thread_id: '' },
  discord: { webhook_url: '', username: '' },
  whatsapp: { phone: '', apikey: '' },
  signal: { server: '', number: '', recipients: '' },
  webhook: { url: '', header_name: '', header_value: '' },
};
const blank = (type = 'ntfy') => ({
  id: null, name: '', type, config: { ...DEFAULTS[type] }, enabled: true, all_monitors: true,
  on_monitor: true, on_wol: true, on_new_device: false, schedule: null, secrets_set: {},
});
export default {
  components: { ...UI_COMPONENTS, ScheduleEditor },
  data: () => ({ list: [], f: null, opened: 0, error: '', busy: false, testing: false, CATEGORIES, LABELS, q: '', filter: 'all' }),
  created() { this.load(); },
  computed: {
    // canaux regroupés par catégorie de service (catégories vides masquées)
    groups() {
      const q = this.q.trim().toLowerCase();
      const keep = n => (this.filter === 'all' || (this.filter === 'sched' ? !!n.schedule : stateKey(n) === this.filter))
        && (!q || [n.name, LABELS[n.type], n.type, n.last_error].some(v => v && v.toLowerCase().includes(q)));
      return CATEGORIES.map(([key, label, types]) => ({ key, label, items: this.list.filter(n => types.includes(n.type) && keep(n)) }))
        .filter(g => g.items.length);
    },
    tiles() {
      const n = k => this.list.filter(x => stateKey(x) === k).length, a = this.list.length;
      const sent = this.list.filter(x => x.last_sent && Date.now() / 1000 - x.last_sent < 86400).length;
      return [
        { k: 'all', label: 'Canaux', n: a, cls: '', sub: sent ? t('{0} utilisé(s) sur 24 h', sent) : '' },
        { k: 'ok', label: 'Opérationnels', n: n('ok'), cls: 'up', bar: a ? Math.round(100 * n('ok') / a) : 0 },
        { k: 'error', label: 'En erreur', n: n('error'), cls: n('error') ? 'down' : '' },
        { k: 'sched', label: 'Avec horaires', n: this.list.filter(x => x.schedule).length, cls: 'info' },
        { k: 'off', label: 'Désactivés', n: n('off'), cls: 'muted' },
      ];
    },
  },
  methods: {
    ago, can, scheduleLabel, stateKey,
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    icon(n) { return CAT_ICON[catOf(n.type)]; },
    stCls(n) { return { ok: 'up', error: 'down', off: '' }[stateKey(n)]; },
    // service choisi par l'utilisateur (et non à l'ouverture d'un autre canal) : configuration par défaut
    setType(t) {
      if (this.f.type === t) return;
      this.f.type = t; this.f.config = { ...DEFAULTS[t] }; this.f.secrets_set = {}; this.error = '';
    },
    async load() { this.list = await api('/notifiers'); },
    edit(n) {
      this.error = ''; this.opened++;            // nouvelle grille horaire à chaque ouverture
      if (!n) { this.f = blank(); return; }
      const { secrets_set, ...config } = n.config;
      if (config.ttl) config.ttl = Number(config.ttl);
      this.f = { ...n, enabled: !!n.enabled, all_monitors: !!n.all_monitors, on_monitor: !!n.on_monitor,
                 on_wol: !!n.on_wol, on_new_device: !!n.on_new_device, config: { ...DEFAULTS[n.type], ...config },
                 secrets_set: secrets_set || {} };
    },
    body() {
      const { id, name, type, config, enabled, all_monitors, on_monitor, on_wol, on_new_device, schedule } = this.f;
      return { id, name, type, config, enabled, all_monitors, on_monitor, on_wol, on_new_device, schedule };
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
      if (!confirm(tn`Supprimer le canal « ${n.name} » ?`)) return;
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

    <kpi-bar v-if="list.length" :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div class="grid" :class="f ? ['two-col', 'notif-split'] : []">
      <div class="card list-card">
        <div v-if="list.length" class="toolbar"><input type="search" v-model="q" placeholder="Rechercher…"></div>
        <div v-if="list.length && !groups.length" class="empty">Aucun canal ne correspond.</div>
        <div v-if="!list.length" class="empty">Aucun canal de notification.<br>
          Ajoutez une application de notification (ntfy, Pushover, Gotify), une messagerie (Telegram, Discord,
          WhatsApp, Signal) ou un webhook pour être prévenu des pannes.</div>
        <div v-for="g in groups" :key="g.key" class="mon-list">
          <div class="notif-cat">{{ g.label }}</div>
          <div v-for="n in g.items" :key="n.id" class="mon-row nrow" :class="{ off: !n.enabled, selected: f && f.id === n.id }">
            <state-icon sm :path="icon(n)" :cls="stCls(n)"></state-icon>
            <div class="info">
              <div class="t">{{ n.name }} <span class="badge" v-text="LABELS[n.type] || n.type"></span>
                <span v-if="!n.enabled" class="badge">désactivé</span></div>
              <div v-if="n.config" class="s">{{ events(n) }} ·
                {{ n.all_monitors ? 'tous les moniteurs' : ((n.monitors?.length || 0) + ' moniteur(s)') }} ·
                <span :class="{ 'sched-badge': n.schedule }">🕒 {{ scheduleLabel(n.schedule) }}</span>
                <template v-if="n.last_sent"> · dernier envoi {{ ago(n.last_sent) }}</template></div>
              <div v-if="n.last_error" class="s" style="color:var(--down)">{{ n.last_error }}</div>
            </div>
            <div v-if="can('admin')" class="row-acts">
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
        </div>
        <div class="field"><span>Service</span>
          <div class="notif-types">
            <div v-for="[key, label, types] in CATEGORIES" :key="key" class="notif-type-cat">
              <span class="muted small">{{ label }}</span>
              <div class="chips">
                <button v-for="t in types" :key="t" type="button" class="chip" :class="{ active: f.type === t }"
                        @click="setType(t)" v-text="LABELS[t]"></button>
              </div>
            </div>
          </div>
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
        <template v-else-if="f.type === 'pushover'">
          <div class="form-grid">
            <label class="field"><span>Clé utilisateur</span><input type="text" class="mono" v-model="f.config.user_key" maxlength="30" required></label>
            <label class="field"><span>Jeton d'application</span>
              <input type="password" class="mono" v-model="f.config.token" maxlength="30" autocomplete="off"
                     :placeholder="secretHint('token')" :required="!f.secrets_set.token">
              <span class="hint">Créez une application sur pushover.net/apps/build.</span></label>
            <label class="field"><span>Appareil (facultatif)</span><input type="text" v-model="f.config.device" placeholder="tous les appareils"></label>
            <label class="field"><span>Son (facultatif)</span><input type="text" v-model="f.config.sound" placeholder="pushover, siren…"></label>
            <label class="field"><span>Priorité</span>
              <select v-model="f.config.priority">
                <option value="">Automatique : haute pour une panne, normale sinon</option>
                <option value="lowest">La plus basse : sans notification</option>
                <option value="low">Basse : sans son ni vibration</option>
                <option value="normal">Normale</option>
                <option value="high">Haute : même pendant les heures calmes</option>
                <option value="emergency">Urgence : répétée jusqu'à l'acquittement</option>
              </select>
              <span class="hint">Urgence : répétée chaque minute, 50 fois au plus, et seulement pour une panne ou un réveil sans effet.
                Les autres messages gardent la priorité automatique.</span></label>
            <label class="field"><span>Durée de vie, TTL (facultatif)</span>
              <duration-input v-model="f.config.ttl" :min="1" :max="31536000" :optional="$t('illimitée')"></duration-input>
              <span class="hint">Passé ce délai, Pushover efface le message de vos appareils. Sans effet sur une urgence.</span></label>
          </div>
          <label class="field"><span>Titre du message (facultatif)</span>
            <input type="text" v-model="f.config.title" maxlength="250" placeholder="titre automatique">
            <span class="hint">Vide : WakeMyLAN écrit le titre, par exemple « NAS est hors ligne ». Si vous en choisissez un,
              le titre automatique passe en première ligne du message.</span></label>
        </template>
        <template v-else-if="f.type === 'gotify'">
          <div class="form-grid">
            <label class="field"><span>Serveur</span><input type="text" class="mono" v-model="f.config.server" placeholder="https://gotify.example.com" required></label>
            <label class="field"><span>Jeton d'application</span>
              <input type="password" class="mono" v-model="f.config.token" autocomplete="off"
                     :placeholder="secretHint('token')" :required="!f.secrets_set.token">
              <span class="hint">Dans Gotify : Apps → Create application, puis copiez le jeton.</span></label>
          </div>
        </template>
        <template v-else-if="f.type === 'telegram'">
          <div class="form-grid">
            <label class="field"><span>Jeton du bot</span>
              <input type="password" class="mono" v-model="f.config.bot_token" autocomplete="off"
                     :placeholder="secretHint('bot_token') || '123456789:AA…'" :required="!f.secrets_set.bot_token">
              <span class="hint">Créez un bot avec @BotFather dans Telegram.</span></label>
            <label class="field"><span>Identifiant de la discussion</span>
              <input type="text" class="mono" v-model="f.config.chat_id" placeholder="123456789 ou -100… ou @canal" required>
              <span class="hint">Envoyez un message à votre bot, puis ouvrez https://api.telegram.org/bot&lt;jeton&gt;/getUpdates :
                c'est le champ « chat » → « id ». Un groupe commence par « - ».</span></label>
            <label class="field"><span>Sujet (facultatif)</span><input type="text" class="mono" v-model="f.config.thread_id" inputmode="numeric">
              <span class="hint">Pour un groupe organisé en sujets : identifiant du sujet.</span></label>
          </div>
        </template>
        <template v-else-if="f.type === 'discord'">
          <div class="form-grid">
            <label class="field"><span>Adresse du webhook</span>
              <input type="password" class="mono" v-model="f.config.webhook_url" autocomplete="off"
                     :placeholder="secretHint('webhook_url') || 'https://discord.com/api/webhooks/…'" :required="!f.secrets_set.webhook_url">
              <span class="hint">Paramètres du salon → Intégrations → Webhooks → Nouveau webhook → Copier l'URL.</span></label>
            <label class="field"><span>Nom affiché (facultatif)</span><input type="text" v-model="f.config.username" placeholder="WakeMyLAN" maxlength="80"></label>
          </div>
        </template>
        <template v-else-if="f.type === 'whatsapp'">
          <div class="form-grid">
            <label class="field"><span>Votre numéro WhatsApp</span>
              <input type="tel" class="mono" v-model="f.config.phone" placeholder="+33612345678" required></label>
            <label class="field"><span>Clé API CallMeBot</span>
              <input type="password" class="mono" v-model="f.config.apikey" autocomplete="off"
                     :placeholder="secretHint('apikey')" :required="!f.secrets_set.apikey"></label>
          </div>
          <p class="hint">Envoi par le service gratuit CallMeBot, uniquement vers votre propre numéro : suivez les instructions
            « WhatsApp » sur callmebot.com pour obtenir votre clé API.</p>
        </template>
        <template v-else-if="f.type === 'signal'">
          <div class="form-grid">
            <label class="field"><span>Serveur signal-cli-rest-api</span>
              <input type="text" class="mono" v-model="f.config.server" placeholder="http://192.168.1.10:8080" required></label>
            <label class="field"><span>Numéro d'envoi</span>
              <input type="tel" class="mono" v-model="f.config.number" placeholder="+33612345678" required>
              <span class="hint">Numéro enregistré ou relié dans signal-cli.</span></label>
            <label class="field"><span>Destinataires</span>
              <input type="text" class="mono" v-model="f.config.recipients" placeholder="+33698765432, group.…" required>
              <span class="hint">Numéros ou groupes, séparés par des virgules.</span></label>
          </div>
          <p class="hint">Signal n'a pas d'API publique : installez le conteneur bbernhard/signal-cli-rest-api et reliez-le à un
            numéro Signal (de préférence un numéro dédié).</p>
        </template>
        <template v-else-if="f.type === 'webhook'">
          <div class="form-grid">
            <label class="field"><span>Adresse (URL)</span>
              <input type="text" class="mono" v-model="f.config.url" placeholder="https://exemple.fr/hooks/wakemylan" required></label>
            <label class="field"><span>En-tête HTTP (facultatif)</span>
              <input type="text" class="mono" v-model="f.config.header_name" placeholder="Authorization" autocomplete="off"></label>
            <label class="field"><span>Valeur de l'en-tête</span>
              <input type="password" class="mono" v-model="f.config.header_value" autocomplete="off"
                     :placeholder="secretHint('header_value') || 'Bearer …'"></label>
          </div>
          <p class="hint">Requête POST en JSON : app, event, title, message, priority, link, ts et text
            (compris tel quel par Slack, Mattermost, Rocket.Chat…).</p>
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

        <fieldset>
          <legend>Plages horaires d'envoi</legend>
          <schedule-editor :key="opened" v-model="f.schedule"></schedule-editor>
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
