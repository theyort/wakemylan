// Traductions. Le français est la langue source : chaque texte français sert de clé dans
// /static/i18n/<langue>.json. Une clé contenant {0}, {1}… est un motif (texte dynamique).
//
// - translateTemplate() traduit les modèles Vue avant leur compilation (texte, title, placeholder) ;
// - tx() traduit une valeur affichée (messages du serveur, libellés calculés, erreurs) ;
// - t() traduit une clé et y insère des paramètres.
// Changer de langue recharge la page (les modèles sont traduits au démarrage).

export const LANGS = { fr: 'Français', en: 'English', de: 'Deutsch', it: 'Italiano', es: 'Español' };
const LOCALES = { fr: 'fr-FR', en: 'en-GB', de: 'de-DE', it: 'it-IT', es: 'es-ES' };
const STORE_KEY = 'wolw-lang';

let lang = 'fr';
let dict = {};
let patterns = [];
const cache = new Map();

export const currentLang = () => lang;
export const locale = () => LOCALES[lang] || 'fr-FR';

// formateurs de dates réutilisés (en créer un à chaque date affichée coûte cher) ; les options doivent
// être des constantes, pas des objets recréés à chaque appel
const dtfCache = new Map();
export function dtf(opts) {
  const loc = locale();
  let byOpts = dtfCache.get(loc);
  if (!byOpts) dtfCache.set(loc, byOpts = new WeakMap());
  let f = byOpts.get(opts);
  if (!f) byOpts.set(opts, f = new Intl.DateTimeFormat(loc, opts));
  return f;
}

export function browserLang() {
  try { const l = localStorage.getItem(STORE_KEY); if (LANGS[l]) return l; } catch (e) { /* stockage indisponible */ }
  for (const l of navigator.languages || [navigator.language || 'fr']) {
    const short = String(l).slice(0, 2).toLowerCase();
    if (LANGS[short]) return short;
  }
  return 'fr';
}

export function rememberLang(l) {
  try { localStorage.setItem(STORE_KEY, l); } catch (e) { /* stockage indisponible */ }
}

const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

export async function setupI18n(l) {
  lang = LANGS[l] ? l : 'fr';
  document.documentElement.lang = lang;
  dict = {}; patterns = []; cache.clear();
  if (lang === 'fr') return;
  try {
    const res = await fetch(`/static/i18n/${lang}.json`, { cache: 'no-cache' });
    dict = await res.json();
  } catch (e) { console.warn('Traductions indisponibles', e); return; }
  for (const [k, v] of Object.entries(dict)) {
    if (!/\{\d+\}/.test(k) || typeof v !== 'string') continue;
    const order = [];
    const re = escapeRe(k).replace(/\\\{(\d+)\\\}/g, (_, i) => { order.push(Number(i)); return '([\\s\\S]+?)'; });
    const lit = k.split(/\{\d+\}/);          // texte fixe au début et à la fin : filtre rapide avant la regex
    patterns.push({ key: k, re: new RegExp('^' + re + '$'), out: v, order, weight: k.replace(/\{\d+\}/g, '').length,
                    pre: lit[0], suf: lit[lit.length - 1] });
  }
  patterns.sort((a, b) => b.weight - a.weight);       // motifs les plus précis d'abord
}

const SEPARATORS = [' — ', ' · ', '\n'];
const LIST_SEP = ', ';                                  // dernier recours : listes (« lundi, mardi »)

// traduit une valeur affichée : correspondance exacte, puis motif, puis morceau par morceau
export function tx(value) {
  if (lang === 'fr' || typeof value !== 'string' || !/[A-Za-zÀ-ÿ]/.test(value)) return value;
  if (cache.has(value)) return cache.get(value);
  const out = translate(value);
  if (cache.size >= 5000) cache.delete(cache.keys().next().value);   // on oublie le plus ancien, pas tout
  cache.set(value, out);
  return out;
}

function translate(s) {
  const trimmed = s.trim();
  if (!trimmed) return s;
  const lead = s.slice(0, s.indexOf(trimmed)), trail = s.slice(s.indexOf(trimmed) + trimmed.length);
  if (dict[trimmed] !== undefined) return lead + dict[trimmed] + trail;
  const deco = trimmed.match(/^([—·]\s*)(.+?)(\s*[—·])?$/);
  if (deco && dict[deco[2]] !== undefined) return lead + deco[1] + dict[deco[2]] + (deco[3] || '') + trail;
  for (const p of patterns) {
    if (!trimmed.startsWith(p.pre) || !trimmed.endsWith(p.suf)) continue;   // ne peut pas correspondre
    const m = trimmed.match(p.re);
    if (m) {
      const vals = {};
      p.order.forEach((idx, j) => { vals[idx] = m[j + 1]; });
      // une valeur ne doit pas déborder sur un séparateur absent du motif lui-même
      if (Object.values(vals).some(v => SEPARATORS.some(sep => v.includes(sep) && !p.key.includes(sep)))) continue;
      return lead + p.out.replace(/\{(\d+)\}/g, (_, i) => tx(vals[i] ?? '')) + trail;
    }
  }
  for (const sep of SEPARATORS) {
    if (trimmed.includes(sep)) return lead + trimmed.split(sep).map(tx).join(sep) + trail;
  }
  if (trimmed.includes(LIST_SEP)) {
    const parts = trimmed.split(LIST_SEP), tr = parts.map(tx);
    if (tr.some((x, i) => x !== parts[i])) return lead + tr.join(LIST_SEP) + trail;
  }
  return s;
}

