// État global, appels API, WebSocket temps réel et utilitaires d'affichage.
const { reactive } = Vue;
import { dtf, own, t, tn } from './i18n.js';

// ---------------------------------------------------------------- API
export async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch('/api' + path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: 'same-origin',
  });
  if (res.status === 401 && !path.startsWith('/auth/')) {
    // session terminée : on coupe aussi le flux temps réel (il ne doit pas survivre au compte suivant)
    store.user = null; disconnectWs(); clearPrivate();
    location.hash = '#/login';
    throw new Error('Session expirée');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* réponse vide */ }
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map(d => (d.msg || '').replace(/^Value error, /, '')).join(' · ');
    throw new Error(msg || `Erreur ${res.status}`);
  }
  return data;
}

export const LOG_MAX = 3000;

// ---------------------------------------------------------------- état
export const store = reactive({
  user: null,
  setupRequired: false,
  version: '',
  ready: false,
  wsOnline: false,
  now: Date.now() / 1000,
  devices: {},        // id -> appareil
  groups: {},         // id -> groupe de machines
  monitors: {},       // id -> moniteur
  events: [],         // derniers événements réseau
  scan: null,
  wolPulse: null,     // dernier Wake-on-LAN envoyé (animation de la carte vivante)
  toasts: [],
  syncs: 0,           // nombre de chargements complets (reconnexion…) : la fiche ouverte se relit
  logs: [],           // journal (administrateurs) : lignes reçues en temps réel
});

// heure de référence des « il y a … » (à la minute près) : inutile de tout redessiner plus souvent, ni quand
// l'onglet est caché (mise à jour immédiate au retour)
const tick = () => { if (!document.hidden) store.now = Date.now() / 1000; };
setInterval(tick, 20000);
document.addEventListener('visibilitychange', tick);

// Chargements : une réponse plus ancienne que celle déjà affichée est ignorée, comme celle d'une session terminée ;
// les événements reçus pendant l'attente sont rejoués dessus (le serveur a pu répondre avant de les connaître).
let session = 0, loadSeq = 0;
const shown = { all: 0, monitors: 0 };
const waiting = new Set();

async function load(request, apply) {
  const mine = session, seq = ++loadSeq, missed = [];
  waiting.add(missed);
  try {
    const data = await request();
    if (mine !== session) return;
    apply(data, seq);
    for (const ev of missed) handle(ev, true);
  } finally { waiting.delete(missed); }
}
const showMonitors = (mons, seq) => {
  if (seq < shown.monitors) return;
  shown.monitors = seq;
  store.monitors = Object.fromEntries(mons.map(m => [m.id, m]));
};

export function loadAll() {
  return load(() => Promise.all([api('/devices'), api('/monitors'), api('/dashboard'), api('/groups')]), ([devs, mons, dash, groups], seq) => {
    showMonitors(mons, seq);
    if (seq < shown.all) return;
    shown.all = seq;
    store.devices = Object.fromEntries(devs.map(d => [d.id, d]));
    store.groups = Object.fromEntries(groups.map(g => [g.id, g]));
    store.events = dash.events;
    store.scan = dash.scan;
    store.syncs++;
  });
}

/** Données temps réel propres au compte connecté, effacées à la fin de la session. */
export function clearPrivate() {
  // tout ce que voyait le compte précédent (un compte au périmètre restreint peut se connecter ensuite),
  // réponses encore attendues comprises
  session++; monLoad = null;
  store.logs = []; store.events = []; store.devices = {}; store.monitors = {}; store.groups = {};
  store.scan = null; store.wolPulse = null; store.toasts = [];
}

export async function refreshAuth() {
  const st = await api('/auth/state');
  store.user = st.user;
  if (!st.user) { disconnectWs(); clearPrivate(); location.hash = '#/login'; return; }
  // MFA désormais imposée à ce compte : seule sa configuration reste accessible
  if (st.user.mfa_setup) { disconnectWs(); clearPrivate(); location.hash = '#/mfa-setup'; return; }
  await loadAll();
}

