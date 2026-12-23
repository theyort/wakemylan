import { TYPES, ICONS, guessType } from './diagram.js';
import { tx, t, tn, own, dtf } from '../i18n.js';
import { UI_COMPONENTS, MONITOR_ICONS, loadPrefs, savePrefs } from '../ui.js';
import { api, store, can, deviceLabel, shortHost, ago, dateTime, ipKey, toast, EVENT_INFO, statusOf, groupColor, pct, ms, MONITOR_LABELS } from '../store.js';

const DAY = { dateStyle: 'medium' };

// procédé qui a découvert l’appareil (colonne « Découvert par »)
export const SOURCES = {
  '': ['ARP', "Découvert par ARP (avant le suivi de la source de découverte)"],
  arp: ['Scan ARP', "Réponse au balayage ARP actif du réseau"],
  passive: ['Écoute ARP', "Entendu par l'écoute passive du trafic ARP"],
  omada: ['Omada', "Client signalé par le contrôleur Omada (aucun paquet envoyé à l'appareil)"],
  self: ['Local', "L'appareil qui fait tourner WakeMyLAN"],
  import: ['Sauvegarde', "Créé par la restauration d'une sauvegarde"],
};
export const sourceOf = d => SOURCES[d.source || ''] ? (d.source || '') : '';
const FILTERS = [
  ['all', 'Appareils'], ['online', 'En ligne'], ['offline', 'Hors ligne'], ['new', 'Non reconnus'], ['favorite', 'Favoris'],
];
// regroupements proposés (la borne Wi-Fi seulement avec le contrôleur Omada)
const GROUP_BY = [
  ['none', 'Sans regroupement'], ['subnet', 'Par sous-réseau'], ['group', 'Par groupe'], ['link', 'Par borne ou switch'],
  ['type', 'Par type'], ['vendor', 'Par fabricant'], ['source', 'Par découverte'],
];
const SORTS = [
  ['ip', 'Adresse IP'], ['name', 'Nom'], ['online', 'État'], ['last_seen', 'Dernière vue'], ['first_seen', 'Découverte'],
  ['vendor', 'Fabricant'], ['source', 'Découvert par'],
];
const PREFS_KEY = 'wolw-devices';
const LAST = String.fromCharCode(0xffff);   // trié après tout le reste
export const subnetOf = ip => (ip && /^\d+\.\d+\.\d+\.\d+$/.test(ip) ? ip.split('.').slice(0, 3).join('.') + '.0/24' : null);
const VIEWS = [['table', '☰ Tableau', 'Affichage en tableau'], ['cards', '▦ Cartes', 'Affichage en cartes']];

