// Page de statut publique (/status/<jeton>) : affichage sans authentification.
import { setupI18n, browserLang, tx, dtf } from '/static/js/i18n.js';
import { svcBodyHtml, uptimeText } from '/static/js/status-common.js';
await setupI18n(browserLang());
const token = location.pathname.split('/').filter(Boolean).pop();
const OVERALL = {
  up: 'Tous les services fonctionnent', partial: 'Perturbations sur certains services',
  down: 'Panne générale', maintenance: 'Maintenance en cours', pending: 'Vérification en cours',
  unknown: 'État inconnu',
};
const STATUS = { 1: ['up', 'Opérationnel'], 0: ['down', 'Hors service'], 2: ['pending', 'Perturbé'],
                 3: ['maint', 'Maintenance'], 4: ['partial', 'Partiel'], [-1]: ['', 'Inconnu'] };
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = tx(text); return e; };
const name = (tag, cls, text) => { const e = el(tag, cls); e.textContent = text; return e; };     // texte saisi : jamais traduit
const UPDATED = { dateStyle: 'medium', timeStyle: 'short' };
const fmt = ts => dtf(UPDATED).format(ts * 1000);

function render(d) {
  document.title = d.title + ' — ' + tx('état des services');
  document.getElementById('title').textContent = d.title;
  document.getElementById('desc').textContent = d.description || '';
  document.getElementById('sp').className = 'sp ' + (d.page_width || 'normal');
  const b = document.getElementById('banner');
  b.className = 'banner ' + d.overall; b.textContent = tx(OVERALL[d.overall] || OVERALL.unknown);

  const ml = document.getElementById('maint-list'); ml.replaceChildren();
  document.getElementById('maints-title').textContent = tx('Maintenances');
  document.getElementById('maints').hidden = !d.maintenances.length;
  for (const m of d.maintenances) {
    const it = el('div', 'maint-item');
    const t = el('div', null); t.append(name('b', null, m.title + ' '), el('span', 'badge ' + (m.active ? 'maint' : 'info'), m.active ? 'en cours' : 'planifiée'));
    it.append(t, el('div', 'muted small', m.active ? `jusqu'au ${fmt(m.end)}` : `du ${fmt(m.start)} au ${fmt(m.end)}`));
    if (m.description) it.append(name('div', 'small', m.description));
    ml.append(it);
  }

  const sv = document.getElementById('services'); sv.replaceChildren();
  if (!d.monitors.length) sv.append(el('div', 'empty', 'Aucun service sur cette page.'));
  for (const m of d.monitors) {
    const [cls, label] = STATUS[m.status] || STATUS[-1];
    const row = el('div', 'card svc');
    row.style.gridColumn = `span ${m.w || 12}`;
    row.style.gridRow = `span ${m.h || 1}`;
    const head = el('div', 'svc-head');
    const badge = el('span', 'badge ' + cls); badge.append(el('span', 'dot ' + cls), document.createTextNode(tx(label)));
    head.append(name('span', 'n', m.name), badge);
    if (m.latency != null) head.append(el('span', 'muted small', Math.round(m.latency) + ' ms'));
    head.append(el('span', 'u', uptimeText(m, d.period_days)));
    row.append(head);
    row.insertAdjacentHTML('beforeend', svcBodyHtml(m.blocks, m.bucket, d.period_days, m.chart));
    sv.append(row);
  }
  document.getElementById('foot').textContent = tx(`Mis à jour le ${fmt(d.updated)}`) + ' · ' + tx('actualisation automatique chaque minute');
  document.getElementById('page').hidden = false;
  document.getElementById('err').hidden = true;
}

async function load() {
  try {
    const r = await fetch('/api/public/status/' + encodeURIComponent(token), { cache: 'no-store' });
    if (r.status === 404) throw new Error(tx("Cette page de statut n'existe pas ou n'est plus accessible."));
    if (!r.ok) throw new Error(tx(`Impossible de charger la page (erreur ${r.status}).`));
    render(await r.json());
  } catch (e) {
    const err = document.getElementById('err');
    err.textContent = e.message; err.hidden = false;
    if (!document.getElementById('page').hidden) err.textContent += ' ' + tx('Dernières données affichées ci-dessous.');
  }
}
load();
setInterval(() => { if (!document.hidden) load(); }, 60000);       // onglet caché : pas de rafraîchissement
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
