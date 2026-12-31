import { store } from './store.js';
import { t } from './i18n.js';

// Briques communes des pages : bandeau de compteurs, bascule d’affichage, en-tête de section repliable,
// pictogramme à pastille d’état et préférences d’affichage mémorisées dans le navigateur.

// préférences relues avec le type de chaque valeur par défaut : une valeur corrompue (autre version, édition
// à la main) est ignorée au lieu de faire planter la page à chaque ouverture
const sameType = (a, b) => (a === null || b === null ? a === b
  : Array.isArray(a) ? Array.isArray(b) : typeof a === typeof b && !Array.isArray(b));
export function loadPrefs(key, def) {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(key) || '{}'); } catch (e) { /* illisible : valeurs par défaut */ }
  const out = { ...def };
  if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
    for (const [k, v] of Object.entries(saved)) {
      if (!(k in def) || sameType(def[k], v)) out[k] = v;
    }
  }
  return out;
}
/** Fait télécharger un fichier (Blob, ou texte) par le navigateur. */
export function downloadBlob(data, name, type = 'text/plain') {
  const url = URL.createObjectURL(data instanceof Blob ? data : new Blob([data], { type }));
  const a = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export function savePrefs(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* navigation privée : non mémorisé */ }
}

// pictogrammes des types de moniteurs (même trait que ceux des appareils)
const DB = 'M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zM5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3';
const MAIL = 'M3 6h18v12H3zM3 7l9 6 9-6';
export const MONITOR_ICONS = {
  ping: 'M3 12h4l2-6 4 12 2-6h6',
  arp: 'M9 3h6v5H9zM12 8v4M5 12h14M5 12v4M19 12v4M12 12v4M3 16h4v4H3zM10 16h4v4h-4zM17 16h4v4h-4z',
  omada: 'M12 18h.01M8.5 14.5a5 5 0 0 1 7 0M5.5 11.5a9 9 0 0 1 13 0M2.5 8.5a13 13 0 0 1 19 0',
  omada_device: 'M3 13h18v6H3zM7 16h.01M11 16h.01M15 16h3M12 13V9M8.5 6.5a5 5 0 0 1 7 0M6 4a8.5 8.5 0 0 1 12 0',
  opnsense: 'M3 5h18v14H3zM3 10h18M3 14h18M9 5v5M15 10v4M9 14v5',
  tcp: 'M9 2v5M15 2v5M7 7h10v4a5 5 0 0 1-10 0zM12 16v6',
  http: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18',
  dns: 'M12 3v18M5 6h12l2 2.5L17 11H5zM19 13H7l-2 2.5L7 18h12z',
  group: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5',
  push: 'M12 20V9M7 14l5-5 5 5M5 4h14',
  mysql: DB, mssql: DB, mongodb: DB, postgres: DB, redis: DB,
  mqtt: 'M12 12h.01M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9 9 0 0 0 0 13M18.5 5.5a9 9 0 0 1 0 13',
  ntp: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2',
  smtp: MAIL, imap: MAIL, pop: MAIL,
};

// pictogrammes des autres pages
export const UI_ICONS = {
  power: 'M12 3v8M6.3 6.3a8 8 0 1 0 11.4 0',
  calendar: 'M4 5h16v15H4zM4 9h16M8 3v4M16 3v4',
  repeat: 'M17 2l3 3-3 3M4 11V9a4 4 0 0 1 4-4h16M7 22l-3-3 3-3M20 13v2a4 4 0 0 1-4 4H4',
  wrench: 'M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z',
  page: 'M5 3h14v18H5zM8 8h8M8 12h8M8 16h5',
  bell: 'M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0',
  chat: 'M4 5h16v11H9l-5 4z',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
};

// bandeau de compteurs : tiles = [{ k, label, n, cls, style, bar, segs, sub, suffix, title }] ; segs = jauge en
// plusieurs couleurs [{ w, cls }] ; un clic émet « pick » avec la clé
export const KpiBar = {
  props: { tiles: { type: Array, required: true }, active: { type: String, default: '' } },
  emits: ['pick'],
  template: `
  <div class="kpis">
    <component :is="t.static ? 'div' : 'button'" v-for="t in tiles" :key="t.k" :type="t.static ? null : 'button'" class="kpi"
            :class="[t.cls, { active: active === t.k, static: t.static, txt: t.text }]" :style="t.style"
            :aria-pressed="active && !t.static ? String(active === t.k) : null" :title="t.title"
            @click="t.static || $emit('pick', t.k)">
      <span class="kpi-label">{{ t.label }}</span>
      <span class="kpi-value">{{ t.n }}<small v-if="t.suffix">{{ t.suffix }}</small></span>
      <span v-if="t.segs" class="kpi-bar segs"><i v-for="(g, i) in t.segs" :key="i" :class="g.cls" :style="{ width: g.w + '%' }"></i></span>
      <span v-else-if="t.bar != null" class="kpi-bar"><i :style="{ width: t.bar + '%' }"></i></span>
      <span v-if="t.sub" class="kpi-sub">{{ t.sub }}</span>
    </component>
  </div>`,
};

// bascule d’affichage : options = [[clé, libellé, info-bulle]]
export const ViewToggle = {
  props: { modelValue: String, options: { type: Array, required: true } },
  emits: ['update:modelValue'],
  template: `
  <div class="seg" role="group" aria-label="Affichage">
    <button v-for="o in options" :key="o[0]" type="button" :class="{ active: modelValue === o[0] }" :title="o[2]"
            :aria-pressed="modelValue === o[0]" @click="$emit('update:modelValue', o[0])">{{ o[1] }}</button>
  </div>`,
};

