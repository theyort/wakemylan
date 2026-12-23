import { api, store, ROLES, ago, toast, groupColor } from '../store.js';
import { t, tn } from '../i18n.js';
import { UI_COMPONENTS } from '../ui.js';

const ROLE_CLS = { admin: 'info', operator: 'up', viewer: '' };

const EMPTY = () => ({ username: '', password: '', password2: '', role: 'operator', all_devices: true, group_ids: [] });

export default {
  components: UI_COMPONENTS,
  data: () => ({ users: [], editing: null, f: EMPTY(), error: '', saving: false, ROLES, ROLE_CLS, q: '', filter: 'all' }),
  computed: {
    rows() {
      const q = this.q.trim().toLowerCase();
      return this.users.filter(u => (this.filter === 'all' || (this.filter === 'nomfa' ? !u.totp_enabled
          : this.filter === 'online' ? u.sessions > 0 : u.role === this.filter))
        && (!q || [u.username, ROLES[u.role]?.label, this.scopeLabel(u)].some(v => v && v.toLowerCase().includes(q))));
    },
    tiles() {
      const a = this.users.length, n = r => this.users.filter(u => u.role === r).length;
      const mfa = this.users.filter(u => u.totp_enabled).length, on = this.users.filter(u => u.sessions > 0).length;
      const sess = this.users.reduce((s, u) => s + (u.sessions || 0), 0);
      return [
        { k: 'all', label: 'Utilisateurs', n: a, cls: '' },
        { k: 'admin', label: 'Administrateurs', n: n('admin'), cls: 'info' },
        { k: 'operator', label: 'Opérateurs', n: n('operator'), cls: 'up' },
        { k: 'viewer', label: 'Lecteurs', n: n('viewer'), cls: 'muted' },
        { k: 'online', label: 'Connectés', n: on, cls: on ? 'up' : '', sub: sess ? t('{0} session(s) ouverte(s)', sess) : '' },
        { k: 'nomfa', label: 'Sans MFA', n: a - mfa, cls: a - mfa ? 'pending' : '', bar: a ? Math.round(100 * mfa / a) : 0,
          sub: t('{0} % protégés par la MFA', a ? Math.round(100 * mfa / a) : 0) },
      ];
    },
    groups() { return Object.values(store.groups).sort((a, b) => a.name.localeCompare(b.name)); },
    isNew() { return this.editing === 'new'; },
    isSelf() { return this.editing && this.editing !== 'new' && this.editing === store.user?.id; },
  },
  async created() { await this.load(); },
  methods: {
    async resetMfa(u) {
      if (!confirm(tn`Réinitialiser la vérification en deux étapes de « ${u.username} » ? Ses sessions seront fermées ; il pourra se reconnecter avec son seul mot de passe (et devra reconfigurer la MFA si elle est obligatoire).`)) return;
      try { await api(`/users/${u.id}/mfa/reset`, { method: 'POST' }); toast('MFA réinitialisée', 'up'); await this.load(); }
      catch (e) { toast(e.message, 'down'); }
    },
    ago, groupColor,
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    async load() { this.users = await api('/users'); },
    scopeLabel(u) {
      if (u.role === 'admin' || u.all_devices) return 'Toutes les machines';
      if (!u.group_ids.length) return 'Aucune machine';
      return u.group_ids.map(id => store.groups[id]?.name).filter(Boolean).join(', ');
    },
    edit(u) {
      this.error = '';
      if (u) {
        this.editing = u.id;
        this.f = { username: u.username, password: '', password2: '', role: u.role, all_devices: !!u.all_devices, group_ids: [...u.group_ids] };
      } else {
        this.editing = 'new'; this.f = EMPTY();
      }
      this.$nextTick(() => this.$refs.editor?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }));
    },
    toggleGroup(id) {
      const i = this.f.group_ids.indexOf(id);
      i >= 0 ? this.f.group_ids.splice(i, 1) : this.f.group_ids.push(id);
    },
    async save() {
      this.error = '';
      if (this.f.password !== this.f.password2) { this.error = 'Les mots de passe ne correspondent pas'; return; }
      if (this.f.role !== 'admin' && !this.f.all_devices && !this.f.group_ids.length) {
        this.error = 'Choisissez au moins un groupe, ou donnez accès à toutes les machines'; return;
      }
      this.saving = true;
      const body = { username: this.f.username, password: this.f.password || null, role: this.f.role,
                     all_devices: this.f.all_devices, group_ids: this.f.group_ids };
      try {
        await api(this.isNew ? '/users' : `/users/${this.editing}`, { method: this.isNew ? 'POST' : 'PUT', body });
        toast(this.isNew ? tn`Utilisateur ${this.f.username} créé` : 'Utilisateur enregistré', 'up');
        this.editing = null;
        await this.load();
      } catch (e) { this.error = e.message; }
      this.saving = false;
    },
    async remove(u) {
      if (!confirm(tn`Supprimer l'utilisateur « ${u.username} » ? Ses sessions ouvertes seront fermées.`)) return;
      try {
        await api(`/users/${u.id}`, { method: 'DELETE' });
        if (this.editing === u.id) this.editing = null;
        await this.load();
      } catch (e) { toast(e.message, 'down'); }
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Utilisateurs</h1>
      <div class="actions"><button class="btn primary" @click="edit(null)">+ Nouvel utilisateur</button></div></div>

    <kpi-bar v-if="users.length" :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div class="card list-card" style="margin-bottom:16px">
      <div class="toolbar"><input type="search" v-model="q" placeholder="Rechercher…"></div>
      <div v-if="!rows.length" class="empty">Aucun utilisateur ne correspond.</div>
      <div v-else class="table-wrap">
        <table>
          <thead><tr><th>Identifiant</th><th>Rôle</th><th>Machines accessibles</th><th>MFA</th><th>Créé</th><th></th></tr></thead>
          <tbody>
            <tr v-for="u in rows" :key="u.id" class="clickable" :class="{ selected: editing === u.id }" @click="edit(u)">
              <td><div class="user-cell"><span class="u-av" :class="ROLE_CLS[u.role]">{{ u.username.slice(0, 1).toUpperCase() }}<i v-if="u.sessions" class="u-on"></i></span>
                <div><b>{{ u.username }}</b> <span v-if="u.id === store.user?.id" class="badge">vous</span>
                <div class="muted small">{{ u.sessions ? t('{0} session(s) ouverte(s)', u.sessions) : 'aucune session ouverte' }}</div></div></div></td>
              <td><span class="badge" :class="ROLE_CLS[u.role]">{{ ROLES[u.role]?.label }}</span></td>
              <td>
                <template v-if="u.role === 'admin' || u.all_devices"><span class="muted">Toutes les machines</span></template>
                <span v-else-if="!u.group_ids.length" style="color:var(--down)">Aucune machine</span>
                <span v-else class="tags"><span v-for="gid in u.group_ids" :key="gid" class="gtag"
                  :style="{ '--g': groupColor(store.groups[gid]) }">{{ store.groups[gid]?.name }}</span></span>
              </td>
              <td><span class="badge" :class="u.totp_enabled ? 'up' : ''">{{ u.totp_enabled ? 'activée' : '—' }}</span>
                <button v-if="u.totp_enabled && u.id !== store.user?.id" class="btn ghost sm" @click.stop="resetMfa(u)"
                        title="Téléphone perdu : désactive la MFA et ferme les sessions">Réinitialiser</button></td>
              <td class="muted" style="white-space:nowrap">{{ ago(u.created_at) }}</td>
              <td class="actions" @click.stop>
                <button class="btn ghost icon" title="Modifier" @click="edit(u)">✎</button>
                <button v-if="u.id !== store.user?.id" class="btn ghost icon danger" title="Supprimer" @click="remove(u)">✕</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <form v-if="editing" ref="editor" class="card card-pad form" @submit.prevent="save">
      <h2>{{ isNew ? 'Nouvel utilisateur' : 'Modifier ' + f.username }}</h2>
      <div class="form-grid">
        <label class="field"><span>Identifiant</span><input type="text" v-model="f.username" required maxlength="64" autocomplete="off"></label>
        <label class="field"><span>{{ isNew ? 'Mot de passe' : 'Nouveau mot de passe' }}</span>
          <input type="password" v-model="f.password" :required="isNew" minlength="8" autocomplete="new-password"
            :placeholder="isNew ? '' : 'Laisser vide pour ne pas changer'">
          <span class="hint">8 caractères minimum.<template v-if="!isNew && !isSelf"> Le changer déconnecte l'utilisateur.</template></span></label>
        <label class="field"><span>Confirmation</span>
          <input type="password" v-model="f.password2" :required="isNew || !!f.password" autocomplete="new-password"></label>
      </div>

      <div class="field"><span>Rôle</span>
        <div class="role-pick">
          <label v-for="(r, k) in ROLES" :key="k" class="role-opt" :class="{ on: f.role === k }">
            <input type="radio" :value="k" v-model="f.role">
            <div><b>{{ r.label }}</b><div class="muted small">{{ r.desc }}</div></div>
          </label>
        </div>
        <span v-if="isSelf && f.role !== 'admin'" class="hint" style="color:var(--pending)">Attention : vous allez perdre vos droits d'administrateur.</span>
      </div>

      <div v-if="f.role !== 'admin'" class="field"><span>Machines accessibles</span>
        <label class="check"><input type="radio" :value="true" v-model="f.all_devices"> Toutes les machines du réseau</label>
        <label class="check"><input type="radio" :value="false" v-model="f.all_devices"> Seulement les machines de certains groupes</label>
        <div v-if="!f.all_devices" style="margin:6px 0 0 26px">
          <div v-if="!groups.length" class="note">Aucun groupe n'existe encore.
            <router-link to="/groups/new" style="color:var(--accent)">Créez d'abord un groupe</router-link>.</div>
          <div class="chips">
            <button v-for="g in groups" :key="g.id" type="button" class="chip gchip" :class="{ active: f.group_ids.includes(g.id) }"
              :style="{ '--g': groupColor(g) }" @click="toggleGroup(g.id)">
              {{ f.group_ids.includes(g.id) ? '✓ ' : '' }}{{ g.name }} <span class="muted">{{ g.device_ids.length }}</span></button>
          </div>
          <span class="hint muted small">L'utilisateur ne verra ni ne pourra réveiller que les machines de ces groupes.</span>
        </div>
      </div>

      <div v-if="error" class="error-box">{{ error }}</div>
      <div class="form-foot">
        <button type="button" class="btn" @click="editing = null">Annuler</button>
        <button class="btn primary" :disabled="saving">{{ isNew ? 'Créer' : 'Enregistrer' }}</button>
      </div>
    </form>
  </div>`,
  setup() { return { store, t }; },
};