export const DevicesList = {
  components: UI_COMPONENTS,
  data() {
    return { q: '', filter: this.$route.query.filter || 'all', group: this.$route.query.group || '', source: this.$route.query.source || '',
      sortKey: 'ip', sortDir: 1, FILTERS, SOURCES, GROUP_BY, SORTS, TYPES, ICONS, VIEWS, prefs: loadPrefs(PREFS_KEY, { mode: 'table', groupBy: 'none', collapsed: {} }),
      links: { enabled: false, links: [] },
      sel: {}, acking: false,   // nouveaux appareils cochés : { id: true }
      purge: null };   // panneau « vieux appareils à MAC aléatoire » : { days, auto, preview, busy }
  },
  computed: {
    linkOf() { return Object.fromEntries(this.links.links.map(l => [l.id, l])); },
    gatewayId() { const gw = store.scan?.interface?.gateway; return Object.values(store.devices).find(x => x.ip === gw)?.id; },
    groupChoices() { return GROUP_BY.filter(([k]) => k !== 'link' || this.links.enabled); },
    rows() {
      const q = this.q.trim().toLowerCase();
      let list = this.inGroup.filter(d => {
        if (this.filter === 'online' && !d.online) return false;
        if (this.filter === 'offline' && d.online) return false;
        if (this.filter === 'new' && d.known) return false;
        if (this.filter === 'favorite' && !d.favorite) return false;
        if (this.filter === 'wifi' && !this.linkOf[d.id]?.wireless) return false;
        if (this.source === 'omada-seen' ? !d.omada_seen : this.source && sourceOf(d) !== this.source) return false;
        if (!q) return true;
        return [d.name, d.hostname, d.ip, d.mac, d.macs_alt, d.vendor, d.notes, this.linkOf[d.id]?.up_name].some(v => v && v.toLowerCase().includes(q));
      });
      const key = {
        ip: d => ipKey(d.ip), name: d => deviceLabel(d).toLowerCase(), vendor: d => (d.vendor || '~').toLowerCase(),
        last_seen: d => -(d.last_seen || 0), first_seen: d => -(d.first_seen || 0), mac: d => d.mac,
        online: d => -d.online, source: d => tx(SOURCES[sourceOf(d)][0]).toLowerCase(),
      }[this.sortKey];
      return list.sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0) * this.sortDir);
    },
    // sections affichées : une seule, sans en-tête, quand rien n’est regroupé
    sections() {
      const by = this.prefs.groupBy === 'link' && !this.links.enabled ? 'none' : this.prefs.groupBy;
      if (by === 'none') return [{ key: '', label: '', items: this.rows }];
      const secs = {};
      const add = (key, label, order, d, extra) => {
        (secs[key] ||= { key, label, order, items: [], ...extra }).items.push(d);
      };
      for (const d of this.rows) {
        if (by === 'subnet') { const s = subnetOf(d.ip); s ? add(s, s, ipKey(d.ip.replace(/\.\d+$/, '.0')), d) : add('~', 'Sans adresse IPv4', Infinity, d); }
        else if (by === 'group') {
          if (!d.groups?.length) add('~', 'Sans groupe', LAST, d);
          for (const gid of d.groups || []) { const g = store.groups[gid]; if (g) add('g' + gid, own(g.name), g.name.toLowerCase(), d, { gid, color: groupColor(g) }); }
        } else if (by === 'link') {
          const l = this.linkOf[d.id];
          if (!l) add('~', 'Non connecté au contrôleur', LAST, d);
          else {
            // borne hors du périmètre du compte : ni nom ni adresse
            const name = own(l.up_name || (l.up_id && store.devices[l.up_id] ? deviceLabel(store.devices[l.up_id]) : l.up_hidden ? null : l.up_key))
              || (l.wireless ? 'Borne inconnue' : 'Réseau filaire');
            add((l.wireless ? 'w:' : 'f:') + (l.up_key || name), name, (l.wireless ? '0' : '1') + name.toLowerCase(), d, { wireless: l.wireless });
          }
        }
        else if (by === 'type') { const t = this.typeOf(d); add(t, TYPES[t], t === 'other' ? LAST : tx(TYPES[t]).toLowerCase(), d, { type: t }); }
        else if (by === 'vendor') { const v = d.vendor || ''; add(v || '~', v ? own(v) : 'Fabricant inconnu', v ? v.toLowerCase() : LAST, d); }
        else if (by === 'source') { const s = sourceOf(d); add(s || '-', SOURCES[s][0], Object.keys(SOURCES).indexOf(s), d); }
      }
      return Object.values(secs).sort((a, b) => (a.order < b.order ? -1 : a.order > b.order ? 1 : 0))
        .map(s => ({ ...s, online: s.items.filter(d => d.online).length, sleeping: s.items.filter(d => !d.online && !d.is_self).length }));
    },
    // seuls les nouveaux appareils affichés peuvent être cochés : un filtre ne cache jamais une sélection active
    newRows() { return can('operator') ? this.rows.filter(d => !d.known) : []; },
    selIds() { return this.newRows.filter(d => this.sel[d.id]).map(d => d.id); },
    allSel() { return this.newRows.length > 0 && this.selIds.length === this.newRows.length; },
    inGroup() {
      const all = Object.values(store.devices);
      if (this.group === 'none') return all.filter(d => !d.groups?.length);
      if (this.group) return all.filter(d => d.groups?.includes(Number(this.group)));
      return all;
    },
    groups() { return Object.values(store.groups).sort((a, b) => a.name.localeCompare(b.name)); },
    currentGroup() { return this.group && this.group !== 'none' ? store.groups[this.group] : null; },
    sleeping() { return this.inGroup.filter(d => !d.online && !d.is_self).length; },
    counts() {
      const all = this.inGroup;
      return { all: all.length, online: all.filter(d => d.online).length, offline: all.filter(d => !d.online).length,
               new: all.filter(d => !d.known).length, favorite: all.filter(d => d.favorite).length,
               wifi: all.filter(d => this.linkOf[d.id]?.wireless).length, recent: all.filter(d => d.first_seen > Date.now() / 1000 - 86400).length };
    },
    onlinePct() { return this.counts.all ? Math.round(100 * this.counts.online / this.counts.all) : 0; },
    tiles() {
      const c = this.counts, tl = [
        { k: 'all', n: c.all, cls: '', sub: c.recent ? t('+{0} en 24 h', c.recent) : '' },
        { k: 'online', n: c.online, cls: 'up', bar: this.onlinePct, suffix: c.all ? ` ${this.onlinePct} %` : '' },
        { k: 'offline', n: c.offline, cls: c.offline ? 'down' : '' },
        { k: 'new', n: c.new, cls: c.new ? 'info' : '' },
        { k: 'favorite', n: c.favorite, cls: 'star' },
      ];
      if (this.links.enabled) tl.push({ k: 'wifi', n: c.wifi, cls: 'wifi' });
      return tl.map(x => ({ ...x, label: this.filterLabel(x.k) }));
    },
    scan() { return store.scan; },
    // sources présentes et nombre d'appareils pour chacune (liste affichée si plusieurs sources)
    sources() {
      const n = {};
      for (const d of this.inGroup) n[sourceOf(d)] = (n[sourceOf(d)] || 0) + 1;
      return Object.keys(SOURCES).filter(k => n[k]).map(k => ({ k, n: n[k] }));
    },
    omadaSeen() { return this.inGroup.filter(d => d.omada_seen).length; },
  },
  watch: {
    filter() { this.syncQuery(); },
    source() { this.syncQuery(); },
    group() { this.syncQuery(); },

    prefs: { deep: true, handler(p) { savePrefs(PREFS_KEY, p); } },
  },
  mounted() {
    this.loadLinks();
    this.linksTimer = setInterval(() => this.loadLinks(), 60000);
    // page conservée quand seul le filtre change (recherche et sélection gardées) : lien externe appliqué ici
    this.$watch(() => this.$route.query, q => { this.filter = q.filter || 'all'; this.group = q.group || ''; this.source = q.source || ''; });
  },
  unmounted() { clearInterval(this.linksTimer); },
  methods: {
    deviceLabel, shortHost, ago, can, groupColor, sourceOf,
    async loadLinks() {
      try { this.links = await api('/devices/links'); } catch (e) { /* page utilisable sans Omada */ }
    },
    typeOf(d) { return guessType(d, this.gatewayId); },
    bars(rssi) { return rssi == null ? 0 : rssi >= -55 ? 4 : rssi >= -65 ? 3 : rssi >= -75 ? 2 : 1; },
    filterLabel(k) { return k === 'wifi' ? 'En Wi-Fi' : FILTERS.find(f => f[0] === k)[1]; },
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    isOpen(s) { return !this.prefs.collapsed[this.prefs.groupBy + ':' + s.key]; },
    toggleSec(s) {
      const k = this.prefs.groupBy + ':' + s.key;
      if (this.prefs.collapsed[k]) delete this.prefs.collapsed[k]; else this.prefs.collapsed[k] = true;
    },
    allCollapsed() { return this.sections.every(s => !this.isOpen(s)); },
    toggleAllSecs() {
      const close = !this.allCollapsed();
      const c = { ...this.prefs.collapsed };
      for (const s of this.sections) { const k = this.prefs.groupBy + ':' + s.key; if (close) c[k] = true; else delete c[k]; }
      this.prefs.collapsed = c;
    },
    open(d) { this.$router.push('/devices/' + d.id); },
    syncQuery() {
      const query = {};
      if (this.filter !== 'all') query.filter = this.filter;
      if (this.group) query.group = this.group;
      if (this.source) query.source = this.source;
      this.$router.replace({ query });
    },
    async wakeGroup(g = this.currentGroup, n = this.sleeping) {
      if (!confirm(tn`Envoyer un Wake-on-LAN aux ${n} machine(s) hors ligne du groupe « ${g.name} » ?`)) return;
      try {
        const r = await api(`/groups/${g.id}/wake`, { method: 'POST' });
        toast(tn`${r.sent} paquet(s) magique(s) envoyé(s) au groupe ${g.name}`, 'up');
      } catch (e) { toast(e.message, 'down'); }
    },
    sort(k) { if (this.sortKey === k) this.sortDir *= -1; else { this.sortKey = k; this.sortDir = 1; } },
    arrow(k) { return this.sortKey === k ? (this.sortDir > 0 ? ' ↑' : ' ↓') : ''; },
    async toggleFav(d) { await api(`/devices/${d.id}`, { method: 'PATCH', body: { favorite: !d.favorite } }); },
    async wake(d) {
      try { await api(`/devices/${d.id}/wake`, { method: 'POST' }); } catch (e) { toast(e.message, 'down'); }
    },
    async scanNow() { store.scan = await api('/scan', { method: 'POST' }); },
    // ---- vieux appareils à MAC aléatoire
    async openPurge() {
      if (this.purge) { this.purge = null; return; }
      const s = (await api('/settings')).values;
      this.purge = { days: s.random_mac_purge_days || 30, auto: !!s.random_mac_auto_purge, preview: null, busy: false };
      this.loadPurgePreview();
    },
    async loadPurgePreview() {
      const p = this.purge;
      if (!p || !(p.days >= 1)) return;
      const days = p.days, preview = await api(`/devices/random-purge?days=${days}`);
      if (days === p.days) p.preview = preview;      // sinon : réponse d'une durée tapée avant celle-ci
    },
    daysChanged() {
      this.loadPurgePreview();
      if (this.purge.auto && this.purge.days >= 1) this.savePurgeSettings();   // durée de la suppression automatique
    },
    async savePurgeSettings() {
      const p = this.purge;
      await api('/settings', { method: 'PUT', body: { random_mac_auto_purge: p.auto, random_mac_purge_days: p.days } });
      toast(p.auto ? `Suppression automatique activée (hors ligne depuis plus de ${p.days} jours)` : 'Suppression automatique désactivée', 'up');
    },
    async purgeNow() {
      const p = this.purge;
      if (!confirm(`Supprimer ${p.preview.count} appareil(s) à MAC aléatoire hors ligne depuis plus de ${p.days} jours ?`)) return;
      p.busy = true;
      try {
        const r = await api('/devices/random-purge', { method: 'POST', body: { days: p.days } });
        toast(`${r.deleted} appareil(s) supprimé(s)`, 'up');
        await this.loadPurgePreview();
      } finally { p.busy = false; }
    },
    toggleAll() {
      const on = !this.allSel;
      this.sel = on ? Object.fromEntries(this.newRows.map(d => [d.id, true])) : {};
    },
    async ackSelected() {
      this.acking = true;
      try {
        const r = await api('/devices/ack', { method: 'POST', body: { ids: this.selIds } });
        toast(`${r.updated} appareil(s) marqué(s) comme connu(s)`, 'up');
        this.sel = {};
      } catch (e) { toast(e.message, 'down'); } finally { this.acking = false; }
    },
    async ackAll() {
      if (!confirm(`Marquer les ${this.counts.new} appareils non reconnus comme connus ?`)) return;
      await api('/devices/ack-all', { method: 'POST' });
    },
  },
  template: `
  <div>
    <div class="page-head">
      <h1>Réseau</h1>
      <span class="muted" v-if="scan && scan.interface">{{ scan.interface.name }} · {{ scan.interface.network }}</span>
      <span v-if="scan && scan.omada_error" class="small" style="color:var(--down)" :title="scan.omada_error">⚠ Omada : {{ scan.omada_error }}</span>
      <span v-else-if="scan && scan.omada_sync && scan.omada_clients != null" class="muted small" title="Clients lus sur le contrôleur Omada chaque minute">Omada : {{ scan.omada_clients }} client(s) connecté(s)</span>
      <div class="actions" v-if="can('operator')">
        <button v-if="currentGroup" class="btn" @click="wakeGroup()" :disabled="!sleeping"><i class="i-power"></i> Réveiller le groupe ({{ sleeping }})</button>
        <button v-if="counts.new" class="btn" @click="ackAll">✓ Tout marquer connu</button>
        <button v-if="can('admin')" class="btn" :class="{ active: purge }" @click="openPurge"
                title="Supprimer les vieux appareils à adresse MAC aléatoire">Purger les MAC aléatoires</button>
        <button class="btn primary" @click="scanNow" :disabled="scan && scan.scanning">
          {{ scan && scan.scanning ? 'Scan en cours…' : '↻ Scanner maintenant' }}</button>
      </div>
    </div>
    <div v-if="purge" class="card card-pad form" style="margin-bottom:16px">
      <h2 style="margin:0">Vieux appareils à MAC aléatoire</h2>
      <p class="muted small" style="margin:0">Téléphones et tablettes changent d'adresse MAC (confidentialité) : chaque
        nouvelle adresse crée un appareil. Seuls sont supprimés ceux qui ne sont ni reconnus, ni favoris, ni nommés,
        ni annotés, ni utilisés par un moniteur, un groupe ou comme parent d'un autre appareil.</p>
      <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap">
        <label class="field" style="max-width:260px"><span>Hors ligne depuis plus de (jours)</span>
          <input type="number" v-model.number="purge.days" min="1" max="3650" @change="daysChanged"></label>
        <button type="button" class="btn danger" @click="purgeNow" :disabled="purge.busy || !purge.preview?.count">
          Supprimer maintenant ({{ purge.preview ? purge.preview.count : '…' }})</button>
      </div>
      <details v-if="purge.preview?.count" class="small">
        <summary class="muted">Voir les appareils concernés</summary>
        <div class="mono muted" style="max-height:180px;overflow:auto;margin-top:6px">
          <div v-for="d in purge.preview.devices" :key="d.id">{{ d.mac }} · {{ d.ip || '—' }} · {{ d.vendor || '' }} · {{ ago(d.last_seen) }}</div>
          <div v-if="purge.preview.count > purge.preview.devices.length">… {{ purge.preview.count - purge.preview.devices.length }} de plus</div>
        </div>
      </details>
      <label class="check"><input type="checkbox" v-model="purge.auto" @change="savePurgeSettings">
        Supprimer automatiquement (vérification chaque heure, avec la durée ci-dessus)</label>
    </div>
    <kpi-bar :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div v-if="selIds.length" class="sel-bar card">
      <b>{{ selIds.length }} appareil(s) sélectionné(s)</b>
      <button class="btn sm primary" @click="ackSelected" :disabled="acking">✓ Marquer comme connus</button>
      <button class="btn sm" @click="sel = {}">Tout désélectionner</button>
    </div>
    <div class="card list-card">
      <div class="toolbar">
        <input type="search" v-model="q" placeholder="Rechercher (nom, IP, MAC, fabricant…)">
        <select v-if="groups.length" v-model="group" class="group-select">
          <option value="">Tous les groupes</option>
          <option v-for="g in groups" :key="g.id" :value="String(g.id)">{{ g.name }} ({{ g.device_ids.length }})</option>
          <option v-if="can('admin')" value="none">Sans groupe</option>
        </select>
        <select v-if="sources.length > 1 || omadaSeen" v-model="source" class="group-select" aria-label="Découverte">
          <option value="">Toutes les découvertes</option>
          <option v-for="o in sources" :key="o.k" :value="o.k">Découvert par : {{ SOURCES[o.k][0] }} ({{ o.n }})</option>
          <option v-if="omadaSeen" value="omada-seen">Vus par le contrôleur Omada ({{ omadaSeen }})</option>
        </select>
        <select v-model="prefs.groupBy" class="group-select" aria-label="Regrouper">
          <option v-for="[k, l] in groupChoices" :key="k" :value="k">{{ l }}</option>
        </select>
        <select v-if="prefs.mode === 'cards'" v-model="sortKey" class="group-select" aria-label="Trier par">
          <option v-for="[k, l] in SORTS" :key="k" :value="k">Tri : {{ l }}</option>
        </select>
        <button v-if="prefs.mode === 'cards'" type="button" class="btn sm" @click="sortDir *= -1"
                :title="sortDir > 0 ? 'Ordre croissant' : 'Ordre décroissant'" :aria-label="sortDir > 0 ? 'Ordre croissant' : 'Ordre décroissant'">{{ sortDir > 0 ? '↑' : '↓' }}</button>
        <view-toggle v-model="prefs.mode" :options="VIEWS"></view-toggle>
      </div>
      <div v-if="sections.length > 1 || sections[0].key" class="sec-tools">
        <span class="muted small">{{ sections.length }} section(s) · {{ rows.length }} appareil(s)</span>
        <label v-if="newRows.length && prefs.mode === 'cards'" class="check small"><input type="checkbox" :checked="allSel"
          :indeterminate.prop="selIds.length > 0 && !allSel" @change="toggleAll"> Sélectionner les nouveaux</label>
        <button type="button" class="btn ghost sm" @click="toggleAllSecs">{{ allCollapsed() ? 'Tout déplier' : 'Tout replier' }}</button>
      </div>
      <div v-else-if="newRows.length && prefs.mode === 'cards'" class="sec-tools">
        <label class="check small"><input type="checkbox" :checked="allSel" :indeterminate.prop="selIds.length > 0 && !allSel"
          @change="toggleAll"> Sélectionner les nouveaux ({{ newRows.length }})</label>
      </div>

      <!-- cartes -->
      <div v-if="prefs.mode === 'cards'" class="usecs">
        <section v-for="s in sections" :key="s.key" class="usec">
          <sec-head v-if="s.key" :label="s.label" :open="isOpen(s)" :up="s.online" :total="s.items.length" :color="s.color"
                    :icon="s.type ? ICONS[s.type] : ''" @toggle="toggleSec(s)">
            <template #badges><span v-if="s.wireless === true" class="badge info">Wi-Fi</span>
              <span v-else-if="s.wireless === false" class="badge">filaire</span></template>
            <button v-if="s.gid && s.sleeping && can('operator')" class="btn sm" @click.stop="wakeGroup(store.groups[s.gid], s.sleeping)">
              <i class="i-power"></i> Réveiller ({{ s.sleeping }})</button>
          </sec-head>
          <div v-if="!s.key || isOpen(s)" class="ugrid">
            <article v-for="d in s.items" :key="d.id" class="ucard" :class="{ off: !d.online, fresh: !d.known, picked: sel[d.id] }"
                     tabindex="0" @click="open(d)" @keydown.enter.self="open(d)">
              <div class="uc-top">
                <state-icon :path="ICONS[typeOf(d)] || ICONS.other" :cls="d.online ? 'up' : 'down'" :title="d.online ? 'En ligne' : 'Hors ligne'"></state-icon>
                <div class="uc-name">
                  <div class="t">{{ deviceLabel(d) }}</div>
                  <div class="s">{{ d.name && d.hostname ? shortHost(d.hostname) : (d.vendor || TYPES[typeOf(d)]) }}</div>
                </div>
                <div class="uc-act" @click.stop>
                  <label v-if="!d.known && can('operator')" class="uc-pick" title="Sélectionner"><input type="checkbox" v-model="sel[d.id]" aria-label="Sélectionner"></label>
                  <button v-if="can('operator')" class="btn ghost icon" :class="{ 'is-fav': d.favorite }" :title="d.favorite ? 'Retirer des favoris' : 'Ajouter aux favoris'" @click="toggleFav(d)">{{ d.favorite ? '★' : '☆' }}</button>
                  <span v-else-if="d.favorite" class="muted">★</span>
                  <button v-if="!d.is_self && can('operator')" class="btn ghost icon" title="Envoyer un Wake-on-LAN" @click="wake(d)"><i class="i-power"></i></button>
                </div>
              </div>
              <div class="uc-addr mono">
                <span>{{ d.ip || '—' }}<span v-if="d.ip_count > 1" class="badge" :title="'Cette machine répond sur ' + d.ip_count + ' adresses IP'">+{{ d.ip_count - 1 }}</span></span>
                <span class="muted">{{ d.mac }}<span v-if="d.macs_alt" class="badge" :title="$t('Autres adresses MAC : {0}', d.macs_alt)">+{{ d.macs_alt.split(' ').length }}</span></span>
              </div>
              <div class="uc-tags">
                <span v-if="!d.known" class="badge info">nouveau</span>
                <span v-if="d.is_self" class="badge">ce Pi</span>
                <span v-if="d.random_mac" class="badge" title="Adresse MAC aléatoire (confidentialité)">aléatoire</span>
                <span v-for="gid in d.groups" :key="gid" class="gtag" :style="{ '--g': groupColor(store.groups[gid]) }">{{ store.groups[gid]?.name }}</span>
              </div>
              <div class="uc-foot">
                <span v-if="linkOf[d.id] && linkOf[d.id].wireless" class="uc-link" :title="(linkOf[d.id].ssid || '') + (linkOf[d.id].rssi != null ? ' · ' + linkOf[d.id].rssi + ' dBm' : '')">
                  <span class="lm-bars"><i v-for="i in 4" :key="i" :class="{ on: i <= bars(linkOf[d.id].rssi) }"></i></span>{{ linkOf[d.id].up_name }}</span>
                <span v-else-if="linkOf[d.id]" class="uc-link" title="Client filaire">⇄ {{ linkOf[d.id].up_name }}<template v-if="linkOf[d.id].port"> · port {{ linkOf[d.id].port }}</template></span>
                <span v-else class="muted">{{ d.online ? 'en ligne' : 'vu ' + ago(d.last_seen) }}</span>
                <span class="badge" :class="['src-' + (sourceOf(d) || 'arp')]" :title="SOURCES[sourceOf(d)][1]">{{ SOURCES[sourceOf(d)][0] }}</span>
              </div>
            </article>
          </div>
        </section>
      </div>

      <!-- tableau -->
      <div v-else class="table-wrap">
        <table>
          <thead><tr>
            <th v-if="newRows.length" class="sel-cell"><label><input type="checkbox" :checked="allSel" :indeterminate.prop="selIds.length > 0 && !allSel"
              @change="toggleAll" title="Sélectionner tous les nouveaux appareils affichés" aria-label="Sélectionner tous les nouveaux appareils affichés"></label></th>
            <th class="sortable" @click="sort('name')">Appareil{{ arrow('name') }}</th>
            <th class="sortable" @click="sort('ip')">IP{{ arrow('ip') }}</th>
            <th class="sortable" @click="sort('mac')">MAC{{ arrow('mac') }}</th>
            <th class="sortable" @click="sort('vendor')">Fabricant{{ arrow('vendor') }}</th>
            <th class="sortable" @click="sort('last_seen')">Vu{{ arrow('last_seen') }}</th>
            <th class="sortable" @click="sort('first_seen')">Découvert{{ arrow('first_seen') }}</th>
            <th class="sortable" @click="sort('source')">Découvert par{{ arrow('source') }}</th>
            <th></th>
          </tr></thead>
          <tbody v-for="s in sections" :key="s.key">
            <tr v-if="s.key" class="sec-row"><td :colspan="newRows.length ? 9 : 8">
              <sec-head :label="s.label" :open="isOpen(s)" :up="s.online" :total="s.items.length" :color="s.color"
                    :icon="s.type ? ICONS[s.type] : ''" @toggle="toggleSec(s)">
            <template #badges><span v-if="s.wireless === true" class="badge info">Wi-Fi</span>
              <span v-else-if="s.wireless === false" class="badge">filaire</span></template>
            <button v-if="s.gid && s.sleeping && can('operator')" class="btn sm" @click.stop="wakeGroup(store.groups[s.gid], s.sleeping)">
              <i class="i-power"></i> Réveiller ({{ s.sleeping }})</button>
          </sec-head></td></tr>
            <template v-if="!s.key || isOpen(s)">
            <tr v-for="d in s.items" :key="d.id" class="clickable" @click="open(d)">
              <td v-if="newRows.length" class="sel-cell" @click.stop><label v-if="!d.known"><input type="checkbox" v-model="sel[d.id]" title="Sélectionner" aria-label="Sélectionner"></label></td>
              <td><div class="name-cell">
                <state-icon sm :path="ICONS[typeOf(d)] || ICONS.other" :cls="d.online ? 'up' : 'down'" :title="d.online ? 'En ligne' : 'Hors ligne'"></state-icon>
                <div style="min-width:0">
                  <div class="t"><router-link :to="'/devices/' + d.id" class="row-link" @click.stop>{{ deviceLabel(d) }}</router-link>
                    <span v-if="!d.known" class="badge info">nouveau</span>
                    <span v-if="d.is_self" class="badge">ce Pi</span>
                    <span v-for="gid in d.groups" :key="gid" class="gtag" :style="{ '--g': groupColor(store.groups[gid]) }">{{ store.groups[gid]?.name }}</span></div>
                  <div class="s" v-if="(d.name && d.hostname) || linkOf[d.id]">
                    <template v-if="d.name && d.hostname">{{ shortHost(d.hostname) }}</template>
                    <span v-if="linkOf[d.id]" class="uc-link"><span v-if="linkOf[d.id].wireless" class="lm-bars"><i v-for="i in 4" :key="i" :class="{ on: i <= bars(linkOf[d.id].rssi) }"></i></span><template v-else>⇄ </template>{{ linkOf[d.id].up_name }}</span>
                  </div>
                </div></div></td>
              <td class="mono" style="white-space:nowrap">{{ d.ip }}
                <span v-if="d.ip_count > 1" class="badge" :title="'Cette machine répond sur ' + d.ip_count + ' adresses IP'">+{{ d.ip_count - 1 }}</span></td>
              <td class="mono">{{ d.mac }} <span v-if="d.macs_alt" class="badge" :title="$t('Autres adresses MAC : {0}', d.macs_alt)">+{{ d.macs_alt.split(' ').length }}</span>
                <span v-if="d.random_mac" class="badge" title="Adresse MAC aléatoire (confidentialité)">aléatoire</span></td>
              <td class="muted">{{ d.vendor || '—' }}</td>
              <td class="muted" style="white-space:nowrap">{{ d.online ? 'en ligne' : ago(d.last_seen) }}</td>
              <td class="muted" style="white-space:nowrap">{{ ago(d.first_seen) }}</td>
              <td style="white-space:nowrap"><span class="badge" :class="['src-' + (sourceOf(d) || 'arp')]" :title="SOURCES[sourceOf(d)][1]">{{ SOURCES[sourceOf(d)][0] }}</span>
                <span v-if="d.omada_seen && d.source !== 'omada'" class="badge src-omada" title="Vu aussi par le contrôleur Omada">+ Omada</span></td>
              <td class="actions" @click.stop>
                <button v-if="can('operator')" class="btn ghost icon" :title="d.favorite ? 'Retirer des favoris' : 'Ajouter aux favoris'" @click="toggleFav(d)">{{ d.favorite ? '★' : '☆' }}</button>
                <span v-else-if="d.favorite" class="muted">★</span>
                <button v-if="!d.is_self && can('operator')" class="btn ghost icon" title="Envoyer un Wake-on-LAN" @click="wake(d)"><i class="i-power"></i></button>
              </td>
            </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div v-if="!rows.length" class="empty">Aucun appareil.</div>
    </div>
  </div>`,
  setup() { return { store }; },
};