// en-tête de section repliable : compte des éléments en ligne / en panne, jauge, boutons en emplacement par défaut
export const SecHead = {
  props: { label: String, open: Boolean, up: Number, down: { type: Number, default: 0 }, total: Number,
           color: String, icon: String },
  emits: ['toggle'],
  template: `
  <div class="sec-head" role="button" tabindex="0" :aria-expanded="open" @click="$emit('toggle')"
       @keydown.enter.self="$emit('toggle')" @keydown.space.self.prevent="$emit('toggle')">
    <span class="chev" :class="{ open }">▸</span>
    <span v-if="color" class="gdot" :style="{ background: color }"></span>
    <svg v-else-if="icon" class="sec-ic" viewBox="0 0 24 24"><path :d="icon"></path></svg>
    <b>{{ label }}</b>
    <slot name="badges"></slot>
    <span class="muted small">{{ up }}/{{ total }} en ligne</span>
    <span v-if="down" class="badge down">{{ down }} en panne</span>
    <span class="sec-meter"><i class="m-up" :style="{ width: (total ? 100 * up / total : 0) + '%' }"></i><i class="m-down"
      :style="{ width: (total ? 100 * down / total : 0) + '%' }"></i></span>
    <slot></slot>
  </div>`,
};

// pictogramme dans une pastille colorée selon l’état (up, down, pending, maint, partial ou vide)
export const StateIcon = {
  props: { path: String, cls: { type: String, default: '' }, sm: Boolean, title: String },
  template: `
  <span class="st-ic" :class="[cls || 'none', { sm }]" :title="title">
    <svg viewBox="0 0 24 24"><path :d="path"></path></svg></span>`,
};

/** Membre obligatoire d’un groupe de moniteurs : texte d’info-bulle (nom du groupe), sinon chaîne vide. */
export function memberRequired(m) {
  const g = m.parent_id && store.monitors[m.parent_id];
  return g && g.type === 'group' && m.group_required ? t('Membre obligatoire du groupe « {0} » : s’il tombe, le groupe passe hors ligne', g.name) : '';
}

export const UI_COMPONENTS = { KpiBar, ViewToggle, SecHead, StateIcon };

// barre d’état compacte affichée en haut de chaque page : compteurs globaux cliquables, calculés à partir des
// données déjà reçues en temps réel (aucune requête de plus)
export const StatusStrip = {
  computed: {
    pills() {
      const devs = Object.values(store.devices), mons = Object.values(store.monitors).filter(m => m.enabled);
      const on = devs.filter(d => d.online).length, up = mons.filter(m => m.status === 1).length;
      const down = mons.filter(m => m.status === 0).length, warn = mons.filter(m => m.status === 2 || m.status === 4).length;
      const maint = mons.filter(m => m.status === 3).length, fresh = devs.filter(d => !d.known).length;
      const p = [
        { k: 'dev', value: `${on}/${devs.length}`, label: 'appareils en ligne', dot: 'up', n: devs.length,
          to: { path: '/devices', query: { filter: 'online' } } },
        { k: 'mon', value: `${up}/${mons.length}`, label: 'moniteurs en ligne', dot: down ? 'down' : warn ? 'pending' : 'up', n: mons.length,
          to: { path: '/monitors', query: { filter: 'up' } } },
        { k: 'down', value: down, label: 'en panne', dot: 'down', n: down, cls: down ? 'alert' : '',
          to: { path: '/monitors', query: { filter: 'down' } } },
        { k: 'warn', value: warn, label: 'dégradé(s)', dot: 'pending', n: warn, to: { path: '/monitors', query: { filter: 'warn' } } },
        { k: 'maint', value: maint, label: 'en maintenance', dot: 'maint', n: maint, to: { path: '/monitors', query: { filter: 'maint' } } },
        { k: 'new', value: fresh, label: 'non reconnu(s)', dot: 'info', n: fresh, to: { path: '/devices', query: { filter: 'new' } } },
      ];
      return p;
    },
  },
  template: `
  <nav class="sstrip" aria-label="État du réseau">
    <router-link v-for="p in pills" :key="p.k" :to="p.to" class="spill" :class="[p.cls, { zero: !p.n }]">
      <span class="dot" :class="p.dot"></span><b>{{ p.value }}</b> {{ p.label }}</router-link>
    <span class="sstrip-live live" :class="{ on: store.wsOnline }" :title="store.wsOnline ? 'Temps réel connecté' : 'Reconnexion…'"></span>
  </nav>`,
  setup() { return { store }; },
};

// options d’affichage propres à ce navigateur (Paramètres → Options d’affichage)
export const uiPrefs = Vue.reactive(loadPrefs('wolw-ui', { strip: true, stripPos: 'top', dashFavorites: true }));
Vue.watch(uiPrefs, v => savePrefs('wolw-ui', { ...v }), { deep: true });

// thème : 'auto' suit le système, sinon 'light' ou 'dark'
export function getTheme() {
  try { return localStorage.getItem('wolw-theme') || 'auto'; } catch (e) { return 'auto'; }
}
export function setTheme(v) {
  if (v === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = v;
  try { if (v === 'auto') localStorage.removeItem('wolw-theme'); else localStorage.setItem('wolw-theme', v); } catch (e) { /* stockage indisponible */ }
}