// ---------------------------------------------------------------- rôles
export const ROLES = {
  admin: { label: 'Administrateur', rank: 3, desc: 'Tous les droits : utilisateurs, groupes, paramètres, toutes les machines.' },
  operator: { label: 'Opérateur', rank: 2, desc: 'Réveiller les machines, gérer appareils et moniteurs de son périmètre.' },
  viewer: { label: 'Lecteur', rank: 1, desc: 'Consultation seule de son périmètre.' },
};
/** L'utilisateur connecté a-t-il au moins ce rôle ? */
export const can = (role) => (ROLES[store.user?.role]?.rank || 0) >= ROLES[role].rank;

// palette des groupes : les plus distinctes d'abord (une couleur libre est proposée par défaut)
export const GROUP_COLORS = [
  '#16a34a', '#2563eb', '#9333ea', '#db2777', '#ea580c', '#ca8a04', '#0891b2', '#64748b',
  '#dc2626', '#0d9488', '#4f46e5', '#65a30d', '#c026d3', '#d97706', '#0284c7', '#059669',
  '#7c3aed', '#e11d48', '#92400e', '#1e3a8a', '#4d7c0f', '#78716c', '#9f1239', '#334155',
];
/** Couleur proposée pour un nouveau groupe : la première encore libre, sinon la moins utilisée. */
export function freeGroupColor(groups) {
  const count = new Map();
  for (const g of Object.values(groups || {})) if (g.color) count.set(g.color.toLowerCase(), (count.get(g.color.toLowerCase()) || 0) + 1);
  return GROUP_COLORS.find(c => !count.has(c))
    || GROUP_COLORS.reduce((best, c) => ((count.get(c) || 0) < (count.get(best) || 0) ? c : best), GROUP_COLORS[0]);
}
export const groupColor = (g) => g?.color || '#64748b';

// un seul chargement à la fois (rafale de battements d'un moniteur pas encore connu, par exemple)
let monLoad = null;
export function refreshMonitors() {
  if (monLoad) return monLoad;
  const mine = monLoad = load(() => api('/monitors'), showMonitors).finally(() => { if (monLoad === mine) monLoad = null; });
  return mine;
}

const TOAST_MAX = 5, TOAST_MS = 7000;
const toastTimers = new Map();
const dropToast = id => { store.toasts = store.toasts.filter(t => t.id !== id); toastTimers.delete(id); };

/** Notification à l’écran. group : { key, many(n), link } — les notifications d’une même rafale (premier
 *  scan, panne d'un switch…) sont réunies en une seule (« 37 nouveaux appareils »). Au plus TOAST_MAX
 *  à la fois : les plus anciennes laissent la place. */
export function toast(text, kind = 'info', link = null, group = null) {
  const same = group && store.toasts.find(x => x.group === group.key);
  if (same) {
    same.n += 1; same.text = group.many(same.n); same.link = group.link ?? same.link;
    clearTimeout(toastTimers.get(same.id));
    toastTimers.set(same.id, setTimeout(() => dropToast(same.id), TOAST_MS));
    return;
  }
  const id = Math.random();
  store.toasts.push({ id, text, kind, link, group: group?.key || null, n: 1 });
  while (store.toasts.length > TOAST_MAX) { clearTimeout(toastTimers.get(store.toasts[0].id)); dropToast(store.toasts[0].id); }
  toastTimers.set(id, setTimeout(() => dropToast(id), TOAST_MS));
}

// ---------------------------------------------------------------- WebSocket
let ws = null, wsTimer = null, wsFails = 0, wsReady = null, wsReadyDone = null;

