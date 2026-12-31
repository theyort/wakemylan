import { api, store, can, ROLES, toast, duration, ago } from '../store.js';
import { LANGS, currentLang, rememberLang } from '../i18n.js';
import { UI_COMPONENTS, uiPrefs, getTheme, setTheme, downloadBlob } from '../ui.js';
import { t, tn, own } from '../i18n.js';

// onglets réservés à l’administrateur ; les autres rôles ne voient que les options d’affichage et leur compte
const TABS = [
  { k: 'general', label: 'Général', icon: 'M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1M15 4v4M9 10v4M17 16v4' },
  { k: 'network', label: 'Réseau', icon: 'M9 3h6v4H9zM12 7v5M5 17v-5h14v5M3 17h4v4H3zM10 17h4v4h-4zM17 17h4v4h-4z' },
  { k: 'integrations', label: 'Intégrations', icon: 'M9 2v5M15 2v5M6 7h12v4a6 6 0 0 1-12 0zM12 17v5' },
  { k: 'security', label: 'Sécurité', icon: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z' },
  { k: 'backup', label: 'Sauvegarde', icon: 'M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3' },
  { k: 'display', label: "Options d'affichage", icon: 'M3 4h18v12H3zM8 20h8M12 16v4' },
  { k: 'account', label: 'Mon compte', icon: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0' },
];
// pictogrammes des intégrations (tuiles et en-têtes de carte)
const INT_ICONS = {
  mqtt: 'M3 11l9-7 9 7M5 9.5V20h14V9.5M10 20v-5h4v5',
  influx: 'M4 19h16M7 16V9M12 16V5M17 16v-4',
  syslog: 'M5 4h14v16H5zM8 8h8M8 12h8M8 16h5',
  omada: 'M5 12.5a10 10 0 0 1 14 0M8 15.5a5.5 5.5 0 0 1 8 0M12 19h.01',
  opnsense: 'M3 5h18v14H3zM3 10h18M3 14h18M9 5v5M15 10v4M9 14v5',
};
const USER_TABS = ['display', 'account'];

export default {
  components: UI_COMPONENTS,
  data: () => ({ omada: null, opnsense: null, opnTesting: false, opnResult: null, theme: getTheme(), s: null, saved: '', tabSel: '', interfaces: [], sys: null, error: '', secrets: {}, influx: null, testing: false, testResult: null, mqtt: null, mqttTesting: false, mqttResult: null, syslog: null, syslogTesting: false, syslogResult: null, omadaTesting: false, omadaResult: null, pw: { current: '', new: '', confirm: '' }, pwError: '',
                 mfa: null, mfaWizard: false, mfaAction: null, mfaForm: { password: '', code: '' }, mfaError: '', newCodes: [],
                 backups: [], copy: null, copyTesting: false, copyResult: null, withSecrets: false, importResult: null, importError: '', importing: false }),
  async created() {
    this.loadMfa();
    if (!can('admin')) return;
    // intervalle créé avant le chargement : beforeUnmount le supprime même si l'on quitte la page avant la fin
    this.timer = setInterval(async () => {
      if (document.hidden) return;                // onglet caché : rien à rafraîchir
      [this.influx, this.mqtt, this.syslog, this.omada, this.opnsense] = await Promise.all([
        api('/settings/influx/status').catch(() => this.influx),
        api('/settings/mqtt/status').catch(() => this.mqtt),
        api('/settings/syslog/status').catch(() => this.syslog),
        api('/settings/omada/status').catch(() => this.omada),
        api('/settings/opnsense/status').catch(() => this.opnsense)]);
      this.loadCopy();
    }, 10000);
    try { await this.load(); } catch (e) { this.error = e.message; }
  },
  mounted() { window.addEventListener('beforeunload', this.onUnload); this.showTab(); this.$watch(() => this.tab, this.showTab); },
  beforeUnmount() { clearInterval(this.timer); window.removeEventListener('beforeunload', this.onUnload); },
  beforeRouteLeave() {
    if (this.dirty && !confirm('Des paramètres ne sont pas enregistrés. Quitter quand même ?')) return false;
  },
  computed: {
    // onglet gardé dans la page : changer l'adresse recréerait la vue et perdrait les modifications en cours
    visibleTabs() { return can('admin') ? TABS : TABS.filter(x => USER_TABS.includes(x.k)); },
    tab() {
      const t = this.tabSel || this.$route.query.tab;
      if (!can('admin')) return USER_TABS.includes(t) ? t : 'account';
      return TABS.some(x => x.k === t) ? t : 'general';
    },
    // modifications en cours, tous onglets confondus
    dirty() { return !!this.s && JSON.stringify(this.s) !== this.saved; },
    // informations système en tuiles (onglet Général)
    sysTiles() {
      const sc = this.sys?.scan || {}, i = sc.interface;
      return [
        { k: 'version', static: true, text: true, label: 'Version', n: this.sys?.version || '—', cls: 'muted',
          sub: this.sys ? t('démarré depuis {0}', duration(this.sys.uptime)) : '' },
        { k: 'iface', static: true, text: true, label: 'Interface surveillée', n: i ? i.name : '—', cls: i ? 'up' : 'down',
          sub: i ? i.ip + ' · ' + i.network : '' },
        { k: 'gw', static: true, text: true, label: 'Passerelle', n: i?.gateway || '—', cls: 'muted' },
        { k: 'arp', static: true, text: true, label: 'Écoute ARP', n: sc.listening ? 'active' : 'inactive', cls: sc.listening ? 'up' : 'down',
          sub: t('{0} paquets reçus', sc.arp_packets ?? 0) },
        { k: 'scan', static: true, text: true, label: 'Dernier scan', n: sc.last_scan ? ago(sc.last_scan) : '—',
          cls: sc.error ? 'down' : 'muted', sub: sc.error || '' },
      ];
    },
    intTiles() {
      return [['mqtt', 'Home Assistant'], ['influx', 'InfluxDB'], ['syslog', 'Syslog / SIEM'], ['opnsense', 'OPNsense'], ['omada', 'Contrôleur Omada']].map(([k, label]) => {
        const st = this.intState(k);
        return { k, label, n: st.label, text: true, cls: st.cls || 'muted', sub: st.sub, title: k === 'omada' ? 'Onglet Réseau' : '' };
      });
    },
    usbMounted() { return (this.copy?.volumes || []).filter(v => v.mounted); },
    usbWaiting() { return (this.copy?.volumes || []).filter(v => !v.mounted); },
  },
  methods: {
    duration, ago, can,
    // état d'une intégration : libellé, couleur, détail
    intState(k) {
      const s = this.s || {};
      if (k === 'omada') {
        if (!s.omada_url) return { label: 'non configuré', cls: '', badge: '' };
        if (!this.omada?.configured) return { label: 'à enregistrer', cls: 'pending', badge: 'pending' };
        return this.omada.last_error ? { label: 'en erreur', cls: 'down', badge: 'down', sub: this.omada.last_error }
                                     : { label: 'configuré', cls: 'up', badge: 'up', sub: s.omada_import ? 'clients importés' : '' };
      }
      if (k === 'opnsense') {
        if (!s.opnsense_url) return { label: 'non configuré', cls: '', badge: '' };
        if (!this.opnsense?.configured) return { label: 'à enregistrer', cls: 'pending', badge: 'pending' };
        if (this.opnsense.last_error) return { label: 'en erreur', cls: 'down', badge: 'down', sub: this.opnsense.last_error };
        return this.opnsense.last_ok ? { label: 'fonctionne', cls: 'up', badge: 'up', sub: t('dernière lecture {0}', ago(this.opnsense.last_ok)) }
                                     : { label: 'configuré', cls: 'up', badge: 'up', sub: 'aucun moniteur' };
      }
      const st = this[k];
      if (!s[k + '_enabled']) return { label: 'désactivé', cls: '', badge: '' };
      if (!st?.enabled) return { label: 'à enregistrer', cls: 'pending', badge: 'pending' };
      if (k === 'mqtt') return st.connected ? { label: 'connecté', cls: 'up', badge: 'up', sub: t('{0} entités publiées', st.entities) }
                                            : { label: 'déconnecté', cls: 'down', badge: 'down', sub: st.last_error || '' };
      if (st.last_error) return { label: 'en erreur', cls: 'down', badge: 'down', sub: st.last_error };
      if (st.last_ok) return { label: 'fonctionne', cls: 'up', badge: 'up', sub: t('dernier envoi {0}', ago(st.last_ok)) };
      return { label: 'en attente', cls: 'pending', badge: 'pending' };
    },
    pickInt(k) {
      if (k === 'omada') { this.setTab('network'); return; }
      this.$refs[k]?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    },
    pickTheme(k) { setTheme(k); this.theme = k; },
    setTab(k) { this.tabSel = k; window.scrollTo(0, 0); },
    // menu horizontal (mobile) : l'onglet actif reste visible
    showTab() { this.$nextTick(() => this.$el.querySelector?.('.set-nav button.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })); },
    onUnload(e) { if (this.dirty) e.preventDefault(); },
    revert() { this.s = JSON.parse(this.saved); this.error = ''; },
    async load() {
      const r = await api('/settings');
      this.s = r.values; this.saved = JSON.stringify(r.values); this.interfaces = r.interfaces; this.secrets = r.secrets_set; this.influx = r.influx; this.mqtt = r.mqtt; this.syslog = r.syslog;
      this.sys = await api('/system');
      this.omada = await api('/settings/omada/status').catch(() => null);
      this.opnsense = await api('/settings/opnsense/status').catch(() => null);
      this.backups = (await api('/backup/list')).backups;
      await this.loadCopy();
    },
    // copie des sauvegardes hors de la carte SD
    async loadCopy() { this.copy = await api('/backup/copy').catch(() => this.copy); },
    async testCopy() {
      this.copyTesting = true; this.copyResult = null;
      try {
        const r = await api('/backup/copy/test', { method: 'POST', body: this.s });
        this.copyResult = { ok: true, text: `Écriture réussie dans ${r.target} (${r.ms} ms).` };
      } catch (e) { this.copyResult = { ok: false, text: e.message }; }
      this.copyTesting = false;
    },
    async runCopy() {
      try {
        await api('/backup/copy/run', { method: 'POST' });
        toast('Copie des sauvegardes lancée');
        setTimeout(() => this.loadCopy(), 2500);
      } catch (e) { toast(e.message, 'down'); }
    },
    // téléchargement d'un fichier servi par l'API (la session est dans le cookie)
    async download(path) {
      try {
        const res = await fetch('/api' + path, { credentials: 'same-origin' });
        if (!res.ok) throw new Error(`Erreur ${res.status}`);
        const name = (res.headers.get('Content-Disposition') || '').match(/filename="?([^";]+)"?/)?.[1] || 'sauvegarde';
        downloadBlob(await res.blob(), name);
      } catch (e) { toast('Téléchargement impossible : ' + e.message, 'down'); }
    },
    async importFile(ev) {
      const file = ev.target.files[0];
      ev.target.value = '';
      if (!file) return;
      this.importError = ''; this.importResult = null;
      let data;
      try { data = JSON.parse(await file.text()); } catch (e) { this.importError = "Ce fichier n'est pas un JSON valide"; return; }
      if (!confirm(tn`Importer « ${file.name} » ? Les éléments existants (même nom / même MAC) seront mis à jour, rien ne sera supprimé.`)) return;
      this.importing = true;
      try {
        const r = await api('/backup/import', { method: 'POST', body: data });
        this.importResult = r.stats;
        toast('Configuration importée', 'up');
        await this.load();
      } catch (e) { this.importError = e.message; }
      this.importing = false;
    },
    size(n) { return n > 1e6 ? (n / 1e6).toFixed(1) + ' Mo' : Math.round(n / 1e3) + ' ko'; },
    async save() {
      this.error = '';
      try {
        // seulement ce qui a changé ici : un réglage modifié entre-temps ailleurs (autre onglet, autre administrateur,
        // purge des MAC aléatoires de la page Réseau) n'est pas remis à son ancienne valeur
        const old = JSON.parse(this.saved), same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
        await api('/settings', { method: 'PUT', body: Object.fromEntries(Object.entries(this.s).filter(([k, v]) => !same(v, old[k]))) });
        await this.load();
        toast('Paramètres enregistrés', 'up');
      } catch (e) { this.error = e.message; }
    },
    async testInflux() {
      this.testing = true; this.testResult = null;
      try {
        const r = await api('/settings/influx/test', { method: 'POST', body: this.s });
        this.testResult = { ok: true, text: `Connexion réussie : ${r.points} points écrits en ${r.ms} ms.` };
      } catch (e) { this.testResult = { ok: false, text: e.message }; }
      this.testing = false;
    },
    async testSyslog() {
      this.syslogTesting = true; this.syslogResult = null;
      try {
        await api('/settings/syslog/test', { method: 'POST', body: this.s });
        this.syslogResult = { ok: true, text: 'Message de test envoyé : vérifiez sa réception sur le serveur.' };
      } catch (e) { this.syslogResult = { ok: false, text: e.message }; }
      this.syslogTesting = false;
    },
    async testOpnsense() {
      this.opnTesting = true; this.opnResult = null;
      try {
        const r = await api('/settings/opnsense/test', { method: 'POST', body: this.s });
        const parts = [t('Connexion réussie en {0} ms : {1} services ({2} en cours d’exécution), {3} passerelle(s).', [r.ms, r.services, r.running, r.gateways])];
        if (r.peers) parts.push(t('{0} pair(s) WireGuard.', r.peers));
        if (r.version) parts.push(r.pending === null ? r.version + '.' : t(r.pending ? '{0} : mise à jour disponible.' : '{0} : à jour.', r.version));
        if (r.missing?.length) parts.push(t('Droits facultatifs absents : {0}.', r.missing.join(', ')));
        this.opnResult = { ok: true, text: own(parts.join(' ')) };
      } catch (e) { this.opnResult = { ok: false, text: e.message }; }
      this.opnTesting = false;
    },
    async testOmada() {
      this.omadaTesting = true; this.omadaResult = null;
      try {
        const r = await api('/settings/omada/test', { method: 'POST', body: this.s });
        const parts = [t('Connexion réussie en {0} ms : {1} clients lus (API {2}), dont {3} connectés.', [r.ms, r.clients, r.api, r.online]),
          r.devices === null ? t('Équipements (bornes, switchs) non lus : vérifiez le droit de l’application sur les équipements du site.')
                             : t('{0} équipement(s), dont {1} connecté(s).', [r.devices, r.devices_online])];
        this.omadaResult = { ok: true, text: own(parts.join(' ')) };
      } catch (e) { this.omadaResult = { ok: false, text: e.message }; }
      this.omadaTesting = false;
    },
    async testMqtt() {
      this.mqttTesting = true; this.mqttResult = null;
      try {
        const r = await api('/settings/mqtt/test', { method: 'POST', body: this.s });
        this.mqttResult = { ok: true, text: `Connexion réussie en ${r.ms} ms.` };
      } catch (e) { this.mqttResult = { ok: false, text: e.message }; }
      this.mqttTesting = false;
    },
    async clearSecret(k) {
      if (!confirm('Effacer la valeur enregistrée ?')) return;
      await api('/settings', { method: 'PUT', body: { [k]: null } });
      const edits = this.dirty ? JSON.parse(JSON.stringify(this.s)) : null;
      await this.load();
      if (edits) this.s = { ...edits, [k]: '' };     // garde les autres modifications en cours
    },
    async changeLang(l) {
      try {
        await api('/auth/lang', { method: 'PUT', body: { lang: l } });
        rememberLang(l); location.reload();
      } catch (e) { toast(e.message, 'down'); }
    },
    async loadMfa() { this.mfa = await api('/auth/mfa').catch(() => null); },
    mfaRoles() { return (this.s?.mfa_required_roles || '').split(',').filter(Boolean); },
    toggleMfaRole(r) {
      const set = new Set(this.mfaRoles());
      set.has(r) ? set.delete(r) : set.add(r);
      this.s.mfa_required_roles = Object.keys(ROLES).filter(x => set.has(x)).join(',');
    },
    async mfaSubmit() {
      this.mfaError = '';
      try {
        if (this.mfaAction === 'disable') {
          await api('/auth/mfa/disable', { method: 'POST', body: this.mfaForm });
          toast('Vérification en deux étapes désactivée', 'up');
        } else {
          this.newCodes = (await api('/auth/mfa/recovery', { method: 'POST', body: { code: this.mfaForm.code } })).recovery_codes;
        }
        this.mfaAction = this.mfaAction === 'recovery' ? 'shown' : null;
        this.mfaForm = { password: '', code: '' };
        await this.loadMfa();
      } catch (e) { this.mfaError = e.message; }
    },
    async mfaDone() { this.mfaWizard = false; await this.loadMfa(); toast('Vérification en deux étapes activée', 'up'); },
    async resolve() { await api('/devices/resolve', { method: 'POST' }); toast('Résolution des noms relancée'); },
    async changePw() {
      this.pwError = '';
      if (this.pw.new !== this.pw.confirm) { this.pwError = 'Les mots de passe ne correspondent pas'; return; }
      try {
        await api('/auth/password', { method: 'POST', body: { current: this.pw.current, new: this.pw.new } });
        this.pw = { current: '', new: '', confirm: '' };
        toast('Mot de passe modifié', 'up');
      } catch (e) { this.pwError = e.message; }
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>{{ can('admin') ? 'Paramètres' : 'Mon compte' }}</h1></div>
  <div class="set-layout">
    <nav class="set-nav" aria-label="Sections">
      <button v-for="t in visibleTabs" :key="t.k" type="button" :class="{ active: tab === t.k }" :aria-current="tab === t.k ? 'page' : null"
              @click="setTab(t.k)"><svg viewBox="0 0 24 24" class="sec-ic"><path :d="t.icon"></path></svg>{{ t.label }}</button>
    </nav>
  <div class="set-main form">

    <form v-if="s && tab !== 'account' && tab !== 'display'" class="form" @submit.prevent="save">
      <template v-if="tab === 'general'">
        <kpi-bar v-if="sys" :tiles="sysTiles"></kpi-bar>
        <section class="card set-card"><div class="card-head"><h2>Notifications</h2></div><div class="card-pad form">
          <label class="field"><span>Adresse publique de l'interface (facultatif)</span>
            <input type="text" class="mono" v-model="s.public_url" :placeholder="'http://' + (sys?.scan?.interface?.ip || '192.168.1.10') + ':8088'">
            <span class="hint">Sert à mettre un lien cliquable dans les notifications.</span></label>
          <label class="field" style="margin-top:12px"><span>Langue des notifications</span>
            <select v-model="s.notify_lang"><option v-for="(name, code) in LANGS" :key="code" :value="code">{{ name }}</option></select>
            <span class="hint">Sert aussi aux noms des entités Home Assistant.</span></label>
          <p class="muted small" style="margin:12px 0 0">Les canaux d'envoi (ntfy, Telegram, Discord…) se règlent dans le menu
            <router-link to="/notifications">Notifications</router-link>.</p>
        </div></section>
        <section class="card set-card"><div class="card-head"><h2>Conservation des données</h2></div><div class="card-pad form">
          <div class="form-grid">
            <label class="field"><span>Historique des moniteurs (jours)</span><input type="number" v-model.number="s.heartbeat_retention_days" min="1" required></label>
            <label class="field"><span>Événements réseau et WoL (jours)</span><input type="number" v-model.number="s.event_retention_days" min="1" required></label>
          </div>
        </div></section>
      </template>

      <template v-else-if="tab === 'network'">
        <section class="card set-card"><div class="card-head"><h2>Découverte du réseau</h2></div><div class="card-pad form">
          <div class="form-grid">
            <label class="field"><span>Interface réseau</span>
              <select v-model="s.interface">
                <option value="">Automatique (route par défaut)</option>
                <option v-for="i in interfaces" :key="i.name" :value="i.name" :disabled="!i.up">{{ i.name }} — {{ i.ip || 'pas d\\'adresse' }}</option>
              </select></label>
            <label class="field"><span>Intervalle entre deux scans</span>
              <duration-input v-model="s.scan_interval" :min="30" :max="86400"></duration-input>
              <span class="hint">Scan ARP actif de tout le sous-réseau.</span></label>
            <label class="field"><span>Hors ligne après</span>
              <duration-input v-model="s.offline_after" :min="60" :max="2592000"></duration-input>
              <span class="hint">Au moins 2 à 3 intervalles de scan, pour ne pas compter comme hors ligne un téléphone en veille. Un appareil n'est jamais hors ligne avant deux scans manqués.</span></label>
          </div>
          <div class="form" style="margin-top:14px">
            <label class="check"><input type="checkbox" v-model="s.passive_listen"> Écoute passive du trafic ARP (détection instantanée entre deux scans)</label>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
              <label class="check"><input type="checkbox" v-model="s.resolve_hostnames"> Résoudre les noms d'hôtes (DNS inverse)</label>
              <button type="button" class="btn sm" @click="resolve">Relancer la résolution des noms</button></div>
          </div>
        </div></section>
        <section class="card set-card"><div class="card-head">
          <state-icon sm :path="INT_ICONS.omada" :cls="intState('omada').cls"></state-icon><h2>Contrôleur Omada</h2>
          <span class="badge" :class="intState('omada').badge">{{ intState('omada').label }}</span></div><div class="card-pad form">
          <div class="form">
            <p class="hint" style="margin:0">Pour les moniteurs « Présence Wi-Fi (Omada) » et « Équipement Omada » (bornes, switchs, routeurs),
              et pour l'inventaire du réseau : l'état est lu sur le contrôleur TP-Link Omada, sans rien envoyer aux appareils. Dans le contrôleur : <b>Paramètres globaux → Plateforme
              d'intégration → Open API</b>, ajoutez une application en mode <b>Client</b> avec un accès en lecture au site, puis
              reportez ici son identifiant et son secret.</p>
            <div class="form-grid">
              <label class="field"><span>Adresse du contrôleur</span>
                <input type="text" class="mono" v-model.trim="s.omada_url" placeholder="https://192.168.1.2:8043"></label>
              <label class="field"><span>Site (facultatif)</span>
                <input type="text" v-model.trim="s.omada_site" placeholder="premier site si vide"></label>
              <label class="field"><span>Client ID</span>
                <input type="text" class="mono" v-model.trim="s.omada_client_id" autocomplete="off"></label>
              <label class="field"><span>Client Secret</span>
                <input type="password" v-model="s.omada_client_secret" autocomplete="new-password"
                  :placeholder="secrets.omada_client_secret ? '•••••••• (enregistré, laisser vide pour le garder)' : ''">
                <span class="hint" v-if="secrets.omada_client_secret"><a href="#" @click.prevent="clearSecret('omada_client_secret')" style="color:var(--down)">Effacer le secret enregistré</a></span></label>
            </div>
            <label class="check"><input type="checkbox" v-model="s.omada_verify_tls"> Vérifier le certificat TLS
              <span class="muted small">(à laisser décoché si le contrôleur utilise son certificat auto-signé)</span></label>
            <label class="check"><input type="checkbox" v-model="s.omada_import"> Ajouter les clients du contrôleur à la page Réseau
              <span class="muted small">(lecture chaque minute : y compris les appareils d'autres réseaux ou VLAN, invisibles au scan ARP)</span></label>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
              <button type="button" class="btn" @click="testOmada" :disabled="omadaTesting || !s.omada_url">{{ omadaTesting ? 'Test en cours…' : 'Tester la connexion' }}</button>
              <span v-if="omadaResult" :style="{ color: omadaResult.ok ? 'var(--up)' : 'var(--down)' }">{{ omadaResult.text }}</span>
            </div>
          </div>
        </div></section>
      </template>

      <template v-else-if="tab === 'integrations'">
        <kpi-bar :tiles="intTiles" @pick="pickInt"></kpi-bar>
        <section class="card set-card" ref="mqtt"><div class="card-head">
          <state-icon sm :path="INT_ICONS.mqtt" :cls="intState('mqtt').cls"></state-icon><h2>Home Assistant (MQTT)</h2>
          <span class="badge" :class="intState('mqtt').badge">{{ intState('mqtt').label }}</span>
          <label class="switch" :title="s.mqtt_enabled ? 'Désactiver' : 'Activer'"><input type="checkbox" v-model="s.mqtt_enabled" aria-label="Publier vers Home Assistant par MQTT (auto-découverte)"><i></i></label></div>
        <div class="card-pad form">
          <div class="form">
            <p class="muted small" style="margin:0">Publier vers Home Assistant par MQTT (auto-découverte).</p>
            <template v-if="s.mqtt_enabled">
              <div class="form-grid">
                <label class="field"><span>Broker MQTT</span>
                  <input type="text" v-model.trim="s.mqtt_host" placeholder="ex. 192.168.1.10" required></label>
                <label class="field"><span>Port</span><input type="number" v-model.number="s.mqtt_port" min="1" max="65535" required>
                  <span class="hint">1883 (8883 avec TLS).</span></label>
                <label class="field"><span>Utilisateur</span><input type="text" v-model.trim="s.mqtt_username" autocomplete="off" placeholder="facultatif"></label>
                <label class="field"><span>Mot de passe</span>
                  <input type="password" v-model="s.mqtt_password" autocomplete="new-password"
                    :placeholder="secrets.mqtt_password ? '•••••••• (enregistré, laisser vide pour le garder)' : 'facultatif'">
                  <span class="hint" v-if="secrets.mqtt_password"><a href="#" @click.prevent="clearSecret('mqtt_password')" style="color:var(--down)">Effacer le mot de passe enregistré</a></span></label>
                <label class="field"><span>Machines du réseau exposées</span>
                  <select v-model="s.mqtt_devices">
                    <option value="favorites">Favoris uniquement</option>
                    <option value="known">Appareils connus</option>
                    <option value="all">Tous les appareils</option>
                    <option value="none">Aucune</option>
                  </select>
                  <span class="hint">Pour chaque machine : présence, adresse IP, adresse MAC, fabricant, dernière et première connexion, « Nouveau » (non reconnu) et bouton « Réveiller ». Les moniteurs sont toujours exposés.</span></label>
                <label class="field"><span>Sujet de base</span><input type="text" class="mono" v-model.trim="s.mqtt_base_topic" required></label>
                <label class="field"><span>Préfixe de découverte</span><input type="text" class="mono" v-model.trim="s.mqtt_discovery_prefix" required>
                  <span class="hint">« homeassistant » sauf réglage particulier de Home Assistant.</span></label>
              </div>
              <label class="check"><input type="checkbox" v-model="s.mqtt_tls"> Connexion chiffrée (TLS)</label>
              <label class="check" v-if="s.mqtt_tls"><input type="checkbox" v-model="s.mqtt_tls_insecure"> Accepter un certificat auto-signé</label>
              <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn" @click="testMqtt" :disabled="mqttTesting || !s.mqtt_host">{{ mqttTesting ? 'Test en cours…' : 'Tester la connexion' }}</button>
                <span v-if="mqttResult" :style="{ color: mqttResult.ok ? 'var(--up)' : 'var(--down)' }">{{ mqttResult.text }}</span>
              </div>
              <div v-if="mqtt && mqtt.enabled" class="note">
                <b>État :</b>
                <template v-if="mqtt.connected"><span style="color:var(--up)"> connecté</span> · {{ mqtt.entities }} entités publiées · {{ mqtt.commands }} commande(s) reçue(s)</template>
                <template v-else><span style="color:var(--down)"> déconnecté</span><template v-if="mqtt.last_error"> — {{ mqtt.last_error }}</template></template>
              </div>
              <p class="muted small" style="margin:0">Dans Home Assistant, l'intégration MQTT doit être configurée avec le même broker :
                les entités apparaissent alors automatiquement (appareil « WakeMyLAN »). Elles sont nommées dans la langue des notifications.</p>
            </template>
          </div>
        </div></section>
        <section class="card set-card" ref="influx"><div class="card-head">
          <state-icon sm :path="INT_ICONS.influx" :cls="intState('influx').cls"></state-icon><h2>Export InfluxDB</h2>
          <span class="badge" :class="intState('influx').badge">{{ intState('influx').label }}</span>
          <label class="switch" :title="s.influx_enabled ? 'Désactiver' : 'Activer'"><input type="checkbox" v-model="s.influx_enabled" aria-label="Envoyer les métriques vers InfluxDB"><i></i></label></div>
        <div class="card-pad form">
          <div class="form">
            <p class="muted small" style="margin:0">Envoyer les métriques vers InfluxDB.</p>
            <template v-if="s.influx_enabled">
              <div class="chips">
                <button type="button" class="chip" :class="{ active: s.influx_version === '2' }" @click="s.influx_version = '2'">InfluxDB 2.x / 3.x</button>
                <button type="button" class="chip" :class="{ active: s.influx_version === '1' }" @click="s.influx_version = '1'">InfluxDB 1.x</button>
              </div>
              <div class="form-grid">
                <label class="field"><span>URL</span>
                  <input type="text" v-model.trim="s.influx_url" placeholder="http://192.168.1.10:8086" required></label>
                <template v-if="s.influx_version === '2'">
                  <label class="field"><span>Organisation</span><input type="text" v-model.trim="s.influx_org" placeholder="ex. maison">
                    <span class="hint">Facultatif pour InfluxDB 3.</span></label>
                  <label class="field"><span>Bucket</span><input type="text" v-model.trim="s.influx_bucket" required placeholder="ex. wakemylan"></label>
                  <label class="field"><span>Token d'API</span>
                    <input type="password" v-model="s.influx_token" autocomplete="off"
                      :placeholder="secrets.influx_token ? '•••••••• (enregistré, laisser vide pour le garder)' : 'Token avec droit d\\'écriture'">
                    <span class="hint" v-if="secrets.influx_token"><a href="#" @click.prevent="clearSecret('influx_token')" style="color:var(--down)">Effacer le token enregistré</a></span></label>
                </template>
                <template v-else>
                  <label class="field"><span>Base de données</span><input type="text" v-model.trim="s.influx_bucket" required placeholder="ex. wakemylan"></label>
                  <label class="field"><span>Utilisateur</span><input type="text" v-model.trim="s.influx_username" autocomplete="off" placeholder="facultatif"></label>
                  <label class="field"><span>Mot de passe</span>
                    <input type="password" v-model="s.influx_password" autocomplete="new-password"
                      :placeholder="secrets.influx_password ? '•••••••• (enregistré)' : 'facultatif'">
                    <span class="hint" v-if="secrets.influx_password"><a href="#" @click.prevent="clearSecret('influx_password')" style="color:var(--down)">Effacer le mot de passe enregistré</a></span></label>
                </template>
                <label class="field"><span>Intervalle des instantanés</span>
                  <duration-input v-model="s.influx_interval" :min="10" :max="86400"></duration-input>
                  <span class="hint">État de chaque machine, des groupes et du réseau. Les moniteurs et les réveils WoL sont envoyés en continu.</span></label>
                <label class="field"><span>Préfixe des mesures</span>
                  <input type="text" v-model.trim="s.influx_prefix" pattern="[A-Za-z0-9_]{1,32}" required>
                  <span class="hint">{{ s.influx_prefix }}_monitor, {{ s.influx_prefix }}_device, {{ s.influx_prefix }}_group, {{ s.influx_prefix }}_network, {{ s.influx_prefix }}_wol</span></label>
              </div>
              <label class="check" v-if="s.influx_url.startsWith('https')"><input type="checkbox" v-model="s.influx_verify_tls"> Vérifier le certificat TLS</label>
              <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn" @click="testInflux" :disabled="testing || !s.influx_url">{{ testing ? 'Test en cours…' : 'Tester la connexion' }}</button>
                <span v-if="testResult" :style="{ color: testResult.ok ? 'var(--up)' : 'var(--down)' }">{{ testResult.text }}</span>
              </div>
              <div v-if="influx && influx.enabled" class="note">
                <b>État de l'export :</b>
                <template v-if="influx.last_error"><span style="color:var(--down)"> en erreur</span> — {{ influx.last_error }}
                  <span class="muted">({{ ago(influx.last_error_at) }})</span></template>
                <template v-else-if="influx.last_ok"><span style="color:var(--up)"> fonctionne</span> · dernier envoi {{ ago(influx.last_ok) }}</template>
                <template v-else> en attente du premier envoi</template>
                · {{ influx.sent }} points envoyés · {{ influx.queued }} en attente<template v-if="influx.dropped"> · {{ influx.dropped }} perdus</template>
              </div>
            </template>
          </div>
        </div></section>
        <section class="card set-card" ref="syslog"><div class="card-head">
          <state-icon sm :path="INT_ICONS.syslog" :cls="intState('syslog').cls"></state-icon><h2>Syslog / SIEM</h2>
          <span class="badge" :class="intState('syslog').badge">{{ intState('syslog').label }}</span>
          <label class="switch" :title="s.syslog_enabled ? 'Désactiver' : 'Activer'"><input type="checkbox" v-model="s.syslog_enabled" aria-label="Envoyer le journal vers un serveur Syslog ou un SIEM"><i></i></label></div>
        <div class="card-pad form">
          <div class="form">
            <p class="muted small" style="margin:0">Envoyer le journal vers un serveur Syslog ou un SIEM.</p>
            <template v-if="s.syslog_enabled">
              <div class="form-grid">
                <label class="field"><span>Serveur</span><input type="text" v-model.trim="s.syslog_host" placeholder="ex. 192.168.1.20" required></label>
                <label class="field"><span>Port</span><input type="number" v-model.number="s.syslog_port" min="1" max="65535" required>
                  <span class="hint">514 (UDP / TCP), 6514 (TLS).</span></label>
                <label class="field"><span>Protocole</span>
                  <select v-model="s.syslog_protocol"><option value="udp">UDP</option><option value="tcp">TCP</option><option value="tls">TLS (TCP chiffré)</option></select></label>
                <label class="field"><span>Format</span>
                  <select v-model="s.syslog_format"><option value="rfc5424">RFC 5424 (données structurées)</option>
                    <option value="rfc3164">RFC 3164 (BSD, classique)</option><option value="json">JSON (SIEM, Graylog, Loki…)</option></select></label>
                <label class="field"><span>Catégorie (facility)</span>
                  <select v-model="s.syslog_facility"><option v-for="f in ['local0','local1','local2','local3','local4','local5','local6','local7','user','daemon','auth','authpriv']" :key="f">{{ f }}</option></select></label>
                <label class="field"><span>Niveau minimal</span>
                  <select v-model="s.syslog_level"><option value="INFO">Info</option><option value="WARNING">Avertissement</option><option value="ERROR">Erreur</option></select></label>
              </div>
              <label class="check"><input type="checkbox" v-model="s.syslog_http"> Envoyer aussi une ligne par requête HTTP</label>
              <label class="check" v-if="s.syslog_protocol === 'tls'"><input type="checkbox" v-model="s.syslog_tls_insecure"> Accepter un certificat auto-signé</label>
              <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn" @click="testSyslog" :disabled="syslogTesting || !s.syslog_host">{{ syslogTesting ? 'Envoi…' : 'Envoyer un message de test' }}</button>
                <span v-if="syslogResult" :style="{ color: syslogResult.ok ? 'var(--up)' : 'var(--down)' }">{{ syslogResult.text }}</span>
              </div>
              <div v-if="syslog && syslog.enabled" class="note">
                <b>État :</b>
                <template v-if="syslog.last_error"><span style="color:var(--down)"> en erreur</span> — {{ syslog.last_error }}</template>
                <template v-else-if="syslog.last_ok"><span style="color:var(--up)"> fonctionne</span> · dernier envoi {{ ago(syslog.last_ok) }}</template>
                <template v-else> en attente du premier envoi</template>
                · {{ syslog.sent }} message(s) envoyé(s)<template v-if="syslog.queued"> · {{ syslog.queued }} en attente</template><template v-if="syslog.dropped"> · {{ syslog.dropped }} perdu(s)</template>
              </div>
              <p class="muted small" style="margin:0">Sont envoyés : le journal de l'application et l'audit (connexions, échecs, MFA, comptes,
                paramètres, sauvegardes). Les jetons secrets des liens (Push HTTP, pages de statut) sont toujours masqués.</p>
            </template>
          </div>
        </div></section>
        <section class="card set-card" ref="opnsense"><div class="card-head">
          <state-icon sm :path="INT_ICONS.opnsense" :cls="intState('opnsense').cls"></state-icon><h2>Pare-feu OPNsense</h2>
          <span class="badge" :class="intState('opnsense').badge">{{ intState('opnsense').label }}</span></div><div class="card-pad form">
          <p class="hint" style="margin:0">Pour les moniteurs OPNsense : services (Unbound, Kea, NTP, Suricata…), passerelles, pairs
            WireGuard et mises à jour sont lus par l'API du pare-feu. Dans OPNsense : <b>System → Access → Users</b>, créez un
            utilisateur dédié avec les seuls droits ci-dessous, puis une clé d'API (bouton <b>+</b> de la colonne API keys) :
            reportez ici la clé et le secret du fichier téléchargé.</p>
          <ul class="hint" style="margin:0;padding-left:18px">
            <li><b>Status: Services</b> : services (nécessaire)</li>
            <li><b>System: Gateways</b> : passerelles</li>
            <li><b>VPN: WireGuard: Status</b> : pairs WireGuard (<b>VPN: WireGuard</b> avant OPNsense 25.7)</li>
            <li><b>Lobby: Dashboard</b> : mises à jour disponibles</li>
          </ul>
          <p class="hint" style="margin:0">N'ajoutez pas <b>System: Firmware</b> : inutile ici, ce droit permet d'installer des mises à
            jour et d'éteindre le pare-feu.</p>
          <div class="form-grid">
            <label class="field"><span>Adresse du pare-feu</span>
              <input type="text" class="mono" v-model.trim="s.opnsense_url" placeholder="https://192.168.1.1"></label>
            <label class="field"><span>Clé d'API (key)</span>
              <input type="text" class="mono" v-model.trim="s.opnsense_key" autocomplete="off"></label>
            <label class="field"><span>Secret (secret)</span>
              <input type="password" v-model="s.opnsense_secret" autocomplete="new-password"
                :placeholder="secrets.opnsense_secret ? '•••••••• (enregistré, laisser vide pour le garder)' : ''">
              <span class="hint" v-if="secrets.opnsense_secret"><a href="#" @click.prevent="clearSecret('opnsense_secret')" style="color:var(--down)">Effacer le secret enregistré</a></span></label>
          </div>
          <label class="check"><input type="checkbox" v-model="s.opnsense_verify_tls"> Vérifier le certificat TLS
            <span class="muted small">(à laisser décoché si le pare-feu utilise son certificat auto-signé)</span></label>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
            <button type="button" class="btn" @click="testOpnsense" :disabled="opnTesting || !s.opnsense_url">{{ opnTesting ? 'Test en cours…' : 'Tester la connexion' }}</button>
            <span v-if="opnResult" :style="{ color: opnResult.ok ? 'var(--up)' : 'var(--down)' }">{{ opnResult.text }}</span>
          </div>
        </div></section>
      </template>

      <template v-else-if="tab === 'security'">
        <section class="card set-card"><div class="card-head"><h2>Vérification en deux étapes (MFA)</h2></div><div class="card-pad form">
          <div class="field"><span>Obligatoire pour</span>
            <div class="chips">
              <button v-for="(r, k) in ROLES" :key="k" type="button" class="chip" :class="{ active: mfaRoles().includes(k) }"
                      @click="toggleMfaRole(k)">{{ r.label }}</button>
            </div>
            <span class="hint">Les comptes concernés devront la configurer à leur prochaine connexion.</span></div>
          <p class="muted small" style="margin:12px 0 0">Votre propre vérification en deux étapes se règle dans
            <a href="#" @click.prevent="setTab('account')">Mon compte</a>, les comptes dans
            <router-link to="/users">Utilisateurs</router-link>.</p>
        </div></section>
        <section class="card set-card"><div class="card-head"><h2>Sessions</h2></div><div class="card-pad form">
          <div class="form-grid">
            <label class="field"><span>Durée des sessions (jours)</span><input type="number" v-model.number="s.session_days" min="1" required>
              <span class="hint">Au-delà, il faut se reconnecter.</span></label>
          </div>
        </div></section>
      </template>

      <template v-else-if="tab === 'backup'">
    <section class="card set-card"><div class="card-head"><svg viewBox="0 0 24 24" class="sec-ic set-ic"><path d="M6 3h9l4 4v14H6zM14 3v5h5M9 13h6M9 17h6"></path></svg><h2>Configuration (JSON)</h2></div><div class="card-pad form">
          <p class="muted small" style="margin:4px 0 10px">Paramètres, appareils nommés et topologie, groupes, moniteurs, canaux de notification,
            maintenances et pages de statut. Les comptes utilisateurs ne sont pas inclus.</p>
          <label class="check"><input type="checkbox" v-model="withSecrets"> Inclure les secrets (jetons, mots de passe, adresses de webhook)</label>
          <p v-if="withSecrets" class="note" style="margin-top:8px">⚠ Le fichier contiendra des secrets en clair : conservez-le en lieu sûr.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
            <button type="button" class="btn" @click="download('/backup/export?with_secrets=' + withSecrets)">⇩ Exporter la configuration</button>
            <label class="btn" :class="{ disabled: importing }">⇧ Importer une configuration…
              <input type="file" accept=".json,application/json" @change="importFile" hidden :disabled="importing"></label>
          </div>
          <div v-if="importError" class="error-box" style="margin-top:10px">{{ importError }}</div>
          <div v-if="importResult" class="note" style="margin-top:10px">Import terminé :
            <span v-for="(v, k) in importResult" :key="k"> {{ k }} ({{ Object.entries(v).map(([a, b]) => b + ' ' + a).join(', ') }}) ·</span></div>
    </div></section>
    <section class="card set-card"><div class="card-head"><svg viewBox="0 0 24 24" class="sec-ic set-ic"><path d="M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"></path></svg><h2>Base de données</h2></div><div class="card-pad form">
          <p class="muted small" style="margin:4px 0 10px">Copie complète (historique et comptes compris), restaurable en remplaçant
            <code>data/wakemylan.db</code> service arrêté, en supprimant aussi <code>wakemylan.db-wal</code> et
            <code>wakemylan.db-shm</code> s'ils existent (sinon la base restaurée serait endommagée).
            Une copie est faite automatiquement chaque jour dans <code>data/backups/</code>.</p>
          <div class="form-grid">
            <label class="field"><span>Copies quotidiennes conservées</span>
              <input type="number" v-model.number="s.backup_keep" min="0" max="365">
              <span class="hint">0 = sauvegarde automatique désactivée.</span></label>
          </div>
          <div style="margin-top:10px"><button type="button" class="btn" @click="download('/backup/database')">⇩ Télécharger la base maintenant</button></div>
          <div v-if="backups.length" class="muted small" style="margin-top:10px">Copies présentes :
            <span v-for="b in backups" :key="b.name" class="mono"> {{ b.name }} ({{ size(b.size) }}) ·</span></div>
    </div></section>
    <section class="card set-card"><div class="card-head"><svg viewBox="0 0 24 24" class="sec-ic set-ic"><path d="M8 8h12v12H8zM4 16V4h12"></path></svg><h2>Copie automatique hors de la carte SD</h2></div><div class="card-pad form">
          <p class="muted small" style="margin:4px 0 10px">Si la carte tombe en panne, les sauvegardes qu'elle contient sont perdues aussi. Chaque
            sauvegarde quotidienne peut être recopiée ailleurs ; les copies manquées (NAS éteint, clé retirée) sont rattrapées automatiquement.</p>
          <div class="chips" style="margin-bottom:12px">
            <button type="button" class="chip" :class="{ active: !s.backup_copy_mode }" @click="s.backup_copy_mode = ''; copyResult = null">Désactivée</button>
            <button type="button" class="chip" :class="{ active: s.backup_copy_mode === 'smb' }" @click="s.backup_copy_mode = 'smb'; copyResult = null">Partage réseau</button>
            <button type="button" class="chip" :class="{ active: s.backup_copy_mode === 'usb' }" @click="s.backup_copy_mode = 'usb'; copyResult = null">Clé USB</button>
          </div>
          <div v-if="s.backup_copy_mode" class="form">
            <div v-if="s.backup_copy_mode === 'smb'" class="form-grid">
              <label class="field"><span>Partage</span>
                <input type="text" class="mono" v-model.trim="s.backup_smb_path" placeholder="//192.168.1.20/sauvegardes">
                <span class="hint">NAS, Windows ou Samba (SMB 2 ou 3) : //serveur/partage, suivi si besoin d'un dossier.</span></label>
              <label class="field"><span>Utilisateur</span>
                <input type="text" v-model.trim="s.backup_smb_username" autocomplete="off"></label>
              <label class="field"><span>Mot de passe</span>
                <input type="password" v-model="s.backup_smb_password" autocomplete="new-password"
                  :placeholder="secrets.backup_smb_password ? '•••••••• (enregistré, laisser vide pour le garder)' : ''"></label>
            </div>
            <div v-else>
              <label v-for="v in usbMounted" :key="v.path" class="check"><input type="radio" name="usb-vol" :value="v.path" v-model="s.backup_usb_path">
                <span><b v-if="v.label" v-text="v.label"></b> <span class="mono" v-text="v.path"></span>
                <span class="muted small"> — {{ size(v.free) }} libres</span>
                <span v-if="!v.writable" class="badge down">écriture impossible</span></span></label>
              <label v-if="s.backup_usb_path && copy && !usbMounted.some(v => v.path === s.backup_usb_path)" class="check">
                <input type="radio" name="usb-vol" :value="s.backup_usb_path" v-model="s.backup_usb_path">
                <span><span class="mono" v-text="s.backup_usb_path"></span> <span class="badge down">absente</span></span></label>
              <div v-if="copy && (!usbMounted.length || usbMounted.some(v => !v.writable))" class="note" style="margin-top:8px">
                <b v-if="usbWaiting.length">Clé détectée, mais pas encore montée :</b><b v-else-if="!usbMounted.length">Aucune clé USB détectée.</b>
                <span v-for="v in usbWaiting" :key="v.dev" class="mono" v-text="' ' + v.label"></span>
                <div style="margin-top:6px">Branchez la clé, puis lancez une seule fois sur le serveur, depuis le dossier de WakeMyLAN (la clé n'est pas formatée) :</div>
                <div class="cmd-row"><code>sudo bash deploy/cle-usb.sh</code></div>
                <div class="muted small">Avec Docker, activez aussi la ligne « /mnt » du fichier docker-compose.yml.</div>
              </div>
            </div>
            <div class="form-grid">
              <label class="field"><span>Copies conservées à cet emplacement</span>
                <input type="number" v-model.number="s.backup_copy_keep" min="1" max="365"></label>
            </div>
            <p class="note">⚠ Ces copies contiennent toute la base (comptes, jetons, mots de passe de connexion) : réservez l'accès à cet emplacement.
              <template v-if="copy">Elles sont rangées dans le dossier <code v-text="copy.folder"></code>.</template></p>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px">
            <template v-if="s.backup_copy_mode">
              <button type="button" class="btn" @click="testCopy" :disabled="copyTesting">{{ copyTesting ? 'Test en cours…' : 'Tester l’écriture' }}</button>
              <button v-if="copy && copy.enabled" type="button" class="btn" @click="runCopy" :disabled="copy.running">{{ copy.running ? 'Copie en cours…' : 'Copier maintenant' }}</button>
            </template>
            <span v-if="copyResult" :style="{ color: copyResult.ok ? 'var(--up)' : 'var(--down)' }">{{ copyResult.text }}</span>
          </div>
          <div v-if="copy && copy.enabled" class="note" style="margin-top:10px">
            <div v-if="copy.error" style="color:var(--down)">Dernière tentative en échec : {{ copy.error }}</div>
            <div v-if="copy.last_ok">Dernière copie réussie : {{ ago(copy.last_ok) }} · {{ copy.files.length }} sauvegarde(s) sur place</div>
            <div v-else-if="!copy.error">Aucune copie effectuée pour l'instant.</div>
          </div>
    </div></section>
      </template>

      <div v-if="error" class="error-box">{{ error }}</div>
      <div class="save-bar" :class="{ dirty }">
        <span class="state">{{ dirty ? '● Modifications non enregistrées' : 'Paramètres à jour' }}</span>
        <button v-if="dirty" type="button" class="btn" @click="revert">Annuler</button>
        <button class="btn primary" :disabled="!dirty">Enregistrer</button>
      </div>
    </form>

    <template v-if="tab === 'display'">
      <section class="card set-card"><div class="card-head"><h2>Barre d'état</h2></div><div class="card-pad form">
        <p class="muted small" style="margin:0 0 12px">Compteurs globaux (appareils et moniteurs en ligne, pannes, maintenances,
          appareils non reconnus) affichés sur toutes les pages, mis à jour en temps réel.</p>
        <label class="check"><input type="checkbox" v-model="uiPrefs.strip"> Afficher la barre d'état</label>
        <div class="field" style="margin-top:14px"><span>Position</span>
          <div class="seg" role="group" aria-label="Position" style="margin-left:0;align-self:flex-start">
            <button type="button" :class="{ active: uiPrefs.stripPos !== 'bottom' }" :disabled="!uiPrefs.strip" @click="uiPrefs.stripPos = 'top'">↑ En haut de la page</button>
            <button type="button" :class="{ active: uiPrefs.stripPos === 'bottom' }" :disabled="!uiPrefs.strip" @click="uiPrefs.stripPos = 'bottom'">↓ En bas de l'écran</button>
          </div></div>
      </div></section>
      <section class="card set-card"><div class="card-head"><h2>Tableau de bord</h2></div><div class="card-pad form">
        <label class="check"><input type="checkbox" v-model="uiPrefs.dashFavorites"> Afficher les favoris</label>
        <p class="hint muted small" style="margin:8px 0 0">Accès rapide aux appareils marqués d'une étoile dans la page Réseau, avec leur état
          et un bouton de réveil.</p>
      </div></section>
      <section class="card set-card"><div class="card-head"><h2>Thème</h2></div><div class="card-pad form">
        <div class="seg" role="group" aria-label="Thème" style="margin-left:0">
          <button v-for="[k, l] in THEMES" :key="k" type="button" :class="{ active: theme === k }" @click="pickTheme(k)">{{ l }}</button>
        </div>
        <p class="hint muted small" style="margin:10px 0 0">« Automatique » suit le réglage clair / sombre de l'appareil.</p>
      </div></section>
      <p class="note" style="margin:0">Ces options s'appliquent tout de suite et sont enregistrées dans ce navigateur : chaque
        ordinateur ou téléphone garde les siennes.</p>
    </template>

    <template v-if="tab === 'account'">
      <p class="note" style="margin:0">Connecté en tant que <b>{{ store.user?.username }}</b> ·
        rôle <b>{{ ROLES[store.user?.role]?.label }}</b> · {{ store.user?.all_devices ? 'toutes les machines' : 'machines de vos groupes uniquement' }}.</p>
      <section class="card set-card"><div class="card-head"><h2>Langue</h2></div><div class="card-pad form">
        <label class="field" style="max-width:320px"><span>Langue de l'interface</span>
          <select :value="lang" @change="changeLang($event.target.value)">
            <option v-for="(name, code) in LANGS" :key="code" :value="code">{{ name }}</option></select>
          <span class="hint">S'applique à votre compte, sur tous vos appareils.</span></label>
      </div></section>
      <section class="card set-card" v-if="mfa"><div class="card-head"><h2>Vérification en deux étapes (MFA)</h2></div><div class="card-pad form">
        <div v-if="mfaWizard"><mfa-wizard @done="mfaDone" @cancel="mfaWizard = false"></mfa-wizard></div>
        <div v-else class="form">
          <p style="margin:0">État :
            <span class="badge" :class="mfa.enabled ? 'up' : ''">{{ mfa.enabled ? 'activée' : 'désactivée' }}</span>
            <span v-if="mfa.required" class="badge info">obligatoire pour votre rôle</span>
            <span v-if="mfa.enabled" class="muted small"> · {{ mfa.recovery_remaining }} code(s) de secours restant(s)</span></p>
          <p v-if="mfa.enabled && mfa.recovery_remaining <= 3" class="note">Il vous reste peu de codes de secours : générez-en de nouveaux.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button v-if="!mfa.enabled" type="button" class="btn primary" @click="mfaWizard = true">Activer</button>
            <template v-else>
              <button type="button" class="btn" @click="mfaAction = 'recovery'; mfaError = ''">Nouveaux codes de secours</button>
              <button type="button" class="btn" @click="mfaWizard = true">Changer de téléphone</button>
              <button v-if="!mfa.required" type="button" class="btn danger" @click="mfaAction = 'disable'; mfaError = ''">Désactiver</button>
            </template>
          </div>
          <form v-if="mfaAction === 'disable' || mfaAction === 'recovery'" class="form-grid" @submit.prevent="mfaSubmit">
            <label v-if="mfaAction === 'disable'" class="field"><span>Mot de passe</span>
              <input type="password" v-model="mfaForm.password" autocomplete="current-password" required></label>
            <label class="field"><span>Code de l'application{{ mfaAction === 'disable' ? ' (ou code de secours)' : '' }}</span>
              <input type="text" class="otp-input" v-model="mfaForm.code" inputmode="numeric" autocomplete="one-time-code" required></label>
            <div class="field" style="justify-content:flex-end"><span>&nbsp;</span>
              <div style="display:flex;gap:8px"><button type="button" class="btn" @click="mfaAction = null">Annuler</button>
                <button class="btn" :class="mfaAction === 'disable' ? 'danger' : 'primary'">{{ mfaAction === 'disable' ? 'Désactiver' : 'Générer' }}</button></div></div>
          </form>
          <div v-if="mfaError" class="error-box">{{ mfaError }}</div>
          <div v-if="mfaAction === 'shown'">
            <p>Nouveaux codes de secours (les anciens ne fonctionnent plus). Conservez-les en lieu sûr :</p>
            <div class="recovery-codes mono"><span v-for="c in newCodes" :key="c">{{ c }}</span></div>
            <div class="form-foot"><button type="button" class="btn" @click="mfaAction = null; newCodes = []">J'ai conservé mes codes</button></div>
          </div>
        </div>
      </div></section>
      <form class="form" @submit.prevent="changePw">
        <section class="card set-card"><div class="card-head"><h2>Mot de passe ({{ store.user?.username }})</h2></div><div class="card-pad form">
          <div class="form-grid">
            <label class="field"><span>Actuel</span><input type="password" v-model="pw.current" autocomplete="current-password" required></label>
            <label class="field"><span>Nouveau</span><input type="password" v-model="pw.new" autocomplete="new-password" minlength="8" required></label>
            <label class="field"><span>Confirmation</span><input type="password" v-model="pw.confirm" autocomplete="new-password" required></label>
          </div>
          <div v-if="pwError" class="error-box" style="margin-top:12px">{{ pwError }}</div>
          <div class="form-foot" style="margin-top:12px"><button class="btn">Changer le mot de passe</button></div>
        </div></section>
      </form>
    </template>
  </div>
  </div>
  </div>`,
  setup() { return { store, ROLES, LANGS, TABS, INT_ICONS, uiPrefs, lang: currentLang(),
    THEMES: [['auto', '◐ Automatique'], ['light', '☀ Clair'], ['dark', '☾ Sombre']] }; },
};
