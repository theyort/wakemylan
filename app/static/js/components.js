// Composants partagés.
import { STATUS, dateTime, ms, duration, exactDuration, store } from './store.js';
import { locale, t, tx, dtf } from './i18n.js';

const TICK_DAY = { day: '2-digit', month: '2-digit' };
const TICK_HOUR = { hour: '2-digit', minute: '2-digit' };

export const Beats = {
  props: { beats: { type: Array, default: () => [] }, max: { type: Number, default: 40 }, big: Boolean, words: { type: Object, default: null } },
  computed: {
    slots() {
      const b = this.beats.slice(-this.max);
      return [...Array(Math.max(0, this.max - b.length)).fill(null), ...b];
    },
  },
  methods: {
    cls: b => b ? (STATUS[b.status]?.cls || '') : '',
    tip(b) { return b ? `${dateTime(b.ts)}\n${stateLabel(b.status, this.words)}${b.latency != null ? ' · ' + ms(b.latency) : ''}\n${b.msg || ''}` : ''; },
  },
  template: `<div class="beats" :class="{ big }"><span v-for="(b, i) in slots" :key="i" class="beat" :class="cls(b)" :title="tip(b)"></span></div>`,
};

// Durée saisie en « nombre + unité » (8 heures). La valeur échangée avec le formulaire, comme `min` et `max`, reste un
// nombre entier dans l’unité enregistrée : la seconde, ou celle donnée par `base` (60 = la minute).
const UNITS = [[1, 'seconde', 'secondes'], [60, 'minute', 'minutes'], [3600, 'heure', 'heures'], [86400, 'jour', 'jours']];

export const DurationInput = {
  props: { modelValue: {}, min: { type: Number, required: true }, max: { type: Number, required: true }, base: { type: Number, default: 1 },
           optional: { type: String, default: '' } },       // texte affiché dans le champ vide, alors autorisé (valeur '')
  emits: ['update:modelValue'],
  data: () => ({ n: '', unit: 60 }),
  computed: {
    // un jour n’est proposé que si la limite permet d’en saisir au moins deux
    units() { return UNITS.filter(([s]) => s >= this.base && 2 * s <= this.max * this.base); },
    one() { return this.n !== '' && new Intl.PluralRules(locale()).select(Number(this.n)) === 'one'; },
  },
  watch: { modelValue(v) { if (v !== this.last) this.read(v); } },     // changée ailleurs que dans ce champ
  created() { this.read(this.modelValue); },
  mounted() { this.check(); },
  updated() { this.check(); },
  methods: {
    // (le nombre saisi n’est jamais corrigé en quittant le champ : on choisit souvent l’unité juste après)
    // valeur reçue : affichée dans la plus grande unité qui tombe juste
    read(v) {
      this.last = v;
      if (typeof v !== 'number') { this.n = ''; return; }
      const s = v * this.base, fit = this.units.filter(([u]) => s >= u && s % u === 0).pop() || this.units[0];
      this.unit = fit[0]; this.n = s / fit[0];
    },
    write() {
      this.last = typeof this.n === 'number' ? Math.round(this.n * this.unit / this.base) : '';
      this.$emit('update:modelValue', this.last);
    },
    check() {
      const v = this.last, limit = x => exactDuration(x * this.base);
      this.$refs.n.setCustomValidity(typeof v !== 'number' ? '' : v < this.min ? t('Durée trop courte : {0} au minimum.', limit(this.min))
        : v > this.max ? t('Durée trop longue : {0} au maximum.', limit(this.max)) : '');
    },
  },
  template: `<div class="duration">
    <input ref="n" type="number" v-model.number="n" min="0" :step="unit === base ? 1 : 'any'" inputmode="decimal" :required="!optional" :placeholder="optional" @input="write">
    <select v-model="unit" aria-label="Unité de durée" @change="write">
      <option v-for="u in units" :key="u[0]" :value="u[0]">{{ $t(one ? u[1] : u[2]) }}</option>
    </select></div>`,
};

