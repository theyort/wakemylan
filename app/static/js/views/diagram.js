// Schéma réseau (SVG) : arbre de la topologie « branché sur », icônes par type d'appareil,
// zoom / déplacement, nœuds repositionnables à la souris (positions enregistrées), export SVG / PNG.
import { api, store, can, deviceLabel, ipKey, toast } from '../store.js';
import { tx } from '../i18n.js';

const NODE_W = 196, NODE_H = 58, GAP_X = 26, GAP_Y = 92, LEAF_COLS = 6, LEAF_GAP_Y = 22;

export const TYPES = {
  router: 'Box / routeur', switch: 'Switch', ap: 'Borne Wi-Fi', server: 'Serveur', nas: 'NAS', pc: 'Ordinateur',
  laptop: 'Portable', phone: 'Téléphone', tablet: 'Tablette', tv: 'TV / box multimédia', media: 'Enceinte / multimédia',
  printer: 'Imprimante', camera: 'Caméra', iot: 'Objet connecté', console: 'Console', other: 'Autre',
};

// pictogrammes 24×24 (traits)
export const ICONS = {
  router: 'M3 14h18v5H3zM7 16.5h.01M11 16.5h.01M7 14l-2-6M17 14l2-6M9 6a4 4 0 0 1 6 0',
  switch: 'M3 9h18v6H3zM6 12h.01M9 12h.01M12 12h.01M15 12h.01M18 12h.01',
  ap: 'M12 17v3M8 20h8M12 13a1 1 0 1 0 0 .01M8.5 9.5a5 5 0 0 1 7 0M5.5 6.5a9 9 0 0 1 13 0',
  server: 'M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01',
  nas: 'M6 3h12v18H6zM9 7h6M9 11h6M12 16h.01',
  pc: 'M3 4h18v12H3zM8 20h8M12 16v4',
  laptop: 'M5 5h14v10H5zM2 19h20',
  phone: 'M8 2h8v20H8zM12 18h.01',
  tablet: 'M5 3h14v18H5zM12 18h.01',
  tv: 'M3 5h18v12H3zM8 21l4-4 4 4',
  media: 'M7 3h10v18H7zM12 15a2.5 2.5 0 1 0 0 .01M12 7h.01',
  printer: 'M7 9V3h10v6M5 9h14v8H5zM7 14h10v7H7z',
  camera: 'M3 7h13v10H3zM16 10l5-3v10l-5-3',
  iot: 'M9 9h6v6H9zM9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3',
  console: 'M6 8h12a4 4 0 0 1 0 8H6a4 4 0 0 1 0-8zM8 11v2M7 12h2M16 12h.01M18 11h.01',
  other: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 8v5M12 16h.01',
};

// type deviné tant que l'utilisateur n'en a pas choisi
export function guessType(d, gatewayId) {
  if (d.icon) return d.icon;
  if (d.id === gatewayId) return 'router';
  const h = `${d.name || ''} ${d.hostname || ''}`.toLowerCase(), v = (d.vendor || '').toLowerCase();
  const has = (s, re) => re.test(s);
  if (has(h, /\b(switch|sw-|sw\d)/)) return 'switch';
  if (has(h, /\b(ap-|access ?point|borne|unifi|repeteur|répéteur|extender|mesh)/)) return 'ap';
  if (has(h, /(print|prt-|imprim)/) || has(v, /(brother|epson|canon|hewlett|lexmark|kyocera|xerox)/)) return 'printer';
  if (has(h, /\bnas\b|nas-|synology|qnap/) || has(v, /(synology|qnap)/)) return 'nas';
  if (has(h, /(cam|camera|caméra|ipcam)/)) return 'camera';
  if (has(h, /(phone|mobile|iphone|android|pixel|galaxy|watch)/)) return 'phone';
  if (has(h, /(ipad|tablet|tablette)/)) return 'tablet';
  if (has(h, /(tv|shield|mibox|chromecast|apple-?tv|freebox-?player|box-android)/)) return 'tv';
  if (has(h, /(sonos|speaker|enceinte|ampli|google-home|echo|homepod)/) || has(v, /sonos/)) return 'media';
  if (has(h, /(playstation|ps[45]|xbox|switch-console|nintendo)/)) return 'console';
  if (has(h, /(srv|server|serveur|proxmox|docker|pve|influx|adguard|dns-|pihole|vm-)/)) return 'server';
  if (has(h, /(laptop|portable|surface|macbook|notebook)/)) return 'laptop';
  if (has(h, /(pc-|desktop|workstation|imac)/)) return 'pc';
  if (has(v, /(espressif|tuya|shelly|sonoff|tasmota|velux|signify|philips lighting|ikea)/) || has(h, /(esp32|esp8266|shelly|tasmota|zigbee)/)) return 'iot';
  if (has(v, /raspberry/)) return 'server';
  return 'other';
}

