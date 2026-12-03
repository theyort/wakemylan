// Rendu commun à la page de statut publique et à son éditeur : barres d'historique et courbe du
// temps de réponse. Produit du balisage à partir de nombres et de textes échappés uniquement.
import { tx, locale } from './i18n.js';

export const PERIODS = { 1: '24 heures', 7: '7 jours', 30: '30 jours', 90: '90 jours' };
export const PERIOD_START = { 1: 'il y a 24 h', 7: 'il y a 7 jours', 30: 'il y a 30 jours', 90: 'il y a 90 jours' };
export const WIDTHS = { normal: 'Normale', wide: 'Large', full: 'Toute la largeur' };
export const GRID_COLS = 12;
export const MAX_ROWS = 8;

const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

export const pct = v => (v == null ? '—' : (v * 100 === 100 ? '100' : (v * 100).toFixed(2)) + ' %');

export function blockClass(b) {
  if (b.uptime == null) return b.maint ? 'dm' : '';
  const u = b.uptime;
  return u >= 1 ? 'd100' : u >= 0.99 ? 'd99' : u >= 0.95 ? 'd95' : 'dlow';
}

// libellé d'un bloc : « lun. 3 déc. » (par jour) ou « lun. 14:00 » (par tranche horaire)
export function blockLabel(b, bucket) {
  if (b.day) return new Date(b.day + 'T12:00').toLocaleDateString(locale(), { weekday: 'short', day: 'numeric', month: 'short' });
  const opts = bucket >= 3 * 3600 ? { weekday: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
    : { weekday: 'short', hour: '2-digit', minute: '2-digit' };
  return new Date(b.t * 1000).toLocaleString(locale(), opts);
}

export function barsHtml(blocks, bucket) {
  return blocks.map(b => {
    const tip = b.uptime == null ? (b.maint ? tx('maintenance') : tx('pas de données'))
      : pct(b.uptime) + (b.maint ? ' ' + tx('(maintenance)') : '');
    return `<span class="${blockClass(b)}" title="${esc(blockLabel(b, bucket) + ' — ' + tip)}"></span>`;
  }).join('');
}

/** Statistiques de latence des blocs : { avg, max, last } ou null s'il n'y en a pas. */
export function latencyStats(blocks) {
  const v = blocks.map(b => b.lat).filter(x => x != null);
  if (!v.length) return null;
  return { avg: v.reduce((a, b) => a + b, 0) / v.length, max: Math.max(...v), last: v[v.length - 1] };
}

/** Courbe SVG du temps de réponse (s'étire à la taille du bloc). */
export function chartSvg(blocks, bucket) {
  const n = blocks.length;
  const stats = latencyStats(blocks);
  if (!n || !stats) return '';
  const W = n * 10, H = 100, top = stats.max * 1.15 || 1;
  const x = i => i * 10 + 5, y = v => H - (v / top) * (H - 4);
  let line = '', area = '', run = [];
  const flush = () => {
    if (!run.length) return;
    line += run.map(([i, v], k) => `${k ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join('');
    area += `M${x(run[0][0]).toFixed(1)},${H}` + run.map(([i, v]) => `L${x(i).toFixed(1)},${y(v).toFixed(1)}`).join('')
      + `L${x(run[run.length - 1][0]).toFixed(1)},${H}Z`;
    run = [];
  };
  blocks.forEach((b, i) => { if (b.lat == null) flush(); else run.push([i, b.lat]); });
  flush();
  const hits = blocks.map((b, i) => `<rect x="${i * 10}" y="0" width="10" height="${H}"><title>${esc(blockLabel(b, bucket) + ' — '
    + (b.lat == null ? tx('pas de données') : Math.round(b.lat * 10) / 10 + ' ms'))}</title></rect>`).join('');
  return `<svg class="lat-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(tx('Temps de réponse'))}">`
    + `<path class="area" d="${area}"/><path class="line" d="${line}" vector-effect="non-scaling-stroke"/>`
    + `<g class="hits">${hits}</g></svg>`;
}

export function chartLegend(blocks) {
  const s = latencyStats(blocks);
  return s ? tx(`moy. ${Math.round(s.avg)} ms · max ${Math.round(s.max)} ms`) : '';
}

/** Corps d'un bloc : barres d'historique, échelle, puis courbe du temps de réponse si demandée. */
export function svcBodyHtml(blocks, bucket, period, withChart) {
  const now = period === 1 ? tx('maintenant') : tx("aujourd'hui");
  let html = `<div class="days">${barsHtml(blocks, bucket)}</div>`
    + `<div class="scale"><span>${esc(tx(PERIOD_START[period] || PERIOD_START[90]))}</span><span>${esc(now)}</span></div>`;
  if (withChart) {
    const svg = chartSvg(blocks, bucket);
    if (svg) html += `<div class="chart-wrap"><div class="legend">${esc(chartLegend(blocks))}</div>${svg}</div>`;
  }
  return html;
}

/** Texte de disponibilité : période choisie (+ 24 h si la période est plus longue). */
export function uptimeText(m, period) {
  const main = `${tx(PERIODS[period] || PERIODS[90])} : ${pct(m.uptime)}`;
  return period === 1 ? main : `24 h : ${pct(m.uptime_24h)} · ${main}`;
}