export const StatusBadge = {
  props: { status: { type: Object, required: true } },
  template: `<span class="badge" :class="status.cls"><span class="dot" :class="status.cls"></span>{{ status.label }}</span>`,
};

export const LatencyChart = {
  // hours : fenêtre affichée (alignée sur la frise de disponibilité) ; sans valeur, l'étendue des données
  props: { beats: { type: Array, default: () => [] }, hours: { type: Number, default: 0 } },
  // l'instance Chart.js ne doit pas être réactive (sinon récursion infinie)
  created() { this.chart = null; },
  watch: { beats() { this.draw(); } },
  mounted() { this.draw(); },
  beforeUnmount() { this.chart?.destroy(); },
  methods: {
    draw() {
      const css = getComputedStyle(document.documentElement);
      const c = n => css.getPropertyValue(n).trim();
      const beats = Vue.toRaw(this.beats);
      const pts = beats.map(b => ({ x: b.ts * 1000, y: b.status === 1 ? b.latency : null }));
      const now = Date.now() / 1000;
      const span = this.hours ? this.hours * 3600 : beats.length ? (beats.at(-1).ts - beats[0].ts) : 0;
      const fmt = span > 2 * 86400 ? { day: '2-digit', month: '2-digit', hour: '2-digit' } : { hour: '2-digit', minute: '2-digit' };
      const xRange = this.hours ? { min: (now - this.hours * 3600) * 1000, max: now * 1000 } : {};
      const data = {
        datasets: [
          { label: tx('Latence (ms)'), data: pts, borderColor: c('--accent'), backgroundColor: c('--accent-soft'),
            fill: true, pointRadius: 0, borderWidth: 1.6, tension: .25, spanGaps: false },
        ],
      };
      const options = {
        responsive: true, maintainAspectRatio: false, animation: false, parsing: false, normalized: true,
        interaction: { mode: 'nearest', intersect: false, axis: 'x' },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: items => new Date(items[0].parsed.x).toLocaleString(locale()),
            label: it => `${it.parsed.y?.toFixed(1)} ms`,
          } },
        },
        scales: {
          x: { type: 'linear', ...xRange, grid: { color: c('--border') }, ticks: { color: c('--muted'), maxTicksLimit: 8,
               callback: v => new Date(v).toLocaleString(locale(), fmt) } },
          y: { beginAtZero: true, grid: { color: c('--border') }, ticks: { color: c('--muted'), callback: v => v + ' ms' } },
        },
      };
      if (this.chart) { this.chart.data = data; this.chart.options = options; this.chart.update('none'); }
      else this.chart = Vue.markRaw(new Chart(this.$refs.canvas, { type: 'line', data, options }));
    },
  },
  template: `<div class="chart-box"><canvas ref="canvas"></canvas></div>`,
};

// ------------------------------------------------------------------ frise de disponibilité
// Bande continue : chaque vérification fixe l'état jusqu'à la suivante. Lecture immédiate des
// périodes en ligne / hors ligne, quel que soit le type de sonde (y compris Push HTTP et groupes).
const TL_LABEL = { 1: 'En ligne', 0: 'Hors ligne', 2: 'En attente', 3: 'Maintenance', 4: 'Partiel', [-1]: 'Inconnu' };

// au-delà, un état n'est plus prolongé (moniteur en pause, service arrêté…) : « pas de données ».
// Longue période : l'historique est agrégé par tranches, la limite suit la taille des tranches.
export const gapLimit = (interval, hours = 0) => Math.max(interval * 2.5 + 30, hours * 3600 / 1500 * 1.6);