export default {
  inject: ['map'],                       // sélection partagée avec la vue Topologie
  props: { devices: Array, kids: Object, roots: Array, unplaced: Array, gateway: Object },
  data: () => ({ view: { x: 0, y: 0, w: 1200, h: 700 }, drag: null, pan: null, band: null, showUnplaced: false,
                 TYPES, ICONS, NODE_W, NODE_H }),
  computed: {
    // disposition automatique : sous-arbres côte à côte, appareils terminaux en grille sous leur parent
    layout() {
      const pos = {}, edges = [], meta = {};      // meta : bord gauche et bas de la grille d'un parent
      const kids = this.kids, byIp = (a, b) => ipKey(a.ip) - ipKey(b.ip);
      const place = (node, x0, y) => {               // renvoie la largeur occupée
        const children = (kids[node.id] || []).slice().sort(byIp);
        const leaves = children.filter(c => !kids[c.id]), branches = children.filter(c => kids[c.id]);
        let width = 0, rowY = y + NODE_H + GAP_Y;
        const leafCols = Math.min(LEAF_COLS, leaves.length);
        const leafW = leafCols ? leafCols * (NODE_W + GAP_X) - GAP_X : 0;
        const branchW = [];
        let bw = 0;
        // mesure des sous-arbres (passe à blanc)
        for (const b of branches) { const w = measure(b); branchW.push(w); bw += w + GAP_X; }
        bw = bw ? bw - GAP_X : 0;
        width = Math.max(NODE_W, leafW, bw);
        pos[node.id] = { x: x0 + width / 2 - NODE_W / 2, y };
        if (leaves.length) {
          const lx = x0 + width / 2 - leafW / 2;
          leaves.forEach((c, i) => {
            pos[c.id] = { x: lx + (i % LEAF_COLS) * (NODE_W + GAP_X), y: rowY + Math.floor(i / LEAF_COLS) * (NODE_H + LEAF_GAP_Y) };
            edges.push([node.id, c.id, 'leaf']);
          });
          meta[node.id] = { left: lx - GAP_X / 2 };
          rowY += Math.ceil(leaves.length / LEAF_COLS) * (NODE_H + LEAF_GAP_Y) + GAP_Y - LEAF_GAP_Y;
        }
        let bx = x0 + width / 2 - bw / 2;
        branches.forEach((b, i) => { place(b, bx, rowY); edges.push([node.id, b.id, 'branch']); bx += branchW[i] + GAP_X; });
        return width;
      };
      const measure = (node) => {
        const children = kids[node.id] || [];
        const leaves = children.filter(c => !kids[c.id]), branches = children.filter(c => kids[c.id]);
        const leafW = leaves.length ? Math.min(LEAF_COLS, leaves.length) * (NODE_W + GAP_X) - GAP_X : 0;
        const bw = branches.reduce((s, b) => s + measure(b) + GAP_X, 0) - (branches.length ? GAP_X : 0);
        return Math.max(NODE_W, leafW, bw);
      };
      let x = 0;
      for (const r of this.roots) x += place(r, x, 0) + GAP_X * 3;
      if (this.showUnplaced && this.unplaced.length) {
        const maxY = Math.max(0, ...Object.values(pos).map(p => p.y)) + NODE_H + GAP_Y * 1.5;
        this.unplaced.forEach((d, i) => { pos[d.id] = { x: (i % 10) * (NODE_W + GAP_X), y: maxY + Math.floor(i / 10) * (NODE_H + LEAF_GAP_Y) }; });
      }
      // positions choisies à la souris
      for (const d of this.devices) if (pos[d.id] && d.map_x != null && d.map_y != null) pos[d.id] = { x: d.map_x, y: d.map_y };
      return { pos, edges, meta };
    },
    nodes() {
      return Object.keys(this.layout.pos).map(id => store.devices[id]).filter(Boolean);
    },
    gatewayId() { return this.gateway?.id; },
    // types devinés une fois par changement d'appareils, pas à chaque mouvement de souris
    types() { const g = this.gatewayId; return Object.fromEntries(this.nodes.map(d => [d.id, guessType(d, g)])); },
    // panneau de détails : un seul appareil sélectionné
    single() { const ids = this.map.selIds; return ids.length === 1 ? store.devices[ids[0]] : null; },
    bandRect() {
      const b = this.band;
      return b && { x: Math.min(b.x0, b.x1), y: Math.min(b.y0, b.y1), w: Math.abs(b.x1 - b.x0), h: Math.abs(b.y1 - b.y0) };
    },
  },
  mounted() { this.$nextTick(this.fit); },
  methods: {
    deviceLabel,
    typeOf(d) { return guessType(d, this.gatewayId); },
    p(id) { return this.drag?.pos[id] || this.layout.pos[id]; },
    selectOnly(id) { this.map.sel = { [id]: true }; },
    edgePath(a, b, kind) {
      const pa = this.p(a), pb = this.p(b);
      if (!pa || !pb) return '';
      const x1 = pa.x + NODE_W / 2, y1 = pa.y + NODE_H;
      if (kind === 'leaf' && pb.y > y1) {
        // « peigne » : bus horizontal sous le parent, puis descente dans la gouttière à gauche de la colonne
        // (ne traverse jamais un appareil, même sur plusieurs lignes)
        const bus = y1 + GAP_Y / 2, gx = pb.x - GAP_X / 2, my = pb.y + NODE_H / 2;
        return `M${x1},${y1} V${bus} H${gx} V${my} H${pb.x}`;
      }
      const x2 = pb.x + NODE_W / 2, y2 = pb.y;
      const grid = this.layout.meta[a];
      if (kind === 'branch' && grid && y2 - y1 > GAP_Y * 1.5) {
        // sous-réseau placé sous la grille du parent : on la contourne par la gouttière de gauche
        const bus = y1 + GAP_Y / 2, below = y2 - GAP_Y / 2;
        return `M${x1},${y1} V${bus} H${grid.left} V${below} H${x2} V${y2}`;
      }
      const midY = y1 + Math.max(16, (y2 - y1) / 2);
      return `M${x1},${y1} V${midY} H${x2} V${y2}`;
    },
    edgeLabelPos(a, b) {
      const pb = this.p(b);
      return pb ? { x: pb.x + 8, y: pb.y - 5 } : { x: 0, y: 0 };
    },
    label(d) { const s = deviceLabel(d); return s.length > 19 ? s.slice(0, 18) + '…' : s; },
    // ----- vue : ajustement, zoom, déplacement
    fit() {
      const ps = Object.values(this.layout.pos);
      if (!ps.length) return;
      const minX = Math.min(...ps.map(p => p.x)) - 40, minY = Math.min(...ps.map(p => p.y)) - 40;
      const maxX = Math.max(...ps.map(p => p.x)) + NODE_W + 40, maxY = Math.max(...ps.map(p => p.y)) + NODE_H + 40;
      const box = this.$refs.svg?.getBoundingClientRect(), ratio = box ? box.width / box.height : 16 / 9;
      let w = maxX - minX, h = maxY - minY;
      if (w / h > ratio) h = w / ratio; else w = h * ratio;
      this.view = { x: minX - (w - (maxX - minX)) / 2, y: minY - (h - (maxY - minY)) / 2, w, h };
    },
    toSvg(ev) {
      const r = this.$refs.svg.getBoundingClientRect();
      return { x: this.view.x + (ev.clientX - r.left) / r.width * this.view.w, y: this.view.y + (ev.clientY - r.top) / r.height * this.view.h };
    },
    zoom(factor, center) {
      const c = center || { x: this.view.x + this.view.w / 2, y: this.view.y + this.view.h / 2 };
      const w = Math.min(Math.max(this.view.w * factor, 200), 40000), k = w / this.view.w;
      this.view = { x: c.x - (c.x - this.view.x) * k, y: c.y - (c.y - this.view.y) * k, w, h: this.view.h * k };
    },
    onWheel(ev) { ev.preventDefault(); this.zoom(ev.deltaY > 0 ? 1.15 : 1 / 1.15, this.toSvg(ev)); },
    // souris : clic = sélection (Ctrl / Maj + clic : ajouter ou retirer), glisser un appareil = le déplacer
    // avec toute la sélection, glisser le fond = déplacer la vue (Maj : sélection par zone)
    onDown(ev, d) {
      if (ev.button !== 0) return;
      const pt = this.toSvg(ev), multi = ev.ctrlKey || ev.metaKey || ev.shiftKey, editor = can('operator');
      if (d && editor) {
        const sel = this.map.selIds.filter(id => this.layout.pos[id]);
        const ids = !multi && this.map.sel[d.id] && sel.length > 1 ? sel : [d.id];
        const start = Object.fromEntries(ids.map(id => [id, { ...this.layout.pos[id] }]));
        this.drag = { id: d.id, ids, pt0: pt, start, pos: { ...start }, moved: false, multi };
      } else if (d) {
        this.selectOnly(d.id);
      } else if (multi && editor) {
        this.band = { x0: pt.x, y0: pt.y, x1: pt.x, y1: pt.y };
      } else {
        this.pan = { x: ev.clientX, y: ev.clientY, view: { ...this.view }, moved: false };
      }
      ev.currentTarget.setPointerCapture?.(ev.pointerId);
    },
    onMove(ev) {
      if (this.drag) {
        const pt = this.toSvg(ev), d = this.drag;
        const dx = Math.round((pt.x - d.pt0.x) / 4) * 4, dy = Math.round((pt.y - d.pt0.y) / 4) * 4;
        d.moved ||= Math.hypot(dx, dy) > 3;
        if (d.moved) d.pos = Object.fromEntries(d.ids.map(id => [id, { x: d.start[id].x + dx, y: d.start[id].y + dy }]));
      } else if (this.band) {
        const pt = this.toSvg(ev);
        this.band.x1 = pt.x; this.band.y1 = pt.y;
      } else if (this.pan) {
        const r = this.$refs.svg.getBoundingClientRect();
        this.pan.moved ||= Math.hypot(ev.clientX - this.pan.x, ev.clientY - this.pan.y) > 3;
        this.view = { ...this.pan.view, x: this.pan.view.x - (ev.clientX - this.pan.x) / r.width * this.view.w,
                      y: this.pan.view.y - (ev.clientY - this.pan.y) / r.height * this.view.h };
      }
    },
    async onUp(ev) {
      const released = ev?.type === 'pointerup';           // (pointerleave : fin de geste, jamais un clic)
      if (this.band) {
        const b = this.bandRect;
        if (b.w > 3 || b.h > 3) {
          for (const n of this.nodes) {
            const q = this.layout.pos[n.id];
            if (q.x < b.x + b.w && q.x + NODE_W > b.x && q.y < b.y + b.h && q.y + NODE_H > b.y) this.map.sel[n.id] = true;
          }
        }
        this.band = null;
        return;
      }
      if (this.pan) {
        if (released && !this.pan.moved) this.map.clearSel();     // clic sur le fond : tout désélectionner
        this.pan = null;
        return;
      }
      const d = this.drag;
      if (!d) return;
      this.drag = null;
      if (!d.moved) {
        if (!released) return;
        if (d.multi) this.map.toggleSel(d.id); else if (!(this.map.sel[d.id] && this.map.selIds.length > 1)) this.selectOnly(d.id);
        return;
      }
      for (const id of d.ids) {                               // affichage immédiat
        const dev = store.devices[id];
        if (dev) { dev.map_x = d.pos[id].x; dev.map_y = d.pos[id].y; }
      }
      try {
        if (d.ids.length === 1) {
          const q = d.pos[d.id];
          await api(`/devices/${d.id}`, { method: 'PATCH', body: { map_x: q.x, map_y: q.y } });
        } else {
          await api('/devices/positions', { method: 'POST', body: { items: d.ids.map(id => ({ id, ...d.pos[id] })) } });
        }
      } catch (e) { toast(e.message, 'down'); }
    },
    async setType(d, type) {
      try {
        const row = await api(`/devices/${d.id}`, { method: 'PATCH', body: { icon: type || null } });
        store.devices[d.id] = { ...store.devices[d.id], ...row };
      } catch (e) { toast(e.message, 'down'); }
    },
    async resetLayout() {
      if (!confirm('Revenir à la disposition automatique ? Les positions choisies à la souris seront oubliées.')) return;
      await api('/devices/layout/reset', { method: 'POST' });
      for (const d of Object.values(store.devices)) { d.map_x = null; d.map_y = null; }
      this.$nextTick(this.fit);
    },
    // ----- export : couleurs du thème figées dans le fichier
    exportSvg(width, height) {
      const svg = this.$refs.svg.cloneNode(true);
      svg.setAttribute('viewBox', `${this.view.x} ${this.view.y} ${this.view.w} ${this.view.h}`);
      svg.removeAttribute('class');
      if (width) { svg.setAttribute('width', width); svg.setAttribute('height', height); }
      const css = getComputedStyle(this.$refs.svg);
      const vars = ['--bg', '--panel', '--panel-2', '--border', '--text', '--muted', '--up', '--down', '--accent', '--info'];
      let xml = new XMLSerializer().serializeToString(svg);
      for (const v of vars) xml = xml.split(`var(${v})`).join(css.getPropertyValue(v).trim());
      return xml;
    },
    download(blob, name) {
      const url = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement('a'), { href: url, download: name });
      document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 5000);
    },
    saveSvg() { this.download(new Blob([this.exportSvg()], { type: 'image/svg+xml' }), 'wakemylan-schema-reseau.svg'); },
    savePng() {
      const img = new Image(), scale = 2;
      const w = Math.round(this.view.w * scale), h = Math.round(this.view.h * scale);
      img.onload = () => {
        const c = Object.assign(document.createElement('canvas'), { width: w, height: h });
        const ctx = c.getContext('2d');
        ctx.fillStyle = getComputedStyle(document.body).backgroundColor; ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        c.toBlob(b => this.download(b, 'wakemylan-schema-reseau.png'), 'image/png');
      };
      img.onerror = () => toast('Export PNG impossible', 'down');
      img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(this.exportSvg(w, h));
    },
  },
  setup() { return { store, can, tx }; },
  template: `
  <div class="diagram-wrap card">
    <div class="toolbar">
      <div class="chips">
        <button class="btn sm" @click="zoom(1 / 1.3)" title="Zoom avant">+</button>
        <button class="btn sm" @click="zoom(1.3)" title="Zoom arrière">−</button>
        <button class="btn sm" @click="fit">⤢ Ajuster</button>
      </div>
      <label class="check small"><input type="checkbox" v-model="showUnplaced" @change="$nextTick(fit)"> Afficher les appareils non placés ({{ unplaced.length }})</label>
      <div class="chips" style="margin-left:auto">
        <button v-if="can('operator')" class="btn sm" @click="resetLayout">Disposition automatique</button>
        <button class="btn sm" @click="saveSvg">⇩ SVG</button>
        <button class="btn sm" @click="savePng">⇩ PNG</button>
      </div>
    </div>
    <div class="diagram-body">
      <svg ref="svg" class="diagram" xmlns="http://www.w3.org/2000/svg" :viewBox="view.x + ' ' + view.y + ' ' + view.w + ' ' + view.h"
           @wheel="onWheel" @pointerdown="onDown($event, null)" @pointermove="onMove" @pointerup="onUp" @pointerleave="onUp">
        <rect :x="view.x" :y="view.y" :width="view.w" :height="view.h" fill="var(--bg)"></rect>
        <g fill="none" stroke-width="1.6">
          <template v-for="[a, b, kind] in layout.edges" :key="a + '-' + b">
            <path :d="edgePath(a, b, kind)" :stroke="store.devices[b]?.online ? 'var(--muted)' : 'var(--down)'"
                  :stroke-dasharray="store.devices[b]?.online ? null : '5 4'" :opacity="store.devices[b]?.online ? 0.75 : 0.6"></path>
            <text v-if="store.devices[b]?.port" :x="edgeLabelPos(a, b).x" :y="edgeLabelPos(a, b).y" font-size="10"
                  fill="var(--muted)" stroke="none" font-family="system-ui, sans-serif">{{ store.devices[b].port }}</text>
          </template>
        </g>
        <g v-for="d in nodes" :key="d.id" :transform="'translate(' + p(d.id).x + ',' + p(d.id).y + ')'" class="dnode"
           :class="{ sel: map.sel[d.id], dragging: drag && drag.moved && drag.ids.includes(d.id) }" @pointerdown.stop="onDown($event, d)">
          <rect :width="NODE_W" :height="NODE_H" rx="10" fill="var(--panel)" :stroke="map.sel[d.id] ? 'var(--accent)' : d.online ? 'var(--border)' : 'var(--down)'"
                :stroke-width="map.sel[d.id] ? 2.5 : 1.4"></rect>
          <rect x="0" y="0" width="5" :height="NODE_H" rx="2" :fill="d.online ? 'var(--up)' : 'var(--down)'"></rect>
          <g transform="translate(13,17)" fill="none" stroke="var(--text)" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
            <path :d="ICONS[types[d.id]] || ICONS.other"></path>
          </g>
          <text x="46" y="24" font-size="12" font-weight="600" fill="var(--text)" font-family="system-ui, sans-serif">{{ label(d) }}</text>
          <text x="46" y="42" font-size="10.5" fill="var(--muted)" font-family="ui-monospace, monospace">{{ d.ip || d.mac }}</text>
          <title>{{ deviceLabel(d) }} — {{ d.ip }} · {{ d.mac }}{{ d.vendor ? ' · ' + d.vendor : '' }}</title>
        </g>
        <rect v-if="bandRect" :x="bandRect.x" :y="bandRect.y" :width="bandRect.w" :height="bandRect.h" rx="4"
              fill="var(--accent)" fill-opacity="0.08" stroke="var(--accent)" stroke-dasharray="6 4" stroke-width="1.2"></rect>
      </svg>
      <div v-if="single" class="diagram-panel card">
        <div class="t"><b>{{ deviceLabel(single) }}</b>
          <button class="btn ghost icon sm" @click="map.clearSel()">✕</button></div>
        <div class="muted small mono">{{ single.ip }} · {{ single.mac }}</div>
        <div class="muted small">{{ single.vendor }}</div>
        <label v-if="can('operator')" class="field" style="margin-top:8px"><span>Type d'appareil</span>
          <select :value="single.icon || ''" @change="setType(single, $event.target.value)">
            <option value="">Automatique ({{ tx(TYPES[typeOf({ ...single, icon: null })]) }})</option>
            <option v-for="(l, k) in TYPES" :key="k" :value="k">{{ l }}</option>
          </select></label>
        <router-link :to="'/devices/' + single.id" class="btn sm" style="margin-top:8px">Ouvrir la fiche →</router-link>
      </div>
      <div v-if="!nodes.length" class="empty diagram-empty">Aucune topologie : placez d'abord des appareils (vue « Topologie »),
        ou cochez « Afficher les appareils non placés ».</div>
    </div>
    <div class="muted small diagram-help">Molette : zoom · glisser le fond : déplacer la vue · glisser un appareil : le repositionner
      (position enregistrée) · clic : détails et type d'appareil.
      <template v-if="can('operator')"><br>Ctrl ou Maj + clic : sélection multiple · Maj + glisser le fond : sélection par zone ·
        glisser un appareil sélectionné déplace toute la sélection.</template></div>
  </div>`,
};
