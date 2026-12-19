// Plages horaires des canaux de notification : 7 jours (lundi → dimanche) × 48 demi-heures.
// Valeur : null (24 h/24, 7 j/7) ou { preset: liste des choix rapides séparés par des virgules, ou custom,
//                                  grid: 7 chaînes de 48 caractères 0 / 1 }.
export const SLOTS = 48;
export const DAYS = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim'];

const range = (days, from, to) => (d, s) => days.includes(d) && s >= from && s < to;
// choix rapides, combinables (la grille est l'union des choix cochés)
export const PRESETS = [
  { k: 'always', label: '24/7/365', hint: 'Toujours' },
  { k: 'workweek', label: 'Semaine de travail', hint: 'lundi → vendredi, toute la journée', on: range([0, 1, 2, 3, 4], 0, 48) },
  { k: 'weekend', label: 'Week-end', hint: 'samedi et dimanche, toute la journée', on: range([5, 6], 0, 48) },
  { k: 'office', label: 'Heures de bureau', hint: 'lundi → vendredi, 8 h → 18 h', on: range([0, 1, 2, 3, 4], 16, 36) },
  { k: 'offhours', label: 'Hors heures de bureau', hint: 'soirs, nuits et week-ends', on: (d, s) => !range([0, 1, 2, 3, 4], 16, 36)(d, s) },
  { k: 'daytime', label: 'Journée', hint: 'tous les jours, 7 h → 22 h (pas la nuit)', on: range([0, 1, 2, 3, 4, 5, 6], 14, 44) },
];
const pad = n => String(n).padStart(2, '0');
const hhmm = s => `${pad(Math.floor(s / 2))}:${s % 2 ? '30' : '00'}`;
const emptyGrid = () => Array.from({ length: 7 }, () => Array(SLOTS).fill(false));

// résumé lisible d'une plage enregistrée (liste des canaux)
export function scheduleLabel(sch) {
  if (!sch) return '24/7/365';
  if (sch.preset && sch.preset !== 'custom') {
    return sch.preset.split(',').map(k => PRESETS.find(p => p.k === k)?.label).filter(Boolean).join(' + ');
  }
  return 'Plages personnalisées';
}