function descendants(id) {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const d of Object.values(store.devices)) {
      if (d.parent_id && out.has(d.parent_id) && !out.has(d.id)) { out.add(d.id); grew = true; }
    }
  }
  return out;
}

export const DeviceDetail = {
  components: UI_COMPONENTS,
  props: ['id'],
  data: () => ({ d: null, form: {}, saving: false, error: '', mergeId: '' }),
  computed: {
    live() { return store.devices[this.id] || {}; },
    // supprimé pendant que la fiche est ouverte (autre navigateur, purge) : on le dit au lieu d'afficher
    // des données périmées
    gone() { return !!this.d && Object.keys(store.devices).length > 0 && !store.devices[this.id]; },
    gatewayId() { const gw = store.scan?.interface?.gateway; return Object.values(store.devices).find(x => x.ip === gw)?.id; },
    type() { return guessType({ ...this.d, ...this.live }, this.gatewayId); },
    // moniteurs de l'appareil, avec leur état en temps réel (barres, disponibilité)
    mons() { return (this.d?.monitors || []).map(m => ({ ...m, ...(store.monitors[m.id] || {}) })); },
    tiles() {
      const d = this.d, mons = this.mons, down = mons.filter(m => m.enabled && m.status === 0).length;
      const lastOn = d.events.find(e => e.type === 'online');
      const woke = d.wol_log.filter(w => w.result === 1).length;
      return [
        { k: 'state', static: true, text: true, label: 'État', n: d.online ? 'En ligne' : 'Hors ligne', cls: d.online ? 'up' : 'down',
          sub: d.online ? (lastOn ? t('connecté {0}', ago(lastOn.ts)) : '') : t('vu {0}', ago(d.last_seen)) },
        { k: 'mons', label: 'Moniteurs', n: mons.length, cls: down ? 'down' : mons.length ? 'up' : 'muted',
          sub: down ? t('{0} en panne', down) : mons.length ? 'tous en ligne' : 'non surveillé', title: 'Voir les moniteurs' },
        { k: 'wol', label: 'Réveils WoL', n: d.wol_log.length, cls: d.wol_log.length ? 'info' : 'muted', static: !d.wol_log.length,
          sub: d.wol_log.length ? t('{0} réussi(s)', woke) : 'aucun réveil', title: 'Voir les réveils' },
        { k: 'events', label: 'Événements', n: d.events.length, cls: 'muted', static: !d.events.length,
          sub: d.events.length ? t('dernier {0}', ago(d.events[0].ts)) : '', title: "Voir l'historique" },
        { k: 'seen', static: true, text: true, label: 'Découvert', n: dtf(DAY).format(d.first_seen * 1000), cls: 'muted',
          sub: ago(d.first_seen), title: dateTime(d.first_seen) },
      ];
    },
    mergeChoices() {
      return Object.values(store.devices).filter(o => o.id !== Number(this.id) && !o.is_self)
        .sort((a, b) => deviceLabel(a).localeCompare(deviceLabel(b)));
    },
    parentChoices() {
      const exclude = descendants(Number(this.id));
      return Object.values(store.devices).filter(d => !exclude.has(d.id)).sort((a, b) => ipKey(a.ip) - ipKey(b.ip));
    },
  },
  watch: {
    id: { immediate: true, handler() { this.load(); } },
    // changement en temps réel : état, IP et événements rafraîchis sans toucher à la saisie en cours
    'live.online'() { this.load(true); },
    'live.ip'() { this.load(true); },
  },
  methods: {
    deviceLabel, ago, dateTime, statusOf, can, groupColor, pct, ms,
    pick(k) { this.$refs[k]?.scrollIntoView({ behavior: 'smooth', block: 'start' }); },
    monIcon: m => MONITOR_ICONS[m.type] || MONITOR_ICONS.ping,
    monCls: m => !m.enabled ? '' : (statusOf(m).cls || '') + (m.status === 0 ? ' alert' : ''),
    async merge(o) {
      if (!o || !confirm(t('Fusionner « {0} » ({1}) dans cet appareil ? Sa fiche sera supprimée ; son adresse MAC, son historique, ses moniteurs et ses groupes seront repris ici.',
                          [deviceLabel(o), o.mac]))) return;
      try {
        await api(`/devices/${this.id}/merge`, { method: 'POST', body: { other: o.id } });
        toast('Appareils fusionnés', 'up'); this.mergeId = ''; await this.load();
      } catch (e) { toast(e.message, 'down'); }
    },
    async primaryMac(mac) {
      try { await api(`/devices/${this.id}/primary-mac`, { method: 'POST', body: { mac } }); await this.load(); }
      catch (e) { toast(e.message, 'down'); }
    },
    async detachMac(mac) {
      if (!confirm(t('Détacher {0} ? Vue de nouveau sur le réseau, elle redeviendra un appareil à part.', mac))) return;
      try { await api(`/devices/${this.id}/macs/${encodeURIComponent(mac)}`, { method: 'DELETE' }); await this.load(); }
      catch (e) { toast(e.message, 'down'); }
    },
    async toggleFav() {
      try {
        await api(`/devices/${this.id}`, { method: 'PATCH', body: { favorite: !this.d.favorite } });
        this.d.favorite = !this.d.favorite;
      } catch (e) { toast(e.message, 'down'); }
    },
    toggleGroup(id) {
      const i = this.form.groups.indexOf(id);
      i >= 0 ? this.form.groups.splice(i, 1) : this.form.groups.push(id);
    },
    ev: t => EVENT_INFO[t] || { icon: '•', label: t },
    async load(keepForm = false) {
      try {
        this.d = await api(`/devices/${this.id}`);
        if (keepForm && Object.keys(this.form).length) return;
        this.form = { name: this.d.name || '', notes: this.d.notes || '', known: !!this.d.known,
                      groups: [...this.d.groups], parent_id: this.d.parent_id || '', port: this.d.port || '', icon: this.d.icon || '' };
      } catch (e) { this.error = e.message; }
    },
    async save() {
      this.saving = true; this.error = '';
      try {
        const body = { ...this.form, name: this.form.name.trim() || null,
                       parent_id: this.form.parent_id ? Number(this.form.parent_id) : null, port: this.form.port.trim() || null,
                       icon: this.form.icon || null };
        if (!can('admin')) delete body.groups;
        await api(`/devices/${this.id}`, { method: 'PATCH', body });
        toast('Appareil enregistré', 'up');
        await this.load();
      } catch (e) { this.error = e.message; }
      this.saving = false;
    },
    async wake() { try { await api(`/devices/${this.id}/wake`, { method: 'POST' }); this.load(); } catch (e) { toast(e.message, 'down'); } },
    async remove() {
      if (!confirm("Supprimer cet appareil ? Il réapparaîtra comme nouveau s'il est de nouveau détecté.")) return;
      await api(`/devices/${this.id}`, { method: 'DELETE' });
      this.$router.push('/devices');
    },
    monitor() {
      this.$router.push({ path: '/monitors/new', query: { device: this.id } });
    },
  },
  template: `
  <div v-if="d">
    <div v-if="gone" class="error-box" style="margin-bottom:14px">Cet appareil vient d'être supprimé.
      <router-link to="/devices" style="color:inherit;font-weight:600">Retour à la liste</router-link></div>
    <div class="page-head">
      <router-link to="/devices" class="btn ghost icon">←</router-link>
      <state-icon :path="ICONS[type] || ICONS.other" :cls="d.online ? 'up' : 'down'" :title="d.online ? 'En ligne' : 'Hors ligne'"></state-icon>
      <h1>{{ deviceLabel(d) }}</h1>
      <button v-if="can('operator')" class="btn ghost icon" :class="{ 'is-fav': d.favorite }"
              :title="d.favorite ? 'Retirer des favoris' : 'Ajouter aux favoris'" @click="toggleFav">{{ d.favorite ? '★' : '☆' }}</button>
      <span v-else-if="d.favorite" class="is-fav" title="Favori">★</span>
      <span v-if="!d.known" class="badge info">non reconnu</span>
      <span v-if="d.is_self" class="badge">ce Pi</span>
      <span v-for="gid in d.groups" :key="gid" class="gtag" :style="{ '--g': groupColor(store.groups[gid]) }">{{ store.groups[gid]?.name }}</span>
      <div class="actions" v-if="can('operator')">
        <button v-if="!d.is_self" class="btn" @click="wake"><i class="i-power"></i> Réveiller</button>
        <button class="btn" @click="monitor">+ Surveiller</button>
        <button class="btn danger" @click="remove">Supprimer</button>
      </div>
    </div>
    <p class="muted detail-sub">
      <span>{{ TYPES[type] }}</span><span class="mono">{{ d.ip || '—' }}</span><span class="mono">{{ d.mac }}</span>
      <span v-if="d.vendor">{{ d.vendor }}</span></p>

    <kpi-bar :tiles="tiles" @pick="pick"></kpi-bar>

    <div class="grid two-col">
      <div class="grid">
        <div class="card">
          <div class="card-head"><h2>Identité</h2></div>
          <div class="card-pad">
          <dl class="kv">
            <dt>{{ d.ips && d.ips.length > 1 ? 'Adresses IP' : 'Adresse IP' }}</dt>
            <dd class="mono">
              <template v-if="d.ips && d.ips.length > 1">
                <div v-for="i in d.ips" :key="i.ip">{{ i.ip }}
                  <span v-if="i.ip === d.ip" class="badge info">principale</span>
                  <span class="muted small" style="font-family:inherit"> · vue {{ ago(i.last_seen) }}</span></div>
              </template>
              <template v-else>{{ d.ip || '—' }}</template></dd>
            <dt>{{ d.macs && d.macs.length ? 'Adresses MAC' : 'Adresse MAC' }}</dt>
            <dd class="mono">
              <div>{{ d.mac }} <span v-if="d.random_mac" class="badge">aléatoire</span>
                <span v-if="d.macs && d.macs.length" class="badge info" title="Adresse utilisée pour le Wake-on-LAN">principale</span></div>
              <div v-for="x in d.macs || []" :key="x.mac" class="mac-alt">{{ x.mac }}
                <span class="mac-meta"> · vue {{ ago(x.last_seen) }}
                <template v-if="can('operator')">
                  <button type="button" class="link-btn" @click="primaryMac(x.mac)" title="Utiliser cette adresse pour le Wake-on-LAN">en faire la principale</button>
                  <button type="button" class="link-btn danger" @click="detachMac(x.mac)">détacher</button></template></span></div></dd>
            <dt>Nom d'hôte</dt><dd>{{ d.hostname || '—' }}</dd>
            <dt>Fabricant</dt><dd>{{ d.vendor || (d.random_mac ? 'Masqué (MAC aléatoire)' : 'Inconnu') }}</dd>
            <dt>Branché sur</dt><dd>
              <router-link v-if="d.parent_id && store.devices[d.parent_id]" :to="'/devices/' + d.parent_id" class="row-link" style="color:var(--accent)">{{ deviceLabel(store.devices[d.parent_id]) }}</router-link>
              <span v-else class="muted">non précisé</span>
              <span v-if="d.port" class="badge" style="margin-left:6px">{{ d.port }}</span></dd>
            <dt>Découvert par</dt><dd><span class="badge" :class="['src-' + (sourceOf(d) || 'arp')]">{{ SOURCES[sourceOf(d)][0] }}</span>
              <span class="muted small"> · {{ SOURCES[sourceOf(d)][1] }}</span></dd>
            <template v-if="d.omada_seen"><dt>Contrôleur Omada</dt><dd>vu {{ ago(d.omada_seen) }}</dd></template>
            <template v-if="!can('operator') && d.notes"><dt>Notes</dt><dd style="white-space:pre-wrap">{{ d.notes }}</dd></template>
          </dl>
          <div v-for="h in (can('operator') ? d.merge_hints || [] : [])" :key="h.id" class="note merge-hint">
            <b>Même machine ?</b> « {{ deviceLabel(h) }} » ({{ h.mac }}) a utilisé la même adresse IP avec le même nom d'hôte :
            sans doute la même machine vue par une autre interface (Wi-Fi et câble, bond).
            <div><button type="button" class="btn sm primary" @click="merge(h)">Fusionner ici</button></div></div>
          <details v-if="can('operator')" class="merge-box">
            <summary>Fusionner avec un autre appareil…</summary>
            <p class="muted small">L'autre appareil disparaît : son adresse MAC devient une adresse secondaire de celui-ci, et
              son historique, ses adresses IP, ses moniteurs et ses groupes sont repris ici.</p>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <select v-model="mergeId" style="flex:1;min-width:220px">
                <option value="">— Choisir l'appareil —</option>
                <option v-for="o in mergeChoices" :key="o.id" :value="o.id">{{ deviceLabel(o) }} — {{ o.ip || '—' }} — {{ o.mac }}</option>
              </select>
              <button type="button" class="btn" :disabled="!mergeId" @click="merge(store.devices[mergeId])">Fusionner</button>
            </div></details>
          </div>
        </div>
        <form v-if="can('operator')" class="card" @submit.prevent="save">
          <div class="card-head"><h2>Personnaliser</h2></div>
          <div class="card-pad form">
          <label class="field"><span>Nom</span><input type="text" v-model="form.name" :placeholder="d.hostname || 'ex. PC du bureau'"></label>
          <label class="field"><span>Notes</span><textarea v-model="form.notes"></textarea></label>
          <label class="check"><input type="checkbox" v-model="form.known"> Appareil connu (ne plus le signaler comme nouveau)</label>
          <div class="form-grid">
            <label class="field"><span>Branché sur</span>
              <select v-model="form.parent_id">
                <option value="">— non précisé —</option>
                <option v-for="p in parentChoices" :key="p.id" :value="p.id">{{ deviceLabel(p) }} — {{ p.ip || p.mac }}</option>
              </select>
              <span class="hint">Box, switch ou borne Wi-Fi : sert à dessiner la <router-link to="/map" style="color:var(--accent)">carte du réseau</router-link>.</span></label>
            <label class="field"><span>Type d'appareil</span>
              <select v-model="form.icon">
                <option value="">Automatique ({{ TYPES[guessType({ ...d, icon: null }, gatewayId)] }})</option>
                <option v-for="(l, k) in TYPES" :key="k" :value="k">{{ l }}</option>
              </select>
              <span class="hint">Pictogramme du schéma réseau.</span></label>
            <label class="field"><span>Port / SSID (facultatif)</span><input type="text" v-model="form.port" maxlength="40" placeholder="ex. port 4, Wi-Fi 5 GHz"></label>
          </div>
          <div v-if="can('admin')" class="field"><span>Groupes</span>
            <div class="chips">
              <button v-for="g in Object.values(store.groups)" :key="g.id" type="button" class="chip gchip"
                :class="{ active: form.groups.includes(g.id) }" :style="{ '--g': groupColor(g) }" @click="toggleGroup(g.id)">
                {{ form.groups.includes(g.id) ? '✓ ' : '' }}{{ g.name }}</button>
              <router-link to="/groups/new" class="chip">+ Nouveau groupe</router-link>
            </div></div>
          <div v-if="error" class="error-box">{{ error }}</div>
          <div class="form-foot"><button class="btn primary" :disabled="saving">Enregistrer</button></div>
          </div>
        </form>
      </div>
      <div class="grid">
        <div class="card" ref="mons">
          <div class="card-head"><h2>Moniteurs</h2>
            <button v-if="can('operator') && mons.length" class="btn sm" style="margin-left:auto" @click="monitor">+ Ajouter</button></div>
          <div v-if="!mons.length" class="empty">Cet appareil n'est pas surveillé.<br>
            <button v-if="can('operator')" class="btn sm primary" style="margin-top:10px" @click="monitor">Créer un moniteur</button></div>
          <div class="mon-list">
            <router-link v-for="m in mons" :key="m.id" :to="'/monitors/' + m.id" class="mon-row mrow stack" :class="{ off: !m.enabled }">
              <state-icon sm :path="monIcon(m)" :cls="monCls(m)" :title="statusOf(m).label"></state-icon>
              <div class="info"><div class="t">{{ m.name }} <span v-if="m.wol_enabled" class="badge info">WoL</span></div>
                <div class="s">{{ statusOf(m).label }} · {{ MONITOR_LABELS[m.type] || m.type }}</div></div>
              <beats v-if="m.beats" :beats="m.beats" :max="20"></beats>
              <span class="pct" :class="m.enabled ? (statusOf(m).cls || 'unknown') : 'unknown'" title="Disponibilité sur 24 h">{{ pct(m.uptime_24h) }}</span>
            </router-link>
          </div>
        </div>
        <div class="card" ref="events">
          <div class="card-head"><h2>Historique</h2></div>
          <div v-if="!d.events.length" class="empty">Aucun événement enregistré.</div>
          <ul class="feed" style="max-height:420px;overflow:auto">
            <li v-for="e in d.events" :key="'e' + e.id">
              <span class="ic" :class="e.type">{{ ev(e.type).icon }}</span>
              <div class="body">{{ ev(e.type).label }}<div class="muted small" v-if="e.detail">{{ e.detail }}</div></div>
              <span class="when" :title="dateTime(e.ts)">{{ ago(e.ts) }}</span>
            </li>
          </ul>
        </div>
        <div class="card" v-if="d.wol_log.length" ref="wol">
          <div class="card-head"><h2>Réveils WoL</h2></div>
          <ul class="feed">
            <li v-for="w in d.wol_log" :key="'w' + w.id">
              <span class="ic"><i class="i-power"></i></span>
              <div class="body">{{ w.trigger }}<div class="muted small">{{ w.result === 1 ? 'Réveil réussi' : w.result === 0 ? 'Sans effet' : 'En attente / non vérifié' }}</div></div>
              <span class="when">{{ ago(w.ts) }}</span>
            </li>
          </ul>
        </div>
      </div>
    </div>
  </div>
  <div v-else-if="error" class="error-box">{{ error }}</div>`,
  setup() { return { store, TYPES, ICONS, guessType, SOURCES, sourceOf, MONITOR_LABELS }; },
};