// Ouvre le temps réel ; la promesse se résout quand les données ont été chargées après l'ouverture
// (rien n'est manqué entre le chargement et les premiers événements), ou dès l'échec de la connexion.
export function connectWs() {
  if (ws) return wsReady;
  wsReady = new Promise(r => { wsReadyDone = r; });
  const done = wsReadyDone;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { store.wsOnline = true; wsFails = 0; loadAll().catch(() => {}).finally(done); };
  ws.onclose = ev => {
    done();
    store.wsOnline = false; ws = null;
    if (!store.user) return;
    wsFails++;
    // fermé par le serveur (session expirée, compte modifié) ou échecs répétés : on revérifie la session,
    // ce qui renvoie vers l'écran de connexion si elle n'est plus valide
    if (ev?.code === 4401 || ev?.code === 4403 || wsFails % 3 === 0) refreshAuth().catch(() => {});
    clearTimeout(wsTimer);
    wsTimer = setTimeout(connectWs, Math.min(30000, 3000 * 2 ** Math.min(wsFails - 1, 4)));   // 3 s … 30 s
  };
  ws.onmessage = ev => {
    try {
      const msg = JSON.parse(ev.data);
      for (const list of waiting) list.push(msg);
      handle(msg);
    } catch (e) { console.error(e); }
  };
  return wsReady;
}

export function disconnectWs() {
  clearTimeout(wsTimer);
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  store.wsOnline = false;
}

setInterval(() => { if (ws && ws.readyState === 1) ws.send('ping'); }, 30000);

// événements rejoués après un chargement : seulement ceux qui changent une donnée affichée, sans notification
const REPLAYED = new Set(['device', 'device_deleted', 'device_event', 'scan', 'heartbeat', 'monitor', 'monitor_state', 'monitor_deleted']);

function handle({ type, data }, replay = false) {
  if (replay && !REPLAYED.has(type)) return;
  switch (type) {
    case 'device': {
      const isNew = !store.devices[data.id];
      store.devices[data.id] = { ...(store.devices[data.id] || {}), ...data };
      if (isNew && !replay) toast(tn`Nouvel appareil : ${deviceLabel(data)}`, 'info', `/devices/${data.id}`,
        { key: 'new-device', many: n => t('{0} nouveaux appareils', n), link: '/devices?filter=new' });
      break;
    }
    case 'device_deleted': delete store.devices[data.id]; break;
    case 'groups_reload': loadAll().catch(() => {}); break;
    case 'auth_changed': refreshAuth().catch(() => {}); break;
    case 'devices_reload': loadAll().catch(() => {}); break;
    case 'device_event': {
      const d = store.devices[data.device_id];
      if (replay && store.events.some(e => e.device_id === data.device_id && e.ts === data.ts && e.type === data.type)) break;
      store.events.unshift({ ...data, label: d ? deviceLabel(d) : null });
      store.events.splice(40);
      break;
    }
    case 'scan': store.scan = data; break;
    case 'logs':
      // lignes figées une fois reçues : pas de suivi réactif (jusqu'à 1 500 lignes rafraîchies toutes les 0,5 s)
      store.logs.push(...data.map(Vue.markRaw));
      if (store.logs.length > LOG_MAX) store.logs.splice(0, store.logs.length - LOG_MAX);
      break;
    case 'heartbeat': {
      const m = store.monitors[data.monitor_id];
      if (!m) { if (!replay) refreshMonitors().catch(() => {}); break; }
      if (replay && m.beats?.some(b => b.ts === data.ts)) break;           // déjà dans la réponse du serveur
      m.status = data.status; m.last_check = data.ts; m.last_latency = data.latency; m.last_msg = data.msg;
      m.fails = data.fails; m.wol_attempts = data.wol_attempts;
      m.beats = [...(m.beats || []), { ts: data.ts, status: data.status, latency: data.latency, msg: data.msg }].slice(-60);
      // comparé au dernier état établi : un essai en cours (« en attente ») entre les deux ne compte pas
      const before = data.settled ?? data.previous;
      if (!replay && before !== data.status && (data.status === 0 || data.status === 4 || (data.status === 1 && [0, 4].includes(before)))) {
        const n = m.name, txt = (isUpdates(m)
          ? { 0: tn`${n} : mises à jour illisibles`, 1: tn`${n} : à jour`, 4: tn`${n} : mise à jour disponible` }
          : { 0: tn`${n} : hors ligne`, 1: tn`${n} : de nouveau en ligne`, 4: tn`${n} : fonctionne partiellement` })[data.status];
        const kind = { 0: 'down', 1: 'up', 4: 'partial' }[data.status];
        // rafale de pannes (switch, box) ou de retours : une seule notification par sorte
        toast(txt, kind, `/monitors/${m.id}`, {
          key: 'mon-' + kind, link: data.status === 1 ? '/monitors' : '/monitors?filter=' + (data.status === 0 ? 'down' : 'warn'),
          many: n => t({ 0: '{0} moniteurs hors ligne', 1: '{0} moniteurs de nouveau en ligne', 4: '{0} moniteurs dégradés' }[data.status], n) });
      }
      break;
    }
    case 'monitor': store.monitors[data.id] = data; break;
    case 'monitor_state': if (store.monitors[data.id]) Object.assign(store.monitors[data.id], { status: data.status, last_msg: data.msg }); break;
    case 'monitor_deleted': delete store.monitors[data.id]; break;
    case 'wol': store.wolPulse = { mac: data.mac, ts: Date.now() }; toast(`Wake-on-LAN envoyé à ${data.mac} (${data.trigger})`, 'pending'); break;
    case 'wol_exhausted': toast(tn`${data.name} : tentatives WoL épuisées, la machine ne se réveille pas`, 'down', `/monitors/${data.monitor_id}`); break;
  }
}

