import { api, store, can, deviceLabel, shortHost, ipKey, toast, groupColor, GROUP_COLORS, freeGroupColor } from '../store.js';

// ======================================================================= liste
export const GroupsList = {
  computed: {
    groups() {
      return Object.values(store.groups).sort((a, b) => a.name.localeCompare(b.name)).map(g => {
        const devs = g.device_ids.map(id => store.devices[id]).filter(Boolean)
          .sort((a, b) => ipKey(a.ip) - ipKey(b.ip));
        return { ...g, devs, online: devs.filter(d => d.online).length,
                 sleeping: devs.filter(d => !d.online && !d.is_self).length };
      });
    },
    ungrouped() { return Object.values(store.devices).filter(d => !d.groups?.length).length; },
  },
  methods: {
    can, deviceLabel, groupColor,
    async wake(g) {
      if (!confirm(`Envoyer un Wake-on-LAN aux ${g.sleeping} machine(s) hors ligne du groupe « ${g.name} » ?`)) return;
      try {
        const r = await api(`/groups/${g.id}/wake`, { method: 'POST' });
        toast(`${r.sent} paquet(s) magique(s) envoyé(s) au groupe ${g.name}`, 'up');
      } catch (e) { toast(e.message, 'down'); }
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Groupes de machines</h1>
      <div class="actions"><router-link v-if="can('admin')" to="/groups/new" class="btn primary">+ Nouveau groupe</router-link></div></div>

    <div v-if="!groups.length" class="card empty">
      <template v-if="can('admin')">Aucun groupe pour l'instant.<br>
        Les groupes servent à classer les machines (bureau, serveurs, salle informatique…), à les réveiller
        toutes d'un coup et à limiter ce que chaque utilisateur voit.<br>
        <router-link to="/groups/new" class="btn sm primary" style="margin-top:12px">Créer un groupe</router-link></template>
      <template v-else>Aucun groupe ne vous est attribué.</template>
    </div>

    <div class="group-grid">
      <div v-for="g in groups" :key="g.id" class="card group-card" :style="{ '--g': groupColor(g) }">
        <div class="card-head">
          <span class="swatch"></span>
          <h2>{{ g.name }}</h2>
          <span class="muted small" style="margin-left:auto">{{ g.online }} / {{ g.devs.length }} en ligne</span>
          <router-link v-if="can('admin')" :to="'/groups/' + g.id + '/edit'" class="btn ghost icon" title="Modifier le groupe">✎</router-link>
        </div>
        <div class="card-pad">
          <p v-if="g.description" class="muted" style="margin:0 0 12px">{{ g.description }}</p>
          <div v-if="!g.devs.length" class="muted small">Aucune machine dans ce groupe.</div>
          <div class="member-list">
            <router-link v-for="d in g.devs.slice(0, 12)" :key="d.id" :to="'/devices/' + d.id" class="member">
              <span class="dot" :class="d.online ? 'up' : 'down'"></span>{{ deviceLabel(d) }}</router-link>
            <router-link v-if="g.devs.length > 12" :to="{ path: '/devices', query: { group: g.id } }" class="member muted">
              + {{ g.devs.length - 12 }} autres</router-link>
          </div>
          <p v-if="can('admin') && g.user_ids" class="muted small" style="margin:12px 0 0">
            {{ g.user_ids.length ? 'Accès restreint attribué à ' + g.user_ids.length + ' utilisateur(s)' : 'Attribué à aucun utilisateur restreint' }}</p>
        </div>
        <div class="card-foot">
          <router-link :to="{ path: '/devices', query: { group: g.id } }" class="btn sm">Voir les machines</router-link>
          <button v-if="can('operator')" class="btn sm" :disabled="!g.sleeping" @click="wake(g)"
            :title="g.sleeping ? '' : 'Toutes les machines sont en ligne'"><i class="i-power"></i> Réveiller ({{ g.sleeping }})</button>
        </div>
      </div>
    </div>
    <p v-if="can('admin') && groups.length && ungrouped" class="muted small" style="margin-top:14px">
      {{ ungrouped }} machine(s) ne sont dans aucun groupe.
      <router-link :to="{ path: '/devices', query: { group: 'none' } }" style="color:var(--accent)">Les voir</router-link></p>
  </div>`,
};

// ======================================================================= formulaire
export const GroupForm = {
  props: ['id'],
  data: () => ({ f: { name: '', color: GROUP_COLORS[0], description: '' }, members: new Set(), q: '',
                 onlySelected: false, error: '', saving: false, GROUP_COLORS }),
  computed: {
    devices() {
      const q = this.q.trim().toLowerCase();
      return Object.values(store.devices)
        .filter(d => !this.onlySelected || this.members.has(d.id))
        .filter(d => !q || [d.name, d.hostname, d.ip, d.mac, d.vendor].some(v => v && v.toLowerCase().includes(q)))
        .sort((a, b) => ipKey(a.ip) - ipKey(b.ip));
    },
  },
  created() {
    const g = this.id && store.groups[this.id];
    if (this.id && !g) { this.error = 'Groupe introuvable'; return; }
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
      if (!confirm(`Supprimer le groupe « ${this.f.name} » ? Les machines ne sont pas supprimées, et les utilisateurs limités à ce groupe n'y auront plus accès.`)) return;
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
      <button class="btn primary" :disabled="saving">Enregistrer</button>
    </div>
  </form>`,
  setup() { return { store }; },
};