/** Périodes successives de même état entre from et to : [{ status, start, end, msg }] ; status null = pas de données. */
function stateSegments(list, from, to, limit) {
  const beats = Vue.toRaw(list).filter(b => b.ts <= to).slice().sort((a, b) => a.ts - b.ts);
  const out = [];
  const push = (status, start, end, msg) => {
    if (end <= start) return;
    const last = out[out.length - 1];
    if (last && last.status === status) last.end = end;
    else out.push({ status, start, end, msg });
  };
  if (!beats.length) return [{ status: null, start: from, end: to }];
  if (beats[0].ts > from) push(null, from, beats[0].ts);
  beats.forEach((b, i) => {
    const start = Math.max(b.ts, from), next = i + 1 < beats.length ? beats[i + 1].ts : to;
    const end = Math.min(next, b.ts + limit);
    push(b.status ?? -1, start, end, b.msg);
    if (end < next) push(null, end, next);
  });
  return out;
}

// libellé d'un état, avec les mots propres au moniteur (« En marche » / « Arrêté » pour un service…)
const stateLabel = (status, words) => status == null ? 'Pas de données'
  : (status === 1 && words?.up) || (status === 0 && words?.down) || (status === 4 && words?.partial) || TL_LABEL[status] || 'Inconnu';

// l'heure de la page n'avance que toutes les 20 s : une vérification plus récente fait foi
const nowOf = states => Math.max(store.now, states?.last || 0);

/** Périodes calculées par le serveur sur chaque mesure ; la dernière dure jusqu'à maintenant, tant que les mesures se suivent. */
function livePeriods(states) {
  const to = nowOf(states), out = Vue.toRaw(states).periods.map(p => ({ ...p })), p = out[out.length - 1];
  if (!p) return out;
  const silent = to - states.last > 2 * states.limit;
  p.end = Math.max(p.start, silent ? states.last + states.limit : to);
  if (silent) out.push({ status: null, start: p.end, end: to });
  return out;
}

export const StateTimeline = {
  // states : périodes exactes ; beats : historique (regroupé par tranches), si elles sont trop nombreuses
  props: { states: { type: Object, default: null }, beats: { type: Array, default: () => [] }, hours: { type: Number, default: 24 },
           interval: { type: Number, default: 60 }, words: { type: Object, default: () => ({ up: 'En ligne', down: 'Hors ligne' }) } },
  computed: {
    win() { const to = nowOf(this.states); return { from: to - this.hours * 3600, to }; },
    segs() {
      const { from, to } = this.win;
      const list = !this.states || this.states.more ? stateSegments(this.beats, from, to, gapLimit(this.interval, this.hours))
        : livePeriods(this.states).filter(s => s.end > from).map(s => ({ ...s, start: s.cut ? from : Math.max(s.start, from) }));
      if (list.length && list[0].start > from) list.unshift({ status: null, start: from, end: list[0].start });
      return list
        .map(s => ({ ...s, pct: (s.end - s.start) / (to - from) * 100 }));
    },
    summary() {
      const t = { 1: 0, 0: 0, 4: 0, 3: 0, known: 0 };
      let outages = 0;
      for (const s of this.segs) {
        if (s.status == null) continue;
        const d = s.end - s.start;
        t.known += d;
        if (t[s.status] !== undefined) t[s.status] += d;
        if (s.status === 0) outages++;
      }
      return { ...t, outages };
    },
    ticks() {
      const { from, to } = this.win;
      const f = dtf(this.hours > 48 ? TICK_DAY : TICK_HOUR);
      return [0, 0.25, 0.5, 0.75].map(k => f.format((from + (to - from) * k) * 1000));
    },
  },
  methods: {
    cls: s => s.status == null ? '' : (STATUS[s.status]?.cls || ''),
    tip(s) {
      const what = tx(stateLabel(s.status, this.words));
      return `${what} — ${dateTime(s.start)} → ${s.end >= this.win.to - 1 ? tx('maintenant') : dateTime(s.end)} (${duration(s.end - s.start)})`;
    },
    // (deux décimales près de 100 % : un arrêt de quelques minutes sur un mois ne donne pas « 100.0 % »)
    share(v) {
      const p = v / this.summary.known * 100;
      return this.summary.known ? p.toFixed(p === 100 ? 0 : p > 99.9 ? 2 : 1) + ' %' : '—';
    },
    duration,
  },
  template: `
  <div class="tl">
    <div class="tl-band"><span v-for="(s, i) in segs" :key="i" :class="['tl-seg', cls(s)]" :style="{ width: s.pct + '%' }" :title="tip(s)"></span></div>
    <div class="tl-axis"><span v-for="(t, i) in ticks" :key="i">{{ t }}</span><span>maintenant</span></div>
    <div class="tl-sum" v-if="summary.known">
      <span><i class="tl-dot up"></i> {{ words.up }} {{ share(summary[1]) }}</span>
      <span v-if="summary[0]"><i class="tl-dot down"></i> {{ words.down }} {{ duration(summary[0]) }} · {{ summary.outages }} coupure(s)</span>
      <span v-if="summary[4]"><i class="tl-dot partial"></i> {{ words.partial || 'Partiel' }} {{ duration(summary[4]) }}</span>
      <span v-if="summary[3]"><i class="tl-dot maint"></i> Maintenance {{ duration(summary[3]) }}</span>
    </div>
    <div class="tl-sum muted" v-else>Aucune vérification sur la période.</div>
  </div>`,
};