// clé statique + paramètres ({0}, {1}… ou {nom})
export function t(key, params) {
  let s = lang === 'fr' ? key : (dict[key] ?? key);
  if (params !== undefined) {
    const p = Array.isArray(params) || typeof params === 'object' ? params : [params];
    s = s.replace(/\{(\w+)\}/g, (all, k) => (p[k] !== undefined ? tx(String(p[k])) : all));
  }
  return s;
}

// Texte à afficher tel quel (nom choisi par l'utilisateur, phrase déjà traduite) : tx() ne traduit que les
// chaînes simples et laisse passer cet objet.
export const own = s => (typeof s === 'string' ? new String(s) : s);

/** Phrase contenant des noms : tn`${m.name} : en pause`. La phrase est traduite, les noms ne le sont pas. */
export function tn(parts, ...names) {
  const key = parts.reduce((s, p, i) => s + (i ? `{${i - 1}}` : '') + p, '');
  const found = lang === 'fr' ? undefined : dict[key.replace(/\s+/g, ' ').trim()];
  return own((found ?? key).replace(/\{(\d+)\}/g, (_, i) => String(names[i] ?? '')));
}

// ------------------------------------------------------------------ modèles Vue
const TRANSLATABLE_ATTRS = new Set(['title', 'placeholder', 'aria-label', 'label']);
const isText = s => /[A-Za-zÀ-ÿ]{2,}/.test(s);
const escText = s => s.replace(/</g, '&lt;').replace(/\{\{/g, '{ {');
const escAttr = s => s.replace(/"/g, '&quot;');

function translateTag(tag) {
  return tag.replace(/(\s)([:@]?[\w.\-:]+)="([^"]*)"/g, (all, sp, name, val) => {
    if (TRANSLATABLE_ATTRS.has(name) && isText(val)) return `${sp}${name}="${escAttr(t(val.replace(/\s+/g, ' ').trim()))}"`;
    if (name.startsWith(':') && TRANSLATABLE_ATTRS.has(name.slice(1))) return `${sp}${name}="$tx(${val})"`;
    return all;
  });
}

// valeurs saisies par l'utilisateur (noms, notes…) : jamais traduites
// (et les champs purement techniques du journal : chemins, clients, modules — inutile de les passer aux motifs)
const USER_DATA = /(\.(name|title|hostname|username|notes|description|mac|ip|target|device_name|device_ip|monitor_name|device_label)\b|\.http\.(path|client|user|method)\b|\be\.logger\b|deviceLabel\(|shortHost\(|nodeLabel\(|parentName\(|\bname\()/;

function translateText(chunk, exprs) {
  // chunk : texte où chaque {{ expr }} est remplacé par {n}
  const wrap = i => (USER_DATA.test(exprs[i]) ? `{{ ${exprs[i]} }}` : `{{ $tx(${exprs[i]}) }}`);
  const staticPart = chunk.replace(/\{\d+\}/g, ' ');
  if (!isText(staticPart)) return chunk.replace(/\{(\d+)\}/g, (_, i) => wrap(i));
  // séparateurs décoratifs (« — choisir — », « · toutes les … ») : hors de la clé
  const [, lead, core, trail] = chunk.match(/^([\s—·]*)([\s\S]*?)([\s—·]*)$/);
  const key = core.replace(/\s+/g, ' ');
  const tr = dict[key] ?? key;
  return lead + escText(tr).replace(/\{(\d+)\}/g, (_, i) => (exprs[i] !== undefined ? wrap(i) : `{${i}}`)) + trail;
}

export function translateTemplate(tpl) {
  if (lang === 'fr' || typeof tpl !== 'string') return tpl;
  let out = '', buf = '', exprs = [], i = 0;
  const n = tpl.length;
  const flush = () => { if (buf) out += translateText(buf, exprs); buf = ''; exprs = []; };
  while (i < n) {
    if (tpl.startsWith('{{', i)) {
      const j = tpl.indexOf('}}', i + 2);
      exprs.push(tpl.slice(i + 2, j).trim());
      buf += `{${exprs.length - 1}}`;
      i = j + 2;
    } else if (tpl[i] === '<' && /[A-Za-z/!]/.test(tpl[i + 1] || '')) {
      flush();
      let j = i + 1, q = null;
      for (; j < n; j++) {
        const c = tpl[j];
        if (q) { if (c === q) q = null; } else if (c === '"' || c === "'") q = c; else if (c === '>') break;
      }
      out += translateTag(tpl.slice(i, j + 1));
      i = j + 1;
    } else {
      buf += tpl[i++];
    }
  }
  flush();
  return out;
}

// traduit les modèles d'un composant et de ses sous-composants (une seule fois)
const done = new WeakSet();
export function localizeComponent(comp) {
  if (!comp || typeof comp !== 'object' || done.has(comp)) return;
  done.add(comp);
  if (typeof comp.template === 'string') comp.template = translateTemplate(comp.template);
  for (const c of Object.values(comp.components || {})) localizeComponent(c);
}

// boîtes de dialogue natives traduites
const nativeConfirm = window.confirm.bind(window);
window.confirm = msg => nativeConfirm(String(tx(msg)));