export default {
  props: { modelValue: { type: Object, default: null } },
  emits: ['update:modelValue'],
  data() {
    const v = this.modelValue;
    return {
      presets: v ? (v.preset === 'custom' ? [] : v.preset.split(',')) : ['always'],
      custom: !!v && v.preset === 'custom',
      grid: v ? v.grid.map(r => [...r].map(c => c === '1')) : emptyGrid(),
      days: [0, 1, 2, 3, 4], from: 16, to: 36, paint: null,
      DAYS, PRESETS, SLOTS,
      times: Array.from({ length: SLOTS + 1 }, (_, s) => ({ s, t: s === SLOTS ? '24:00' : hhmm(s) })),
    };
  },
  computed: {
    always() { return this.presets.includes('always'); },
    hours() { return this.grid.flat().filter(Boolean).length / 2; },
  },
  mounted() { window.addEventListener('pointerup', this.endPaint); },
  beforeUnmount() { window.removeEventListener('pointerup', this.endPaint); },
  methods: {
    hhmm,
    emit() {
      if (this.always) { this.$emit('update:modelValue', null); return; }
      this.$emit('update:modelValue', {
        preset: this.custom || !this.presets.length ? 'custom' : this.presets.join(','),
        grid: this.grid.map(r => r.map(c => (c ? '1' : '0')).join('')),
      });
    },
    // choix rapide : 24/7 est exclusif, les autres se combinent
    togglePreset(k) {
      if (k === 'always') this.presets = ['always'];
      else {
        const set = new Set(this.presets.filter(x => x !== 'always'));
        set.has(k) ? set.delete(k) : set.add(k);
        this.presets = PRESETS.map(p => p.k).filter(x => set.has(x));
        if (!this.presets.length) this.presets = ['always'];
      }
      this.custom = false;
      const on = PRESETS.filter(p => this.presets.includes(p.k) && p.on);
      this.grid = this.grid.map((r, d) => r.map((_, s) => on.some(p => p.on(d, s))));
      this.emit();
    },
    startCustom() {
      if (this.always) this.grid = emptyGrid();
      this.presets = []; this.custom = true; this.emit();
    },
    // toute modification à la main fait passer en « personnalisé »
    touched() { this.presets = []; this.custom = true; this.emit(); },
    toggleDay(d) { const i = this.days.indexOf(d); i >= 0 ? this.days.splice(i, 1) : this.days.push(d); },
    // plage « de … à … » sur les jours choisis ; si la fin est avant le début, elle finit le lendemain
    applyRange(val) {
      const g = this.grid.map(r => [...r]);
      for (const d of this.days) {
        if (this.to > this.from) for (let s = this.from; s < this.to; s++) g[d][s] = val;
        else {
          for (let s = this.from; s < SLOTS; s++) g[d][s] = val;
          for (let s = 0; s < this.to; s++) g[(d + 1) % 7][s] = val;
        }
      }
      this.grid = g; this.touched();
    },
    clearAll() { this.grid = emptyGrid(); this.touched(); },
    toggleRow(d) { const v = !this.grid[d].every(Boolean); this.grid[d] = this.grid[d].map(() => v); this.touched(); },
    toggleHour(h) {
      const v = !this.grid.every(r => r[h * 2] && r[h * 2 + 1]);
      this.grid.forEach(r => { r[h * 2] = v; r[h * 2 + 1] = v; }); this.touched();
    },
    // peinture à la souris ou au doigt : la première case donne la valeur appliquée aux suivantes
    cellAt(e) {
      const el = document.elementFromPoint(e.clientX, e.clientY);
      return el && el.dataset && el.dataset.s !== undefined ? [+el.dataset.d, +el.dataset.s] : null;
    },
    startPaint(e) {
      const c = this.cellAt(e);
      if (!c) return;
      e.preventDefault();
      this.paint = !this.grid[c[0]][c[1]];
      this.grid[c[0]][c[1]] = this.paint;
    },
    movePaint(e) {
      if (this.paint === null) return;
      const c = this.cellAt(e);
      if (c) this.grid[c[0]][c[1]] = this.paint;
    },
    endPaint() { if (this.paint !== null) { this.paint = null; this.touched(); } },
  },
  template: `
  <div class="form">
    <div class="chips">
      <button v-for="p in PRESETS" :key="p.k" type="button" class="chip" :class="{ active: presets.includes(p.k) }"
              :title="$tx(p.hint)" @click="togglePreset(p.k)">{{ p.label }}</button>
      <button type="button" class="chip" :class="{ active: custom }" @click="startCustom">Personnalisé</button>
    </div>
    <p v-if="always" class="muted small" style="margin:0">Les notifications partent à toute heure, tous les jours.</p>
    <template v-else>
      <p class="muted small" style="margin:0">
        <template v-for="p in PRESETS.filter(x => presets.includes(x.k))" :key="p.k">{{ p.label }} ({{ $tx(p.hint) }}). </template>
        Hors des cases cochées, les alertes ne sont pas envoyées sur ce canal (heure du serveur).</p>
      <div class="sched-tool">
        <div class="chips">
          <button v-for="(d, i) in DAYS" :key="i" type="button" class="chip" :class="{ active: days.includes(i) }" @click="toggleDay(i)">{{ d }}</button>
        </div>
        <span class="sched-time">
          <label>de <select v-model.number="from"><option v-for="o in times.slice(0, SLOTS)" :key="o.s" :value="o.s">{{ o.t }}</option></select></label>
          <label>à <select v-model.number="to"><option v-for="o in times.slice(1)" :key="o.s" :value="o.s">{{ o.t }}</option></select></label>
          <button type="button" class="btn sm" :disabled="!days.length" @click="applyRange(true)">+ Ajouter</button>
          <button type="button" class="btn sm" :disabled="!days.length" @click="applyRange(false)">− Retirer</button></span>
      </div>
      <div class="sched-wrap">
        <div class="sched-grid" @pointerdown="startPaint" @pointermove="movePaint">
          <span></span>
          <button v-for="h in 24" :key="'h' + h" type="button" class="sched-h" :title="$tx('Cocher / décocher cette heure')"
                  @click="toggleHour(h - 1)">{{ (h - 1) % 2 ? '' : h - 1 }}</button>
          <template v-for="(row, d) in grid" :key="d">
            <button type="button" class="sched-day" :title="$tx('Cocher / décocher ce jour')" @click="toggleRow(d)">{{ DAYS[d] }}</button>
            <span v-for="(on, s) in row" :key="s" class="sched-cell" :class="{ on, hour: s % 2 === 0 }" :data-d="d" :data-s="s"
                  :title="DAYS[d] + ' ' + hhmm(s) + ' → ' + (s === SLOTS - 1 ? '24:00' : hhmm(s + 1))"></span>
          </template>
        </div>
      </div>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <span class="muted small">{{ hours }} h par semaine · cliquez ou glissez sur la grille, cliquez un jour ou une heure pour tout le jour ou toute l'heure</span>
        <button type="button" class="btn sm" style="margin-left:auto" @click="clearAll">Tout effacer</button>
      </div>
    </template>
  </div>`,
};