// ------------------------------------------------------------------ changements d'état
// Pour les moniteurs qui ne mesurent aucun temps de réponse : chaque période d'état, la plus récente en premier.
const LOG_ROWS = 8;

export const StateLog = {
  props: { states: { type: Object, default: null }, hours: { type: Number, default: 24 }, words: { type: Object, required: true } },
  data: () => ({ all: false }),
  watch: { hours() { this.all = false; } },
  computed: {
    rows() {
      if (!this.states) return [];
      const from = nowOf(this.states) - this.hours * 3600;
      // (p.cut : état déjà en place au début de la période, son vrai début n’est pas connu ici)
      const out = livePeriods(this.states).filter(p => p.end > from);
      if (out.length) out[out.length - 1].live = true;
      return out.reverse();
    },
    shown() { return this.all ? this.rows : this.rows.slice(0, LOG_ROWS); },
    hidden() { return this.rows.length - this.shown.length; },
  },
  methods: {
    dateTime, duration,
    cls: s => s.status == null ? '' : (STATUS[s.status]?.cls || ''),
    label(s) { return stateLabel(s.status, this.words); },
  },
  template: `
  <div>
    <p v-if="states && rows.length < 2" class="muted small" style="margin:0">Aucun changement d’état sur la période.</p>
    <div v-else-if="states" class="table-wrap"><table class="st-log">
      <thead><tr><th>État</th><th>Début</th><th>Fin</th><th>Durée</th></tr></thead>
      <tbody><tr v-for="s in shown" :key="s.start">
        <td><span class="badge" :class="cls(s)">{{ label(s) }}</span>
          <div v-if="s.msg && s.status !== 1" class="muted small">{{ s.msg }}</div></td>
        <td><template v-if="s.cut">avant la période</template><template v-else>{{ dateTime(s.start) }}</template></td>
        <td><template v-if="s.live">en cours</template><template v-else>{{ dateTime(s.end) }}</template></td>
        <td><template v-if="s.cut">plus de {{ duration(s.end - s.start) }}</template><template v-else>{{ duration(s.end - s.start) }}</template></td>
      </tr></tbody></table></div>
    <button v-if="hidden > 0" type="button" class="btn ghost sm" style="margin-top:8px" @click="all = true">Tout afficher ({{ rows.length }})</button>
    <p v-else-if="states && states.more" class="muted small" style="margin:8px 0 0">Seuls les changements les plus récents sont affichés.</p>
  </div>`,
};