// ---------------------------------------------------------------- formatage
export const STATUS = {
  1: { cls: 'up', label: 'En ligne' },
  0: { cls: 'down', label: 'Hors ligne' },
  2: { cls: 'pending', label: 'En attente' },
  3: { cls: 'maint', label: 'Maintenance' },
  4: { cls: 'partial', label: 'Partiel' },
  [-1]: { cls: '', label: 'Inconnu' },
};
export function statusOf(m) {
  if (m && !m.enabled) return { cls: '', label: 'En pause' };
  const s = STATUS[m?.status] || STATUS[-1];
  // mises à jour du pare-feu : ni « en ligne » ni « partiel »
  return m && isUpdates(m) ? { ...s, label: { 1: stateWords(m).up, 0: stateWords(m).down, 4: stateWords(m).partial }[m.status] || s.label } : s;
}

export function deviceLabel(d) {
  return d.name || shortHost(d.hostname) || d.ip || d.mac;
}
export function shortHost(h) {
  return h ? h.split('.')[0] : '';
}

export function ago(ts) {
  if (!ts) return 'jamais';
  const s = Math.max(0, store.now - ts);
  if (s < 45) return "à l'instant";
  if (s < 3600) return `il y a ${Math.round(s / 60)} min`;
  if (s < 86400) return `il y a ${Math.round(s / 3600)} h`;
  if (s < 86400 * 30) return `il y a ${Math.round(s / 86400)} j`;
  return dateTime(ts);
}

export { dtf };
const DATE_TIME = { dateStyle: 'short', timeStyle: 'medium' };

export function dateTime(ts) {
  if (!ts) return '—';
  return dtf(DATE_TIME).format(ts * 1000);
}

