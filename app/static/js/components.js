// Composants partagés.
import { STATUS, dateTime, ms } from './store.js';
import { locale, tx } from './i18n.js';

export const Beats = {
  props: { beats: { type: Array, default: () => [] }, max: { type: Number, default: 40 }, big: Boolean },
  computed: {
    slots() {
      const b = this.beats.slice(-this.max);
      return [...Array(Math.max(0, this.max - b.length)).fill(null), ...b];
    },
  },
  methods: {
    cls: b => b ? (STATUS[b.status]?.cls || '') : '',
    tip: b => b ? `${dateTime(b.ts)}\n${STATUS[b.status]?.label || ''}${b.latency != null ? ' · ' + ms(b.latency) : ''}\n${b.msg || ''}` : '',
  },
  template: `<div class="beats" :class="{ big }"><span v-for="(b, i) in slots" :key="i" class="beat" :class="cls(b)" :title="tip(b)"></span></div>`,
};

export const StatusBadge = {
  props: { status: { type: Object, required: true } },
  template: `<span class="badge" :class="status.cls"><span class="dot" :class="status.cls"></span>{{ status.label }}</span>`,
};

export const LatencyChart = {
  props: { beats: { type: Array, default: () => [] } },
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
      const downs = beats.filter(b => b.status === 0).map(b => ({ x: b.ts * 1000, y: 0 }));
      const span = beats.length ? (beats.at(-1).ts - beats[0].ts) : 0;
      const fmt = span > 2 * 86400 ? { day: '2-digit', month: '2-digit', hour: '2-digit' } : { hour: '2-digit', minute: '2-digit' };
      const data = {
        datasets: [
          { label: tx('Latence (ms)'), data: pts, borderColor: c('--accent'), backgroundColor: c('--accent-soft'),
            fill: true, pointRadius: 0, borderWidth: 1.6, tension: .25, spanGaps: false },
          { label: tx('Hors ligne'), data: downs, type: 'scatter', pointRadius: 3, pointBackgroundColor: c('--down'), borderColor: c('--down') },
        ],
      };
      const options = {
        responsive: true, maintainAspectRatio: false, animation: false, parsing: false, normalized: true,
        interaction: { mode: 'nearest', intersect: false, axis: 'x' },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: items => new Date(items[0].parsed.x).toLocaleString(locale()),
            label: it => it.datasetIndex === 1 ? tx('Hors ligne') : `${it.parsed.y?.toFixed(1)} ms`,
          } },
        },
        scales: {
          x: { type: 'linear', grid: { color: c('--border') }, ticks: { color: c('--muted'), maxTicksLimit: 8,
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
