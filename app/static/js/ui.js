// Briques communes des pages : bandeau de compteurs, bascule d’affichage, en-tête de section repliable,
// pictogramme à pastille d’état et préférences d’affichage mémorisées dans le navigateur.

export function loadPrefs(key, def) {
  try { return { ...def, ...JSON.parse(localStorage.getItem(key) || '{}') }; } catch (e) { return { ...def }; }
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

// bandeau de compteurs : tiles = [{ k, label, n, cls, bar, sub, suffix }] ; un clic émet « pick » avec la clé
export const KpiBar = {
  props: { tiles: { type: Array, required: true }, active: { type: String, default: '' } },
  emits: ['pick'],
  template: `
  <div class="kpis">
    <button v-for="t in tiles" :key="t.k" type="button" class="kpi" :class="[t.cls, { active: active === t.k }]"
            :aria-pressed="active === t.k" @click="$emit('pick', t.k)">
      <span class="kpi-label">{{ t.label }}</span>
      <span class="kpi-value">{{ t.n }}<small v-if="t.suffix">{{ t.suffix }}</small></span>
      <span v-if="t.bar != null" class="kpi-bar"><i :style="{ width: t.bar + '%' }"></i></span>
      <span v-else-if="t.sub" class="kpi-sub">{{ t.sub }}</span>
    </button>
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

export const UI_COMPONENTS = { KpiBar, ViewToggle, SecHead, StateIcon };
