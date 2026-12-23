import { api, store, can, deviceLabel, shortHost, ipKey, toast, groupColor, GROUP_COLORS, freeGroupColor } from '../store.js';
import { tn } from '../i18n.js';
import { UI_COMPONENTS, loadPrefs, savePrefs } from '../ui.js';
import { ICONS, guessType } from './diagram.js';

// ======================================================================= liste
const GROUP_VIEWS = [['cards', '▦ Cartes', 'Affichage en cartes'], ['table', '☰ Tableau', 'Affichage en tableau']];
const GROUPS_PREFS = 'wolw-groups';

export const GroupsList = {
  components: UI_COMPONENTS,
  data: () => ({ q: '', filter: 'all', prefs: loadPrefs(GROUPS_PREFS, { mode: 'cards' }), GROUP_VIEWS, ICONS }),
  computed: {
    all() {
      return Object.values(store.groups).sort((a, b) => a.name.localeCompare(b.name)).map(g => {
        const devs = g.device_ids.map(id => store.devices[id]).filter(Boolean)
          .sort((a, b) => ipKey(a.ip) - ipKey(b.ip));
        return { ...g, devs, online: devs.filter(d => d.online).length,
                 sleeping: devs.filter(d => !d.online && !d.is_self).length };
      });
    },
    groups() {
      const q = this.q.trim().toLowerCase();
      return this.all.filter(g => (this.filter !== 'sleeping' || g.sleeping) && (this.filter !== 'online' || (g.devs.length && !g.sleeping))
        && (!q || [g.name, g.description, ...g.devs.map(deviceLabel)].some(v => v && v.toLowerCase().includes(q))));
    },
    ungrouped() { return Object.values(store.devices).filter(d => !d.groups?.length).length; },
    gatewayId() { const gw = store.scan?.interface?.gateway; return Object.values(store.devices).find(x => x.ip === gw)?.id; },
    tiles() {
      const total = Object.keys(store.devices).length, grouped = total - this.ungrouped;
      const sleeping = this.all.filter(g => g.sleeping).length;
      const t = [
        { k: 'all', label: 'Groupes', n: this.all.length, cls: '' },
        { k: 'online', label: 'Tout en ligne', n: this.all.filter(g => g.devs.length && !g.sleeping).length, cls: 'up' },
        { k: 'sleeping', label: 'Avec des machines hors ligne', n: sleeping, cls: sleeping ? 'pending' : '' },
        { k: 'grouped', label: 'Machines classées', n: grouped, suffix: ` / ${total}`, cls: 'info', bar: total ? Math.round(100 * grouped / total) : 0 },
      ];
      if (can('admin')) t.push({ k: 'none', label: 'Sans groupe', n: this.ungrouped, cls: this.ungrouped ? 'muted' : '', sub: this.ungrouped ? 'Voir dans Réseau →' : '' });
      return t;
    },
  },
  watch: { prefs: { deep: true, handler(p) { savePrefs(GROUPS_PREFS, p); } } },
  methods: {
    can, deviceLabel, groupColor,
    pick(k) {
      if (k === 'none') this.$router.push({ path: '/devices', query: { group: 'none' } });
      else if (k === 'grouped') this.$router.push('/devices');
      else this.filter = this.filter === k && k !== 'all' ? 'all' : k;
    },
    typeOf(d) { return guessType(d, this.gatewayId); },
    pctOn(g) { return g.devs.length ? 100 * g.online / g.devs.length : 0; },
    async wake(g) {
      if (!confirm(tn`Envoyer un Wake-on-LAN aux ${g.sleeping} machine(s) hors ligne du groupe « ${g.name} » ?`)) return;
      try {
        const r = await api(`/groups/${g.id}/wake`, { method: 'POST' });
        toast(tn`${r.sent} paquet(s) magique(s) envoyé(s) au groupe ${g.name}`, 'up');
      } catch (e) { toast(e.message, 'down'); }
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Groupes de machines</h1>
      <div class="actions"><router-link v-if="can('admin')" to="/groups/new" class="btn primary">+ Nouveau groupe</router-link></div></div>

    <div v-if="!all.length" class="card empty">
      <template v-if="can('admin')">Aucun groupe pour l'instant.<br>
        Les groupes servent à classer les machines (bureau, serveurs, salle informatique…), à les réveiller
        toutes d'un coup et à limiter ce que chaque utilisateur voit.<br>
        <router-link to="/groups/new" class="btn sm primary" style="margin-top:12px">Créer un groupe</router-link></template>
      <template v-else>Aucun groupe ne vous est attribué.</template>
    </div>

    <template v-else>
    <kpi-bar :tiles="tiles" :active="filter" @pick="pick"></kpi-bar>
    <div class="card list-card">
      <div class="toolbar">
        <input type="search" v-model="q" placeholder="Rechercher (groupe, machine…)">
        <view-toggle v-model="prefs.mode" :options="GROUP_VIEWS"></view-toggle>
      </div>
      <div v-if="!groups.length" class="empty">Aucun groupe.</div>

      <div v-else-if="prefs.mode === 'cards'" class="group-grid ugrid">
        <div v-for="g in groups" :key="g.id" class="group-card ucard" :style="{ '--g': groupColor(g) }">
          <div class="uc-top">
            <span class="g-ic">{{ g.name.slice(0, 1).toUpperCase() }}</span>
            <div class="uc-name"><div class="t">{{ g.name }}</div><div class="s">{{ g.description || '' }}</div></div>
            <router-link v-if="can('admin')" :to="'/groups/' + g.id + '/edit'" class="btn ghost icon" title="Modifier le groupe">✎</router-link>
          </div>
          <div class="g-meter">
            <span class="sec-meter"><i class="m-up" :style="{ width: pctOn(g) + '%' }"></i></span>
            <span class="muted small">{{ g.online }} / {{ g.devs.length }} en ligne</span>
          </div>
          <div v-if="!g.devs.length" class="muted small">Aucune machine dans ce groupe.</div>
          <div class="member-list">
            <router-link v-for="d in g.devs.slice(0, 12)" :key="d.id" :to="'/devices/' + d.id" class="member" :class="{ off: !d.online }">
              <state-icon sm :path="ICONS[typeOf(d)] || ICONS.other" :cls="d.online ? 'up' : 'down'"></state-icon>{{ deviceLabel(d) }}</router-link>
            <router-link v-if="g.devs.length > 12" :to="{ path: '/devices', query: { group: g.id } }" class="member muted">
              + {{ g.devs.length - 12 }} autres</router-link>
          </div>
          <p v-if="can('admin') && g.user_ids" class="muted small" style="margin:0">
            {{ g.user_ids.length ? 'Accès restreint attribué à ' + g.user_ids.length + ' utilisateur(s)' : 'Attribué à aucun utilisateur restreint' }}</p>
          <div class="uc-foot">
            <router-link :to="{ path: '/devices', query: { group: g.id } }" class="btn sm">Voir les machines</router-link>
            <button v-if="can('operator')" class="btn sm" :disabled="!g.sleeping" @click="wake(g)"
              :title="g.sleeping ? '' : 'Toutes les machines sont en ligne'"><i class="i-power"></i> Réveiller ({{ g.sleeping }})</button>
          </div>
        </div>
      </div>

      <div v-else class="table-wrap">
        <table>
          <thead><tr><th>Groupe</th><th>Machines</th><th>En ligne</th><th v-if="can('admin')">Accès</th><th></th></tr></thead>
          <tbody>
            <tr v-for="g in groups" :key="g.id" class="clickable" @click="$router.push({ path: '/devices', query: { group: g.id } })">
              <td><div class="name-cell"><span class="gdot" :style="{ background: groupColor(g) }"></span>
                <div style="min-width:0"><div class="t"><router-link :to="{ path: '/devices', query: { group: g.id } }" class="row-link" @click.stop>{{ g.name }}</router-link></div><div v-if="g.description" class="s">{{ g.description }}</div></div></div></td>
              <td>{{ g.devs.length }}</td>
              <td style="white-space:nowrap"><span class="sec-meter" style="display:inline-flex;vertical-align:middle;margin-right:8px"><i class="m-up" :style="{ width: pctOn(g) + '%' }"></i></span>
                <span class="muted small">{{ g.online }} / {{ g.devs.length }}</span></td>
              <td v-if="can('admin')" class="muted small">{{ g.user_ids?.length ? g.user_ids.length + ' utilisateur(s)' : '—' }}</td>
              <td class="actions" @click.stop>
                <button v-if="can('operator')" class="btn sm" :disabled="!g.sleeping" @click="wake(g)"
                  :title="g.sleeping ? '' : 'Toutes les machines sont en ligne'"><i class="i-power"></i> Réveiller ({{ g.sleeping }})</button>
                <router-link v-if="can('admin')" :to="'/groups/' + g.id + '/edit'" class="btn ghost icon" title="Modifier le groupe">✎</router-link>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    </template>
  </div>`,
};

// ======================================================================= formulaire
export const GroupForm = {
  props: ['id'],
  data: () => ({ f: { name: '', color: GROUP_COLORS[0], description: '' }, members: new Set(), q: '',
                 onlySelected: false, error: '', saving: false, ready: false, GROUP_COLORS }),
  computed: {
    devices() {
      const q = this.q.trim().toLowerCase();
      return Object.values(store.devices)
        .filter(d => !this.onlySelected || this.members.has(d.id))
        .filter(d => !q || [d.name, d.hostname, d.ip, d.mac, d.vendor].some(v => v && v.toLowerCase().includes(q)))
        .sort((a, b) => ipKey(a.ip) - ipKey(b.ip));
    },
  },
  async created() {
    let g = null;
    if (this.id) {
      // relu sur le serveur : les machines ont pu changer depuis le chargement de la page (fusion, autre administrateur)
      try { g = (await api('/groups')).find(x => x.id === Number(this.id)); } catch (e) { this.error = e.message; return; }
      if (!g) { this.error = 'Groupe introuvable'; return; }
      store.groups[g.id] = g;
    }
    this.ready = true;
    if (g) {
      this.f = { name: g.name, color: g.color || GROUP_COLORS[0], description: g.description || '' };
      this.members = new Set(g.device_ids);
      this.onlySelected = g.device_ids.length > 0;
    } else {
      this.f.color = freeGroupColor(store.groups);
    }
  },
  methods: {
    deviceLabel, shortHost, groupColor,
    // groupes (autres que celui-ci) qui utilisent déjà cette couleur
    usedBy(c) {
      return Object.values(store.groups).filter(g => g.id !== Number(this.id) && (g.color || '').toLowerCase() === c).map(g => g.name);
    },
    swatchTitle(c) {
      const names = this.usedBy(c);
      return names.length ? `${c} — déjà utilisée : ${names.join(', ')}` : c;
    },
    toggle(id) {
      const s = new Set(this.members);
      s.has(id) ? s.delete(id) : s.add(id);
      this.members = s;
    },
    selectShown(on) {
      const s = new Set(this.members);
      this.devices.forEach(d => on ? s.add(d.id) : s.delete(d.id));
      this.members = s;
    },
    async save() {
      this.error = ''; this.saving = true;
      const body = { ...this.f, description: this.f.description.trim() || null, device_ids: [...this.members] };
      try {
        const g = await api(this.id ? `/groups/${this.id}` : '/groups', { method: this.id ? 'PUT' : 'POST', body });
        store.groups[g.id] = g;
        toast('Groupe enregistré', 'up');
        this.$router.push('/groups');
      } catch (e) { this.error = e.message; }
      this.saving = false;
    },
    async remove() {
      if (!confirm(tn`Supprimer le groupe « ${this.f.name} » ? Les machines ne sont pas supprimées, et les utilisateurs limités à ce groupe n'y auront plus accès.`)) return;
      await api(`/groups/${this.id}`, { method: 'DELETE' });
      delete store.groups[this.id];
      this.$router.push('/groups');
    },
  },
  template: `
  <form class="form" @submit.prevent="save" style="max-width:900px">
    <div class="page-head">
      <router-link to="/groups" class="btn ghost icon">←</router-link>
      <h1>{{ id ? 'Modifier le groupe' : 'Nouveau groupe' }}</h1>
      <div class="actions"><button v-if="id" type="button" class="btn danger" @click="remove">Supprimer le groupe</button></div>
    </div>
    <fieldset>
      <legend>Groupe</legend>
      <div class="form">
        <div class="form-grid">
          <label class="field"><span>Nom</span><input type="text" v-model="f.name" maxlength="60" required placeholder="ex. Salle informatique"></label>
          <div class="field"><span>Couleur</span>
            <div class="swatches">
              <button v-for="c in GROUP_COLORS" :key="c" type="button" class="swatch-btn"
                :class="{ active: f.color === c, used: usedBy(c).length }"
                :style="{ background: c }" :title="swatchTitle(c)" @click="f.color = c"></button>
              <label class="swatch-custom" :class="{ active: !GROUP_COLORS.includes(f.color) }" title="Autre couleur…"
                :style="!GROUP_COLORS.includes(f.color) ? { background: f.color } : {}">
                <input type="color" v-model="f.color"><span v-if="GROUP_COLORS.includes(f.color)">+</span></label>
            </div>
            <span class="hint">Les couleurs marquées d'un point sont déjà utilisées par un autre groupe.</span></div>
        </div>
        <label class="field"><span>Description (facultatif)</span><input type="text" v-model="f.description" maxlength="500"></label>
      </div>
    </fieldset>
    <fieldset>
      <legend>Machines ({{ members.size }})</legend>
      <div class="toolbar" style="padding:0 0 12px;border:none">
        <input type="search" v-model="q" placeholder="Rechercher (nom, IP, MAC, fabricant…)">
        <label class="check"><input type="checkbox" v-model="onlySelected"> Seulement les machines du groupe</label>
        <div style="margin-left:auto;display:flex;gap:6px">
          <button type="button" class="btn sm" @click="selectShown(true)">Tout cocher</button>
          <button type="button" class="btn sm" @click="selectShown(false)">Tout décocher</button>
        </div>
      </div>
      <div class="pick-list">
        <label v-for="d in devices" :key="d.id" class="pick" :class="{ on: members.has(d.id) }">
          <input type="checkbox" :checked="members.has(d.id)" @change="toggle(d.id)">
          <span class="dot" :class="d.online ? 'up' : 'down'"></span>
          <span class="t">{{ deviceLabel(d) }}<span v-if="d.name && d.hostname" class="muted small"> · {{ shortHost(d.hostname) }}</span></span>
          <span class="mono muted small">{{ d.ip }}</span>
          <span class="mono muted small hide-sm">{{ d.mac }}</span>
          <span class="tags">
            <span v-for="gid in (d.groups || []).filter(x => x != id)" :key="gid" class="gtag"
              :style="{ '--g': groupColor(store.groups[gid]) }">{{ store.groups[gid]?.name }}</span></span>
        </label>
        <div v-if="!devices.length" class="empty">Aucune machine.</div>
      </div>
      <p class="hint muted small" style="margin:10px 0 0">Une machine peut appartenir à plusieurs groupes.</p>
    </fieldset>
    <div v-if="error" class="error-box">{{ error }}</div>
    <div class="form-foot">
      <router-link to="/groups" class="btn">Annuler</router-link>
      <button class="btn primary" :disabled="saving || !ready">Enregistrer</button>
    </div>
  </form>`,
  setup() { return { store }; },
};
