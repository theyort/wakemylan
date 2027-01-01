import { api, store, can, dateTime, ago, toast, pickTree } from '../store.js';
import { t, tn } from '../i18n.js';
import { UI_COMPONENTS, UI_ICONS } from '../ui.js';

const DAYS = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim'];
const pad = n => String(n).padStart(2, '0');
// horodatage <-> valeur d'un <input type="datetime-local"> (heure locale)
const toLocal = ts => { const d = new Date(ts * 1000); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const fromLocal = v => v ? new Date(v).getTime() / 1000 : null;

function blank() {
  const now = Math.ceil(Date.now() / 1000 / 900) * 900;           // prochain quart d'heure
  return { id: null, title: '', description: '', active: true, kind: 'once', start: toLocal(now), end: toLocal(now + 3600),
           weekdays: [], start_time: '23:00', end_time: '07:00', all_monitors: false, monitors: [] };
}

// délai avant une date à venir
const until = ts => {
  const s = Math.max(0, ts - store.now);
  if (s < 3600) return t('dans {0} min', Math.max(1, Math.round(s / 60)));
  if (s < 86400) return t('dans {0} h', Math.round(s / 3600));
  return t('dans {0} j', Math.round(s / 86400));
};
// état d’une maintenance, pour le bandeau et le filtre
const stateKey = m => (!m.active ? 'off' : m.active_now ? 'now' : m.over ? 'off' : 'planned');

export default {
  components: UI_COMPONENTS,
  data: () => ({ list: [], f: null, error: '', busy: false, DAYS, q: '', filter: 'all', UI_ICONS }),
  created() { this.load(); },
  computed: {
    monitors() { return pickTree(); },
    unrestricted() { return store.user?.role === 'admin' || !!store.user?.all_devices; },
    rows() {
      const q = this.q.trim().toLowerCase(), order = { now: 0, planned: 1, off: 2 };
      return this.list.filter(m => (this.filter === 'all' || (this.filter === 'recurring' ? m.kind !== 'once' : stateKey(m) === this.filter))
        && (!q || [m.title, m.description, this.targets(m)].some(v => v && v.toLowerCase().includes(q))))
        .sort((a, b) => order[stateKey(a)] - order[stateKey(b)] || (a.next_start || 0) - (b.next_start || 0));
    },
    tiles() {
      const n = k => this.list.filter(m => stateKey(m) === k).length;
      const muted = this.list.reduce((s, m) => s + (m.active_now ? (m.all_monitors ? Object.keys(store.monitors).length : m.monitors.length) : 0), 0);
      return [
        { k: 'all', label: 'Maintenances', n: this.list.length, cls: '' },
        { k: 'now', label: 'En cours', n: n('now'), cls: n('now') ? 'maint' : '', sub: muted ? t('{0} moniteur(s) suspendu(s)', muted) : '' },
        { k: 'planned', label: 'Planifiées', n: n('planned'), cls: 'info' },
        { k: 'recurring', label: 'Récurrentes', n: this.list.filter(m => m.kind !== 'once').length, cls: '' },
        { k: 'off', label: 'Terminées ou désactivées', n: n('off'), cls: 'muted' },
      ];
    },
  },
  methods: {
    can, dateTime, ago, until, stateKey,
    setFilter(k) { this.filter = this.filter === k && k !== 'all' ? 'all' : k; },
    icon(m) { return m.active_now ? UI_ICONS.wrench : m.kind === 'once' ? UI_ICONS.calendar : UI_ICONS.repeat; },
    stCls(m) { return { now: 'maint', planned: 'info', off: '' }[stateKey(m)]; },
    async load() { this.list = await api('/maintenances'); },
    edit(m) {
      this.error = '';
      if (!m) { this.f = blank(); return; }
      this.f = { ...m, active: !!m.active, all_monitors: !!m.all_monitors, weekdays: [...m.weekdays], monitors: [...m.monitors],
                 start: m.start_ts ? toLocal(m.start_ts) : blank().start, end: m.end_ts ? toLocal(m.end_ts) : blank().end,
                 start_time: m.start_time || '23:00', end_time: m.end_time || '07:00' };
    },
    toggleDay(d) {
      const i = this.f.weekdays.indexOf(d);
      i >= 0 ? this.f.weekdays.splice(i, 1) : this.f.weekdays.push(d);
    },
    async save() {
      this.error = ''; this.busy = true;
      const f = this.f;
      const body = { title: f.title, description: f.description || null, active: f.active, kind: f.kind,
                     start_ts: fromLocal(f.start), end_ts: fromLocal(f.end), weekdays: f.weekdays,
                     start_time: f.start_time, end_time: f.end_time, all_monitors: f.all_monitors, monitors: f.monitors };
      try {
        await api(f.id ? `/maintenances/${f.id}` : '/maintenances', { method: f.id ? 'PUT' : 'POST', body });
        toast('Maintenance enregistrée', 'maint');
        this.f = null; await this.load();
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async remove(m) {
      if (!confirm(tn`Supprimer la maintenance « ${m.title} » ?`)) return;
      await api(`/maintenances/${m.id}`, { method: 'DELETE' });
      if (this.f?.id === m.id) this.f = null;
      this.load();
    },
    state(m) {
      if (!m.active) return ['', 'désactivée'];
      if (m.active_now) return ['maint', 'en cours'];
      if (m.over) return ['', 'terminée'];
      return ['info', 'planifiée'];
    },
    targets(m) {
      if (m.all_monitors) return 'tous les moniteurs';
      const names = m.monitors.map(id => store.monitors[id]?.name).filter(Boolean);
      return names.length ? names.join(', ') : `${m.monitors.length} moniteur(s)`;
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Maintenances</h1>
      <div class="actions" v-if="can('operator')"><button class="btn primary" @click="edit(null)">+ Planifier une maintenance</button></div></div>
    <p class="muted" style="margin:-8px 0 18px">Pendant une maintenance, les moniteurs concernés ne sont pas vérifiés, n'envoient
      aucune alerte et le watchdog ne réveille pas la machine. Ces périodes ne comptent pas dans la disponibilité.</p>

    <kpi-bar v-if="list.length" :tiles="tiles" :active="filter" @pick="setFilter"></kpi-bar>
    <div class="grid" :class="{ 'two-col': f }">
      <div class="card list-card">
        <div v-if="list.length" class="toolbar"><input type="search" v-model="q" placeholder="Rechercher…"></div>
        <div v-if="list.length && !rows.length" class="empty">Aucune maintenance.</div>
        <div v-if="!list.length" class="empty">Aucune maintenance planifiée.<br>
          Exemple : une plage « chaque nuit de 23:00 à 07:00 » pour un PC que vous éteignez le soir.</div>
        <div class="mon-list">
          <div v-for="m in rows" :key="m.id" class="mon-row" :class="{ off: stateKey(m) === 'off', selected: f && f.id === m.id }" style="grid-template-columns:auto minmax(0,1fr) auto">
            <state-icon sm :path="icon(m)" :cls="stCls(m)"></state-icon>
            <div class="info">
              <div class="t">{{ m.title }} <span class="badge" :class="state(m)[0]">{{ state(m)[1] }}</span></div>
              <div class="s">{{ m.summary }} · {{ targets(m) }}</div>
              <div class="s" v-if="m.next_start && !m.active_now">Prochaine : {{ dateTime(m.next_start) }} ({{ until(m.next_start) }})</div>
              <div class="s" v-if="m.active_now && m.next_end">Fin prévue : {{ dateTime(m.next_end) }}</div>
            </div>
            <div v-if="can('operator')" style="display:flex;gap:6px">
              <button class="btn sm" @click="edit(m)">✎ Modifier</button>
              <button class="btn sm danger" @click="remove(m)">Supprimer</button>
            </div>
          </div>
        </div>
      </div>

      <form v-if="f" class="card card-pad form" @submit.prevent="save">
        <h2>{{ f.id ? 'Modifier la maintenance' : 'Nouvelle maintenance' }}</h2>
        <label class="field"><span>Titre</span><input type="text" v-model="f.title" placeholder="ex. PC éteint la nuit" required></label>
        <label class="field"><span>Description (facultatif)</span><input type="text" v-model="f.description"
          placeholder="affichée sur la page de statut"></label>
        <div class="chips">
          <button type="button" class="chip" :class="{ active: f.kind === 'once' }" @click="f.kind = 'once'">Ponctuelle</button>
          <button type="button" class="chip" :class="{ active: f.kind === 'daily' }" @click="f.kind = 'daily'">Chaque jour</button>
          <button type="button" class="chip" :class="{ active: f.kind === 'weekly' }" @click="f.kind = 'weekly'">Certains jours</button>
        </div>
        <div v-if="f.kind === 'once'" class="form-grid">
          <label class="field"><span>Début</span><input type="datetime-local" v-model="f.start" required></label>
          <label class="field"><span>Fin</span><input type="datetime-local" v-model="f.end" required></label>
        </div>
        <template v-else>
          <div v-if="f.kind === 'weekly'" class="chips">
            <button v-for="(d, i) in DAYS" :key="i" type="button" class="chip" :class="{ active: f.weekdays.includes(i) }"
                    @click="toggleDay(i)">{{ d }}</button>
          </div>
          <div class="form-grid">
            <label class="field"><span>De</span><input type="time" v-model="f.start_time" required></label>
            <label class="field"><span>À</span><input type="time" v-model="f.end_time" required></label>
          </div>
          <span class="hint muted small">Peut passer minuit (23:00 → 07:00 : le jour coché est celui du début).
            Même heure de début et de fin = toute la journée.</span>
        </template>

        <fieldset>
          <legend>Moniteurs concernés</legend>
          <div class="form">
            <label v-if="unrestricted" class="check"><input type="checkbox" v-model="f.all_monitors"> Tous les moniteurs</label>
            <template v-if="!f.all_monitors">
              <p class="hint muted small" style="margin:0">Un groupe coché couvre aussi tous ses membres.</p>
              <label v-for="{ m, depth } in monitors" :key="m.id" class="check pick-row" :style="{ '--depth': depth }"><span v-if="depth" class="muted">↳</span><input type="checkbox" :value="m.id" v-model="f.monitors"> {{ m.name }}
                <span v-if="m.type === 'group'" class="badge">groupe</span></label>
              <div v-if="!monitors.length" class="muted small">Aucun moniteur.</div>
            </template>
          </div>
        </fieldset>
        <label class="check"><input type="checkbox" v-model="f.active"> Maintenance active</label>

        <div v-if="error" class="error-box">{{ error }}</div>
        <div class="form-foot">
          <button type="button" class="btn" @click="f = null">Annuler</button>
          <button class="btn primary" :disabled="busy">Enregistrer</button>
        </div>
      </form>
    </div>
  </div>`,
};