export function duration(s) {
  s = Math.round(s);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} j ${Math.floor((s % 86400) / 3600)} h`;
}

/** Durée réglée par l’utilisateur, sans arrondi : 28800 -> « 8 h », 5400 -> « 90 min », 90 -> « 90 s ». */
export function exactDuration(s) {
  s = Number(s) || 0;
  const [n, unit] = [[86400, 'j'], [3600, 'h'], [60, 'min']].find(([n]) => s >= n && s % n === 0) || [1, 's'];
  return n === 86400 && s === n ? '24 h' : `${s / n} ${unit}`;
}

export function pct(v) {
  if (v === null || v === undefined) return '—';
  const p = v * 100;
  return (p === 100 ? '100' : p.toFixed(p >= 99 ? 2 : 1)) + ' %';
}

export function ms(v) {
  return v === null || v === undefined ? '—' : `${Math.round(v * 10) / 10} ms`;
}

export function ipKey(ip) {
  if (!ip) return Infinity;
  return ip.split('.').reduce((a, n) => a * 256 + Number(n), 0);
}

export const EVENT_INFO = {
  new: { icon: '✦', label: 'Nouvel appareil détecté' },
  online: { icon: '▲', label: 'En ligne' },
  offline: { icon: '▼', label: 'Hors ligne' },
  ip_change: { icon: '⇄', label: 'Changement d\'adresse IP' },
  ip_added: { icon: '+', label: 'Nouvelle adresse IP (en plus de la principale)' },
  merged: { icon: '⇉', label: 'Appareil fusionné (adresse MAC ajoutée)' },
  mac_primary: { icon: '⇄', label: 'Adresse MAC principale changée' },
  mac_removed: { icon: '−', label: 'Adresse MAC détachée' },
};

export const MONITOR_LABELS = { ping: 'Ping', arp: 'Présence ARP', omada: 'Wi-Fi Omada', omada_device: 'Équipement Omada', opnsense: 'OPNsense', tcp: 'Port TCP', http: 'HTTP(S)', dns: 'DNS', group: 'Groupe', push: 'Push HTTP',
  mysql: 'MariaDB / MySQL', mssql: 'SQL Server', mongodb: 'MongoDB', postgres: 'PostgreSQL', redis: 'Redis',
  mqtt: 'MQTT', ntp: 'NTP', smtp: 'SMTP', imap: 'IMAP', pop: 'POP3' };

// règle d'un groupe, en clair
// moniteurs rangés sous leur groupe (récursif), en gardant le tri de la liste reçue : les groupes en
// premier, puis les moniteurs indépendants ou dont le groupe n’est pas dans la liste ; closed = groupes repliés ;
// lignes { m, depth, n } (n = membres)
export function monitorTree(list, closed = {}) {
  const kids = {}, ids = new Set(list.map(m => m.id));
  for (const m of list) if (ids.has(m.parent_id)) (kids[m.parent_id] ||= []).push(m);
  const out = [], seen = new Set();
  const walk = (m, depth) => {
    if (seen.has(m.id)) return;
    seen.add(m.id); out.push({ m, depth, n: (kids[m.id] || []).length });
    if (!closed[m.id]) for (const c of kids[m.id] || []) walk(c, depth + 1);
  };
  const roots = list.filter(m => !ids.has(m.parent_id));
  roots.filter(m => m.type === 'group').forEach(m => walk(m, 0));
  roots.filter(m => m.type !== 'group').forEach(m => walk(m, 0));
  return out;
}

// même arborescence et même ordre que la liste des moniteurs, pour en choisir dans un formulaire ;
// treeLabel : texte d’une option de liste déroulante, en retrait sous son groupe dès le premier niveau
export const pickTree = (keep = () => true) => monitorTree(Object.values(store.monitors).filter(keep)
  .sort((a, b) => a.name.localeCompare(b.name)));
export const treeLabel = ({ m, depth }) => own((depth ? '\u00a0'.repeat(6 * depth) + '↳ ' : '') + m.name);

export function groupRule(m) {
  const c = m.config || {};
  const req = (m.members || []).filter(x => x.required).length;
  const parts = [];
  if (req) parts.push(`${req} obligatoire(s)`);
  if ((m.members || []).length > req) {
    parts.push(`en ligne si ${c.up_min == null ? 'tous les facultatifs' : 'au moins ' + c.up_min + ' facultatif(s)'} répondent`);
    parts.push(c.down_below === 0 ? 'jamais en défaut à cause des facultatifs'
      : `en défaut sous ${c.down_below == null ? 'tous les' : c.down_below} facultatif(s)`);
  }
  return parts.join(' · ') || 'aucun membre';
}

// cibles OPNsense : passerelle (latence mesurée par le pare-feu), pair WireGuard, mises à jour ; sinon un service
const opnTarget = prefix => m => m.type === 'opnsense' && (m.target || '').startsWith(prefix);
export const isGateway = opnTarget('gw:');
export const isPeer = opnTarget('wg:');
export const isUpdates = opnTarget('fw:updates');

/** Service OPNsense dont l’état ne dit pas ce que l’on croit : OPNsense annonce toujours « en marche » une instance
 *  WireGuard activée, et dpinger est le programme qui teste la passerelle, pas la passerelle. */
export function misleading(m) {
  if (m.type !== 'opnsense') return '';
  if (/^wireguard(\/|$)/.test(m.target || '')) return 'OPNsense indique ce service en marche même si aucun pair n’est connecté. Pour surveiller le tunnel, choisissez plutôt un pair dans « Pairs WireGuard ».';
  if (/^dpinger(\/|$)/.test(m.target || '')) return 'Ce service est le programme qui teste la passerelle : il reste en marche même si elle est hors ligne. Choisissez plutôt la passerelle dans « Passerelles ».';
  return '';
}

/** Présence Wi-Fi ou équipement : lus sur le contrôleur Omada, par l’adresse MAC. */
export const isOmada = m => m.type === 'omada' || m.type === 'omada_device';

/** Le moniteur mesure-t-il un temps de réponse ? Sinon il ne connaît qu’un état : service du pare-feu,
 *  présence Wi-Fi, équipement Omada, groupe. Push HTTP : seulement si la machine envoie un temps (?ping=). */
export function hasLatency(m) {
  if (m.type === 'group' || isOmada(m)) return false;
  if (m.type === 'opnsense') return isGateway(m);
  if (m.type === 'push') return m.last_latency != null || m.avg_latency_24h != null;
  return true;
}

/** Mots décrivant l’état selon ce qui est surveillé. */
const STATE_WORDS = {
  service: { title: 'État du service', up: 'En marche', down: 'Arrêté' },
  wifi: { title: 'Connexion', up: 'Connecté', down: 'Déconnecté' },
  updates: { title: 'Mises à jour', up: 'À jour', partial: 'Mise à jour disponible', tile: 'Disponible', down: 'Illisibles' },
  other: { title: 'État', up: 'En ligne', down: 'Hors ligne' },
};
export const stateWords = m => STATE_WORDS[isUpdates(m) ? 'updates' : isOmada(m) || isPeer(m) ? 'wifi'
  : m.type === 'opnsense' && !isGateway(m) ? 'service' : 'other'];

// cible lisible d'un moniteur
export function monitorTarget(m) {
  if (m.type === 'group') return `${(m.members || []).length} membre(s) · ${groupRule(m)}`;
  if (isUpdates(m)) return 'OPNsense · ' + t('mises à jour');
  if (m.type === 'opnsense') {
    return 'OPNsense · ' + (m.target || '').replace(/^gw:/, t('passerelle') + ' ').replace(/^wg:/, t('pair WireGuard') + ' ');
  }
  if (m.type === 'push') return m.last_push ? `dernier battement ${ago(m.last_push)}` : 'en attente du premier battement';
  const host = m.device_ip || m.target || '';
  if (m.type === 'mqtt' && m.config?.topic) return `${host}:${m.config.port} · ${m.config.topic}`;
  if (m.type === 'tcp' || (m.config && 'port' in m.config && m.type !== 'http')) return `${host}:${m.config?.port ?? '?'}`;
  if (m.type === 'dns') return `${m.target} (${m.config?.rtype || 'A'}${m.config?.server ? ' @ ' + m.config.server : ''})`;
  return host;
}
