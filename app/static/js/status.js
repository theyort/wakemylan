// Page de statut publique (/status/<jeton>) : affichage sans authentification.
import { setupI18n, browserLang, tx, locale } from '/static/js/i18n.js';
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
const pct = v => v == null ? '—' : (v * 100 === 100 ? '100' : (v * 100).toFixed(2)) + ' %';
const fmt = ts => new Date(ts * 1000).toLocaleString(locale(), { dateStyle: 'medium', timeStyle: 'short' });
const dayLabel = d => new Date(d + 'T12:00').toLocaleDateString(locale(), { weekday: 'short', day: 'numeric', month: 'short' });

function render(d) {
  document.title = tx(`${d.title} — état des services`);
  document.getElementById('title').textContent = d.title;
  document.getElementById('desc').textContent = d.description || '';
  const b = document.getElementById('banner');
  b.className = 'banner ' + d.overall; b.textContent = tx(OVERALL[d.overall] || OVERALL.unknown);

  const ml = document.getElementById('maint-list'); ml.replaceChildren();
  document.getElementById('maints').hidden = !d.maintenances.length;
  for (const m of d.maintenances) {
    const it = el('div', 'maint-item');
    const t = el('div', null); t.append(el('b', null, m.title + ' '), el('span', 'badge ' + (m.active ? 'maint' : 'info'), m.active ? 'en cours' : 'planifiée'));
    it.append(t, el('div', 'muted small', m.active ? `jusqu'au ${fmt(m.end)}` : `du ${fmt(m.start)} au ${fmt(m.end)}`));
    if (m.description) it.append(el('div', 'small', m.description));
    ml.append(it);
  }

  const sv = document.getElementById('services'); sv.replaceChildren();
  if (!d.monitors.length) sv.append(el('div', 'empty', 'Aucun service sur cette page.'));
  for (const m of d.monitors) {
    const [cls, label] = STATUS[m.status] || STATUS[-1];
    const row = el('div', 'svc');
    const head = el('div', 'svc-head');
    const badge = el('span', 'badge ' + cls); badge.append(el('span', 'dot ' + cls), document.createTextNode(tx(label)));
    head.append(el('span', 'n', m.name), badge);
    if (m.latency != null) head.append(el('span', 'muted small', Math.round(m.latency) + ' ms'));
    head.append(el('span', 'u', `24 h : ${pct(m.uptime_24h)} · 30 j : ${pct(m.uptime_30d)} · 90 j : ${pct(m.uptime_90d)}`));
    const days = el('div', 'days');
    for (const day of m.days) {
      const s = el('span');
      let tip;
      if (day.uptime == null) {
        if (day.maint) { s.className = 'dm'; tip = tx('maintenance'); } else tip = tx('pas de données');
      } else {
        const u = day.uptime;
        s.className = u >= 1 ? 'd100' : u >= 0.99 ? 'd99' : u >= 0.95 ? 'd95' : 'dlow';
        tip = pct(u) + (day.maint ? ' ' + tx('(maintenance)') : '');
      }
      s.title = `${dayLabel(day.day)} — ${tip}`; days.append(s);
    }
    const scale = el('div', 'scale');
    scale.append(el('span', 's90', 'il y a 90 jours'), el('span', 's30', 'il y a 30 jours'), el('span', null, "aujourd'hui"));
    row.append(head, days, scale);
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
load(); setInterval(load, 60000);