// ------------------------------------------------------------------ régularité des battements (Push HTTP)
export const BeatGaps = {
  props: { data: { type: Object, default: null } },
  created() { this.chart = null; },
  watch: { data() { this.draw(); } },
  mounted() { this.draw(); },
  beforeUnmount() { this.chart?.destroy(); },
  computed: {
    empty() { return !this.data || !this.data.gaps.length; },
    late() { return this.data ? this.data.gaps.filter(g => g.gap > this.data.deadline).length : 0; },
  },
  methods: {
    draw() {
      if (!this.$refs.canvas || this.empty) { this.chart?.destroy(); this.chart = null; return; }
      const css = getComputedStyle(document.documentElement);
      const c = n => css.getPropertyValue(n).trim();
      const { gaps, deadline } = Vue.toRaw(this.data);
      const unit = deadline >= 180 ? 60 : 1, uname = unit === 60 ? 'min' : 's';
      const color = g => g.gap > deadline ? c('--down') : g.ok ? c('--up') : c('--pending');
      const xs = gaps.map(g => g.t * 1000);
      const span = (xs.at(-1) - xs[0]) / 1000;
      const fmt = span > 2 * 86400 ? { day: '2-digit', month: '2-digit', hour: '2-digit' }
        : span < 3600 ? { hour: '2-digit', minute: '2-digit', second: '2-digit' } : { hour: '2-digit', minute: '2-digit' };
      const data = {
        datasets: [
          { type: 'bar', label: tx('Délai depuis le battement précédent'), data: gaps.map(g => ({ x: g.t * 1000, y: g.gap / unit })),
            backgroundColor: gaps.map(color), maxBarThickness: 8, minBarLength: 2, barPercentage: 0.9, categoryPercentage: 1 },
          { type: 'line', label: tx('Délai maximal'), data: [{ x: xs[0], y: deadline / unit }, { x: xs.at(-1), y: deadline / unit }],
            borderColor: c('--down'), borderDash: [6, 4], borderWidth: 1.5, pointRadius: 0 },
        ],
      };
      const options = {
        responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
        interaction: { mode: 'nearest', intersect: false, axis: 'x' },
        plugins: { legend: { display: false }, tooltip: { filter: it => it.datasetIndex === 0, callbacks: {
          title: items => new Date(items[0].parsed.x).toLocaleString(locale()),
          label: it => { const g = gaps[it.dataIndex];
            return tx(`${duration(g.gap)} depuis le battement précédent (maximum ${duration(deadline)})`)
              + (g.gap > deadline ? ' — ' + tx('en retard') : '') + (g.ok ? '' : ' — ' + tx('problème signalé')); },
        } } },
        scales: {
          x: { type: 'linear', offset: true, grid: { color: c('--border') }, ticks: { color: c('--muted'), maxTicksLimit: 8,
               callback: v => new Date(v).toLocaleString(locale(), fmt) } },
          y: { beginAtZero: true, suggestedMax: deadline / unit * 1.25, grid: { color: c('--border') },
               ticks: { color: c('--muted'), callback: v => `${Math.round(v * 10) / 10} ${uname}` } },
        },
      };
      if (this.chart) { this.chart.data = data; this.chart.options = options; this.chart.update('none'); }
      else this.chart = Vue.markRaw(new Chart(this.$refs.canvas, { type: 'bar', data, options }));
    },
  },
  template: `
  <div>
    <div v-if="empty" class="empty">Pas encore deux battements reçus sur la période : rien à comparer.</div>
    <div v-show="!empty" class="chart-box"><canvas ref="canvas"></canvas></div>
    <div v-if="!empty" class="tl-sum">
      <span>{{ data.received }} battement(s) reçu(s)</span>
      <span><i class="tl-dot up"></i> à l'heure</span>
      <span><i class="tl-dot down"></i> en retard : {{ late }}</span>
      <span class="muted">- - - délai maximal : {{ duration(data.deadline) }}</span>
    </div>
  </div>`,
  setup() { return { duration }; },
};
