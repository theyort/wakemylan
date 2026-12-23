// Carte du réseau, vue vivante : disposition automatique par simulation de forces (code maison, sans
// bibliothèque), états en direct, liens Wi-Fi lus sur le contrôleur Omada (épaisseur et couleur selon le
// signal), zones par sous-réseau ou par groupe, mini-carte, recherche et panneau de détails.
// Les positions épinglées à la souris sont enregistrées (colonnes live_x / live_y), à part du schéma.
import { api, store, can, deviceLabel, ago, groupColor, statusOf, toast } from '../store.js';
import { tx, own } from '../i18n.js';
import { TYPES, ICONS, guessType } from './diagram.js';
import { loadPrefs, savePrefs } from '../ui.js';
import { SOURCES, sourceOf, subnetOf } from './devices.js';

const HUB_TYPES = new Set(['router', 'switch', 'ap']);
const ZONE_COLORS = ['#2563eb', '#16a34a', '#d97706', '#7c3aed', '#db2777', '#0891b2', '#65a30d', '#dc2626'];
const PREFS_KEY = 'wolw-livemap';
const RIPPLE_MS = 2600;


// enveloppe convexe (chaîne monotone d’Andrew)
function hull(pts) {
  if (pts.length < 3) return pts.slice();
  const p = pts.slice().sort((a, b) => a.x - b.x || a.y - b.y);
  const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
  const lower = [], upper = [];
  for (const q of p) { while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop(); lower.push(q); }
  for (const q of p.slice().reverse()) { while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop(); upper.push(q); }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

const loadLivePrefs = () => loadPrefs(PREFS_KEY, { zones: 'subnet', offline: true, anim: true });

export default {
  data: () => ({
    view: { x: -600, y: -400, w: 1200, h: 800 }, pos: {}, prefs: loadLivePrefs(), links: { enabled: false, links: [], aps: [] },
    selId: null, hoverId: null, q: '', found: [], ripples: [], drag: null, pan: null, fullscreen: false, now: Date.now(),
  }),
  computed: {
    editable() { return can('operator'); },
    // box : passerelle de l’interface réseau, sinon un appareil déclaré « Box / routeur »
    gateway() {
      const gw = store.scan?.interface?.gateway, all = Object.values(store.devices);
      return all.find(d => gw && d.ip === gw) || all.find(d => d.icon === 'router') || null;
    },
    linkOf() { return Object.fromEntries(this.links.links.map(l => [l.id, l])); },
    devices() {
      return Object.values(store.devices).filter(d => this.prefs.offline || d.online || d.is_self || d.id === this.gateway?.id
        || d.id === this.selId || this.hasChildren.has(d.id));
    },
    hasChildren() {
      const s = new Set();
      for (const d of Object.values(store.devices)) if (d.parent_id) s.add(d.parent_id);
      for (const l of this.links.links) if (l.up_id) s.add(l.up_id);
      return s;
    },
    // nœuds : appareils + bornes / switchs Omada absents de l’inventaire
    nodes() {
      const gid = this.gateway?.id, out = [];
      for (const d of this.devices) {
        const type = guessType(d, gid);
        const hub = HUB_TYPES.has(type) || this.hasChildren.has(d.id) || d.id === gid;
        out.push({ id: d.id, d, type, hub, r: hub ? 25 : 17 });
      }
      for (const a of this.links.aps) {
        out.push({ id: 'ap:' + a.key, d: null, ghost: a, type: a.wireless ? 'ap' : 'switch', hub: true, r: 23 });
      }
      return out;
    },
    nodeById() { return Object.fromEntries(this.nodes.map(n => [n.id, n])); },
    nodeKey() { return this.nodes.map(n => n.id + (n.hub ? 'h' : '')).join(','); },
    pinKey() { return this.nodes.map(n => n.d && n.d.live_x != null ? `${n.id}:${n.d.live_x},${n.d.live_y}` : '').join(','); },
    // liens : Wi-Fi / filaire lus sur Omada en priorité, puis « branché sur » ; sinon lien supposé vers la box
    edges() {
      const ids = this.nodeById, gid = this.gateway?.id, out = [];
      for (const n of this.nodes) {
        if (!n.d) { if (gid && ids[gid]) out.push({ a: gid, b: n.id, kind: 'wired', up: true }); continue; }
        const d = n.d, l = this.linkOf[d.id];
        const omadaUp = l && (l.up_id ?? (l.up_key ? 'ap:' + l.up_key : null));
        if (l && l.wireless && omadaUp && ids[omadaUp]) {
          out.push({ a: omadaUp, b: d.id, kind: 'wifi', rssi: l.rssi, ssid: l.ssid, up: d.online });
        } else if (d.parent_id && ids[d.parent_id]) {
          out.push({ a: d.parent_id, b: d.id, kind: 'wired', port: d.port, up: d.online });
        } else if (l && omadaUp && ids[omadaUp]) {
          out.push({ a: omadaUp, b: d.id, kind: 'wired', port: l.port, up: d.online });
        } else if (gid && d.id !== gid && ids[gid]) {
          out.push({ a: gid, b: d.id, kind: 'implicit', up: d.online });
        }
      }
      return out;
    },
    edgeKey() { return this.edges.map(e => e.a + '>' + e.b + e.kind).join(','); },
    zoneOf() {
      const z = {};
      for (const n of this.nodes) {
        if (!n.d) continue;
        if (this.prefs.zones === 'subnet') { const s = subnetOf(n.d.ip); z[n.id] = s ? [s] : []; }
        else if (this.prefs.zones === 'group') z[n.id] = (n.d.groups || []).map(g => 'g' + g);
        else z[n.id] = [];
      }
      return z;
    },
    zones() {
      if (this.prefs.zones === 'none') return [];
      const members = {};
      for (const [id, keys] of Object.entries(this.zoneOf)) for (const k of keys) (members[k] ||= []).push(id);
      const keys = Object.keys(members).sort();
      if (this.prefs.zones === 'subnet' && keys.length < 2) return [];       // un seul réseau : rien à distinguer
      return keys.map((k, i) => {
        const g = k.startsWith('g') ? store.groups[k.slice(1)] : null;
        return { key: k, ids: members[k], label: own(g ? g.name : k), color: g ? groupColor(g) : ZONE_COLORS[i % ZONE_COLORS.length] };
      });
    },
    zoneShapes() {
      return this.zones.map(z => {
        const pts = z.ids.map(id => this.pos[id]).filter(Boolean);
        if (!pts.length) return null;
        const h = hull(pts);
        const d = 'M' + h.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' L') + (h.length > 2 ? ' Z' : h.length === 1 ? ' l0.1,0' : '');
        const top = pts.reduce((a, b) => (b.y < a.y ? b : a));
        const cx = pts.reduce((s, p) => s + p.x, 0) / pts.length;
        return { ...z, d, lx: cx, ly: top.y - 58, main: z.key === subnetOf(this.gateway?.ip) };
      }).filter(Boolean);
    },
    sel() { return this.selId != null ? this.nodeById[this.selId] : null; },
    selLink() { return this.sel?.d ? this.linkOf[this.sel.d.id] : null; },
    selUp() {
      const e = this.sel && this.edges.find(x => x.b === this.sel.id && x.kind !== 'implicit');
      if (!e) return null;
      const n = this.nodeById[e.a];
      return n ? { label: own(n.d ? deviceLabel(n.d) : n.ghost.name || tx('Borne Omada')), id: n.d?.id } : null;
    },
    selMonitors() { return this.sel?.d ? Object.values(store.monitors).filter(m => m.device_id === this.sel.d.id) : []; },
    downMonitored() {
      const s = new Set();
      for (const m of Object.values(store.monitors)) if (m.device_id && m.enabled && m.status === 0) s.add(m.device_id);
      return s;
    },
    showLabels() { return this.view.w < 2600; },
    counts() {
      const ds = Object.values(store.devices);
      return { up: ds.filter(d => d.online).length, down: ds.filter(d => !d.online).length,
               wifi: this.links.links.filter(l => l.wireless).length };
    },
    // mini-carte : emprise de tous les nœuds
    bounds() {
      const ps = Object.values(this.pos);
      if (!ps.length) return { x: -500, y: -300, w: 1000, h: 600 };
      const x0 = Math.min(...ps.map(p => p.x)) - 80, y0 = Math.min(...ps.map(p => p.y)) - 80;
      const x1 = Math.max(...ps.map(p => p.x)) + 80, y1 = Math.max(...ps.map(p => p.y)) + 80;
      return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
    },
  },
  watch: {
    // nouveaux appareils, liens changés, filtre : la simulation reprend doucement
    // la simulation ne reprend que si l’ensemble des nœuds ou des liens change (pas à chaque mise à jour d’un appareil)
    nodeKey() { this.relayout(); },
    edgeKey() { this.relayout(); },
    pinKey() { this.relayout(); },
    'prefs.zones'() { this.relayout(); },
    prefs: { deep: true, handler(p) { savePrefs(PREFS_KEY, p); } },
    'store.scan.omada_sync'() { this.loadLinks(); },
    'store.wolPulse'(w) {
      const n = w && this.nodes.find(x => x.d && x.d.mac === w.mac);
      if (n) this.ripple(n.id, 'wol');
    },
  },
  created() {
    this.sim = { nodes: {}, raf: 0, moving: true };   // état de l’animation : hors réactivité (60 images/s)
    this.targets = {};                                 // place calculée de chaque nœud (disposition radiale)
    this.prevOnline = {};
  },
  async mounted() {
    this.unwatchOnline = this.$watch(() => Object.values(store.devices).map(d => d.id + ':' + d.online).join(','), () => this.onlineChanges());
    for (const d of Object.values(store.devices)) this.prevOnline[d.id] = d.online;
    // minuteries et écouteurs posés AVANT l'attente du contrôleur Omada (lente) : quitter la carte pendant le
    // chargement les retire bien ; sinon ils seraient créés après le démontage et ne s'arrêteraient jamais
    this.timer = setInterval(() => { this.now = Date.now(); }, 30000);
    this.linksTimer = setInterval(() => this.loadLinks(), 60000);
    addEventListener('keydown', this.onKey);
    document.addEventListener('fullscreenchange', this.onFs);
    await this.loadLinks();
    if (this.dead) return;
    this.computeTargets();
    this.syncNodes(true);                              // disposition calculée avant le premier affichage
    this.$nextTick(() => this.fit(false));
  },
  beforeUnmount() {
    this.dead = true;
    cancelAnimationFrame(this.sim.raf); cancelAnimationFrame(this.viewRaf);
    clearInterval(this.timer); clearInterval(this.linksTimer);
    this.unwatchOnline?.();
    removeEventListener('keydown', this.onKey);
    document.removeEventListener('fullscreenchange', this.onFs);
  },
  methods: {
    deviceLabel, ago, statusOf, can, tx,
    typeLabel(n) { return TYPES[n.type] || n.type; },
    async loadLinks() {
      try { this.links = await api('/devices/links'); } catch (e) { /* carte utilisable sans Omada */ }
    },
    // ----- disposition ---------------------------------------------------------
    // Chaque appareil n’a qu’un point d’attache (borne, switch, box) : le réseau est un arbre. Disposé en
    // éventail autour de la box (chaque sous-arbre dans son propre secteur, enfants plus loin que leur parent),
    // il ne croise jamais ses liens. L’animation ne fait qu’amener chaque nœud à sa place et écarter les
    // étiquettes qui se touchent.
    computeTargets() {
      const ids = this.nodeById, gid = this.gateway?.id;
      const ROOT = gid != null && ids[gid] ? String(gid) : '0';     // sans box : racine virtuelle (aucun appareil n’a l’id 0)
      const parent = {};
      for (const e of this.edges) if (ids[e.a] && ids[e.b]) parent[String(e.b)] = String(e.a);
      for (const n of this.nodes) {
        const id = String(n.id);
        if (id === ROOT) { delete parent[id]; continue; }
        if (!parent[id]) parent[id] = ROOT;
      }
      for (const n of this.nodes) {                     // boucle de branchements : rattachée à la box
        const id = String(n.id), seen = new Set([id]);
        for (let p = parent[id]; p && p !== ROOT; p = parent[p]) {
          if (seen.has(p)) { parent[id] = ROOT; break; }
          seen.add(p);
        }
      }
      const kids = {};
      for (const [c, p] of Object.entries(parent)) (kids[p] ||= []).push(c);
      const zone = id => (this.zoneOf[id] || [])[0] || '~';
      const ip = id => { const d = ids[id]?.d; return d && d.ip ? d.ip.split('.').reduce((s, x) => s * 256 + Number(x), 0) : 0; };
      const weight = {};
      const w = id => weight[id] ??= kids[id] ? kids[id].reduce((s, c) => s + w(c), 0.6) : 1;
      // enfants voisins regroupés par zone (sous-réseau ou groupe), équipements au milieu de leur zone
      for (const list of Object.values(kids)) {
        list.sort((a, b) => zone(a).localeCompare(zone(b)) || (kids[b] ? 1 : 0) - (kids[a] ? 1 : 0) || ip(a) - ip(b));
      }
      const S = 104, STEP = 175, ROW = 62, T = { [ROOT]: { x: 0, y: 0 } };
      const place = (id, r, a0, a1) => {
        const ch = kids[id];
        if (!ch) return;
        const total = ch.reduce((s, c) => s + w(c), 0), leaves = ch.filter(c => !kids[c]).length;
        let base = id === ROOT ? 190 : r + STEP;
        const angle = (a1 - a0) / total;                  // angle d’un appareil terminal
        let rows = 1;
        if (leaves > 1 && angle * base < S) {
          rows = Math.min(4, Math.ceil(S / (angle * base)));
          if (angle * base * rows < S) base = S / (angle * rows);
        }
        let a = a0, li = 0;
        for (const c of ch) {
          const span = (a1 - a0) * w(c) / total, mid = a + span / 2;
          const rr = kids[c] ? base + (rows - 1) * ROW : base + (li++ % rows) * ROW;
          T[c] = { x: Math.cos(mid) * rr, y: Math.sin(mid) * rr };
          place(c, rr, a, a + span);
          a += span;
        }
      };
      place(ROOT, 0, -Math.PI / 2, Math.PI * 1.5);
      // appareil épinglé (ou en cours de déplacement) : tout ce qui y est branché le suit
      const shift = (id, dx, dy) => { for (const c of kids[id] || []) { T[c].x += dx; T[c].y += dy; shift(c, dx, dy); } };
      const order = [ROOT];
      for (let i = 0; i < order.length; i++) order.push(...(kids[order[i]] || []));
      for (const id of order) {
        const pin = this.pinOf(id);
        if (pin && T[id]) { const dx = pin.x - T[id].x, dy = pin.y - T[id].y; T[id] = { ...pin }; shift(id, dx, dy); }
      }
      this.targets = T;
      this.parentOf = parent;
    },
    pinOf(id) {
      const s = this.sim.nodes[id];
      if (this.drag && String(this.drag.id) === String(id) && this.drag.moved && s) return { x: s.fx, y: s.fy };
      const d = this.nodeById[id]?.d;
      return d && d.live_x != null && d.live_y != null ? { x: d.live_x, y: d.live_y } : null;
    },
    relayout() { this.computeTargets(); this.syncNodes(); this.animate(); },
    syncNodes(jump = false) {
      const sim = this.sim.nodes, keep = new Set();
      for (const n of this.nodes) {
        const id = String(n.id), t = this.targets[id] || { x: 0, y: 0 };
        keep.add(id);
        let s = sim[id];
        if (!s) {
          // nouveau nœud : part de son point d’attache et glisse jusqu’à sa place
          const up = !jump && sim[this.parentOf?.[id]];
          s = sim[id] = jump || !up ? { x: t.x, y: t.y, vx: 0, vy: 0 } : { x: up.x, y: up.y, vx: 0, vy: 0 };
        }
        s.r = n.r;
        const pin = this.pinOf(id);
        if (!(this.drag && String(this.drag.id) === id)) {
          if (pin) { s.fx = pin.x; s.fy = pin.y; } else { s.fx = s.fy = null; }
        }
        if (jump) { s.x = t.x; s.y = t.y; }
      }
      for (const id of Object.keys(sim)) if (!keep.has(id)) delete sim[id];
      this.publish();
    },
    step() {
      const S = this.sim, T = this.targets, list = Object.values(S.nodes);
      for (const [id, s] of Object.entries(S.nodes)) {
        if (s.fx != null) continue;
        const t = T[id];
        if (t) { s.vx += (t.x - s.x) * 0.08; s.vy += (t.y - s.y) * 0.08; }
      }
      // étiquettes qui se touchent : léger écartement
      for (let i = 0; i < list.length; i++) {
        const a = list[i];
        for (let j = i + 1; j < list.length; j++) {
          const b = list[j], dx = b.x - a.x, dy = b.y - a.y, min = a.r + b.r + 30;
          if (Math.abs(dx) > min || Math.abs(dy) > min) continue;
          const dist = Math.hypot(dx, dy) || 0.1;
          if (dist >= min) continue;
          const push = (min - dist) / dist * 0.15;
          a.vx -= dx * push; a.vy -= dy * push; b.vx += dx * push; b.vy += dy * push;
        }
      }
      let moving = 0;
      for (const s of list) {
        if (s.fx != null) { s.x = s.fx; s.y = s.fy; s.vx = s.vy = 0; continue; }
        s.vx *= 0.62; s.vy *= 0.62;
        const mx = Math.max(-80, Math.min(80, s.vx)), my = Math.max(-80, Math.min(80, s.vy));
        s.x += mx; s.y += my;
        moving = Math.max(moving, Math.abs(mx) + Math.abs(my));
      }
      S.moving = moving > 0.05;
    },
    animate() {
      if (!this.prefs.anim) {                           // sans animation : directement à sa place
        for (let i = 0; i < 120; i++) this.step();
        this.publish();
        return;
      }
      this.sim.moving = true;
      if (!this.sim.raf) this.sim.raf = requestAnimationFrame(this.frame);
    },
    frame() {
      this.step();
      this.publish();
      this.sim.raf = this.sim.moving || this.drag ? requestAnimationFrame(this.frame) : 0;
    },
    publish() {
      const out = {};
      for (const [id, s] of Object.entries(this.sim.nodes)) out[id] = { x: s.x, y: s.y };
      this.pos = out;
    },
    // ----- états en direct ---------------------------------------------------
    onlineChanges() {
      for (const d of Object.values(store.devices)) {
        const was = this.prevOnline[d.id];
        if (was !== undefined && was !== d.online) this.ripple(d.id, d.online ? 'up' : 'down');
        this.prevOnline[d.id] = d.online;
      }
    },
    ripple(id, kind) {
      const r = { key: Math.random(), id, kind };
      this.ripples.push(r);
      setTimeout(() => { this.ripples = this.ripples.filter(x => x !== r); }, RIPPLE_MS);
    },
    nodeClass(n) {
      const d = n.d;
      return { ghost: !d, down: d && !d.online, self: d && d.is_self, sel: this.selId === n.id, hub: n.hub,
               alarm: d && this.downMonitored.has(d.id), dim: this.q && this.found.length && !this.found.includes(n.id) };
    },
    // teintes : classes CSS (t-up, t-mid, t-weak, t-down, t-self, t-muted)
    nodeTone(n) { return !n.d ? 't-muted' : n.d.is_self ? 't-self' : n.d.online ? 't-up' : 't-down'; },
    nodeLabel(n) { const s = n.d ? deviceLabel(n.d) : (n.ghost.name || tx('Borne Omada')); return s.length > 22 ? s.slice(0, 21) + '…' : s; },
    edgeTone(e) {
      if (!e.up) return 't-down';
      if (e.kind !== 'wifi' || e.rssi == null) return 't-muted';
      return e.rssi >= -60 ? 't-up' : e.rssi >= -72 ? 't-mid' : 't-down';
    },
    edgeWidth(e) {
      if (e.kind === 'implicit') return 1;
      if (e.kind === 'wifi') return e.rssi == null ? 1.8 : e.rssi >= -60 ? 3 : e.rssi >= -72 ? 2.2 : 1.5;
      return this.nodeById[e.b]?.hub ? 3.2 : 2;
    },
    edgePath(e) {
      const a = this.pos[e.a], b = this.pos[e.b];
      if (!a || !b) return '';
      // liens droits : avec la disposition en éventail, ils ne se croisent pas
      return `M${a.x.toFixed(1)},${a.y.toFixed(1)} L${b.x.toFixed(1)},${b.y.toFixed(1)}`;
    },
    edgeMid(e) { const a = this.pos[e.a], b = this.pos[e.b]; return a && b ? { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } : null; },
    signalBars(rssi) { return rssi == null ? 0 : rssi >= -55 ? 4 : rssi >= -65 ? 3 : rssi >= -75 ? 2 : 1; },
    // ----- vue : ajustement, zoom, déplacement, animation ---------------------
    fit(animate = true) {
      const b = this.bounds, box = this.$refs.svg?.getBoundingClientRect(), ratio = box && box.height ? box.width / box.height : 16 / 9;
      let w = b.w, h = b.h;
      if (w / h > ratio) h = w / ratio; else w = h * ratio;
      this.goTo({ x: b.x - (w - b.w) / 2, y: b.y - (h - b.h) / 2, w, h }, animate);
    },
    goTo(target, animate = true) {
      cancelAnimationFrame(this.viewRaf);
      if (!animate || !this.prefs.anim) { this.view = target; return; }
      const from = { ...this.view }, t0 = performance.now();
      const tick = t => {
        const k = Math.min(1, (t - t0) / 420), e = 1 - Math.pow(1 - k, 3);
        this.view = Object.fromEntries(Object.keys(target).map(key => [key, from[key] + (target[key] - from[key]) * e]));
        if (k < 1) this.viewRaf = requestAnimationFrame(tick);
      };
      this.viewRaf = requestAnimationFrame(tick);
    },
    centerOn(id, zoomW = 900) {
      const p = this.pos[id];
      if (!p) return;
      const k = Math.min(1, zoomW / this.view.w), w = this.view.w * k, h = this.view.h * k;
      this.goTo({ x: p.x - w / 2, y: p.y - h / 2, w, h });
    },
    toSvg(ev) {
      const r = this.$refs.svg.getBoundingClientRect();
      return { x: this.view.x + (ev.clientX - r.left) / r.width * this.view.w, y: this.view.y + (ev.clientY - r.top) / r.height * this.view.h };
    },
    zoom(factor, center) {
      const c = center || { x: this.view.x + this.view.w / 2, y: this.view.y + this.view.h / 2 };
      const w = Math.min(Math.max(this.view.w * factor, 250), 30000), k = w / this.view.w;
      this.view = { x: c.x - (c.x - this.view.x) * k, y: c.y - (c.y - this.view.y) * k, w, h: this.view.h * k };
    },
    onWheel(ev) { ev.preventDefault(); cancelAnimationFrame(this.viewRaf); this.zoom(ev.deltaY > 0 ? 1.12 : 1 / 1.12, this.toSvg(ev)); },
    onDown(ev, n) {
      if (ev.button !== 0) return;
      cancelAnimationFrame(this.viewRaf);
      ev.currentTarget.setPointerCapture?.(ev.pointerId);
      if (n) {
        const s = this.sim.nodes[n.id], pt = this.toSvg(ev);
        this.drag = { id: n.id, dx: s.x - pt.x, dy: s.y - pt.y, moved: false, wasPinned: s.fx != null, x0: ev.clientX, y0: ev.clientY };
      } else {
        this.pan = { x: ev.clientX, y: ev.clientY, view: { ...this.view }, moved: false };
      }
    },
    onMove(ev) {
      if (this.drag) {
        const d = this.drag, s = this.sim.nodes[d.id];
        if (!s) return;
        d.moved ||= Math.hypot(ev.clientX - d.x0, ev.clientY - d.y0) > 4;
        if (!d.moved) return;
        const pt = this.toSvg(ev);
        s.fx = s.x = pt.x + d.dx; s.fy = s.y = pt.y + d.dy;
        this.computeTargets();                          // ce qui y est branché suit
        this.animate();
      } else if (this.pan) {
        const r = this.$refs.svg.getBoundingClientRect(), p = this.pan;
        p.moved ||= Math.hypot(ev.clientX - p.x, ev.clientY - p.y) > 3;
        this.view = { ...p.view, x: p.view.x - (ev.clientX - p.x) / r.width * this.view.w, y: p.view.y - (ev.clientY - p.y) / r.height * this.view.h };
      }
    },
    async onUp(ev) {
      const released = ev?.type === 'pointerup';
      if (this.pan) {
        if (released && !this.pan.moved) this.selId = null;
        this.pan = null;
        return;
      }
      const d = this.drag;
      if (!d) return;
      this.drag = null;
      const n = this.nodeById[d.id], s = this.sim.nodes[d.id];
      if (!d.moved) {
        if (released) this.selId = this.selId === d.id ? null : d.id;
        return;
      }
      // appareil lâché : épinglé là (enregistré pour un opérateur), sinon il repart avec la simulation
      if (n?.d && this.editable) {
        n.d.live_x = s.fx; n.d.live_y = s.fy;
        try { await api(`/devices/${n.d.id}`, { method: 'PATCH', body: { live_x: s.fx, live_y: s.fy } }); }
        catch (e) { toast(e.message, 'down'); }
      } else if (!d.wasPinned) { s.fx = s.fy = null; }
      this.relayout();
    },
    async unpin(n) {
      const s = this.sim.nodes[n.id];
      if (s) { s.fx = s.fy = null; }
      n.d.live_x = n.d.live_y = null;
      this.relayout();
      try { await api(`/devices/${n.d.id}`, { method: 'PATCH', body: { live_x: null, live_y: null } }); }
      catch (e) { toast(e.message, 'down'); }
    },
    async resetLayout() {
      if (!confirm('Libérer tous les appareils épinglés ? La disposition redevient entièrement automatique.')) return;
      await api('/devices/layout/reset?layer=live', { method: 'POST' });
      for (const d of Object.values(store.devices)) { d.live_x = null; d.live_y = null; }
      for (const s of Object.values(this.sim.nodes)) { s.fx = s.fy = null; }
      this.relayout(); setTimeout(() => this.fit(), 700);
    },
    async wake(d) {
      try { await api(`/devices/${d.id}/wake`, { method: 'POST' }); this.ripple(d.id, 'wol'); }
      catch (e) { toast(e.message, 'down'); }
    },
    // ----- recherche ------------------------------------------------------------
    search() {
      const q = this.q.trim().toLowerCase();
      this.found = !q ? [] : this.nodes.filter(n => n.d
        ? [n.d.name, n.d.hostname, n.d.ip, n.d.mac, n.d.vendor].some(v => v && v.toLowerCase().includes(q))
        : (n.ghost.name || '').toLowerCase().includes(q)).map(n => n.id);
    },
    pickFound() {
      if (!this.found.length) return;
      this.selId = this.found[0];
      this.centerOn(this.found[0]);
      this.ripple(this.found[0], 'find');
    },
    // ----- mini-carte -------------------------------------------------------------
    miniDown(ev) { this.miniMove(ev, true); ev.currentTarget.setPointerCapture?.(ev.pointerId); },
    miniMove(ev, force) {
      if (!force && !(ev.buttons & 1)) return;
      const r = ev.currentTarget.getBoundingClientRect(), b = this.bounds;
      const scale = Math.max(b.w / r.width, b.h / r.height);
      const ox = b.x - (r.width * scale - b.w) / 2, oy = b.y - (r.height * scale - b.h) / 2;
      const x = ox + (ev.clientX - r.left) * scale, y = oy + (ev.clientY - r.top) * scale;
      cancelAnimationFrame(this.viewRaf);
      this.view = { ...this.view, x: x - this.view.w / 2, y: y - this.view.h / 2 };
    },
    miniViewBox() {
      const b = this.bounds, ratio = 180 / 120;
      let w = b.w, h = b.h;
      if (w / h > ratio) h = w / ratio; else w = h * ratio;
      return `${b.x - (w - b.w) / 2} ${b.y - (h - b.h) / 2} ${w} ${h}`;
    },
    toggleFs() {
      const el = this.$refs.wrap;
      if (document.fullscreenElement) document.exitFullscreen?.(); else el.requestFullscreen?.();
    },
    onFs() { this.fullscreen = !!document.fullscreenElement; this.$nextTick(() => this.fit()); },
    onKey(ev) {
      if (ev.target.closest?.('select, textarea, input:not([type=checkbox])')) return;
      if (ev.key === 'Escape') this.selId = null;
    },
  },
  setup() { return { store, ICONS, TYPES, SOURCES, sourceOf }; },
  template: `
  <div ref="wrap" class="livemap card" :class="{ 'no-anim': !prefs.anim, fs: fullscreen }">
    <div class="toolbar">
      <input type="search" v-model="q" @input="search" @keydown.enter="pickFound" placeholder="Rechercher un appareil…" style="max-width:240px">
      <span v-if="q" class="muted small">{{ found.length }} résultat(s)</span>
      <select v-model="prefs.zones" class="group-select" aria-label="Zones">
        <option value="subnet">Zones : sous-réseaux</option>
        <option value="group">Zones : groupes</option>
        <option value="none">Sans zones</option>
      </select>
      <label class="check small"><input type="checkbox" v-model="prefs.offline"> Hors ligne</label>
      <label class="check small"><input type="checkbox" v-model="prefs.anim"> Animations</label>
      <div class="chips" style="margin-left:auto">
        <button class="btn sm" @click="zoom(1 / 1.3)" title="Zoom avant">+</button>
        <button class="btn sm" @click="zoom(1.3)" title="Zoom arrière">−</button>
        <button class="btn sm" @click="fit()">⤢ Ajuster</button>
        <button v-if="editable" class="btn sm" @click="resetLayout" title="Libérer tous les appareils épinglés">Disposition automatique</button>
        <button class="btn sm" @click="toggleFs">{{ fullscreen ? 'Quitter le plein écran' : 'Plein écran' }}</button>
      </div>
    </div>
    <div class="livemap-body">
      <svg ref="svg" class="livemap-svg" xmlns="http://www.w3.org/2000/svg" :viewBox="view.x + ' ' + view.y + ' ' + view.w + ' ' + view.h"
           @wheel="onWheel" @pointerdown="onDown($event, null)" @pointermove="onMove" @pointerup="onUp" @pointercancel="onUp">
        <defs>
          <pattern id="lm-grid" width="40" height="40" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="var(--border)"></circle></pattern>
        </defs>
        <rect :x="view.x" :y="view.y" :width="view.w" :height="view.h" fill="url(#lm-grid)"></rect>
        <g class="lm-zones">
          <g v-for="z in zoneShapes" :key="z.key">
            <path :d="z.d" :fill="z.color" :fill-opacity="z.main ? 0.035 : 0.09" :stroke="z.color" :stroke-opacity="z.main ? 0.035 : 0.09" :stroke-width="prefs.zones === 'group' ? 64 : 110"
                  stroke-linejoin="round" stroke-linecap="round"></path>
          </g>
        </g>
        <g class="lm-edges" fill="none">
          <template v-for="e in edges" :key="e.a + '>' + e.b">
            <path :d="edgePath(e)" :stroke-width="edgeWidth(e)" :class="['lm-edge', e.kind, edgeTone(e), { off: !e.up }]"
                  :opacity="e.kind === 'implicit' ? 0.35 : (e.up ? 0.85 : 0.5)"></path>
            <path v-if="e.up && e.kind !== 'implicit'" :d="edgePath(e)" :class="['lm-flow', edgeTone(e)]" :stroke-width="Math.max(1.2, edgeWidth(e) - 0.6)"></path>
          </template>
          <template v-for="e in edges" :key="'l' + e.a + '>' + e.b">
            <text v-if="(selId === e.b || hoverId === e.b) && edgeMid(e) && (e.rssi != null || e.port)" :x="edgeMid(e).x" :y="edgeMid(e).y - 6"
                  text-anchor="middle" class="lm-edge-label">{{ e.rssi != null ? e.rssi + ' dBm' : e.port }}</text>
          </template>
        </g>
        <g v-for="r in ripples" :key="r.key" :transform="pos[r.id] ? 'translate(' + pos[r.id].x + ',' + pos[r.id].y + ')' : ''">
          <circle v-if="pos[r.id]" r="30" :class="['lm-ripple', r.kind]"></circle>
        </g>
        <g v-for="n in nodes" :key="n.id" class="lm-node" :class="nodeClass(n)"
           :transform="pos[n.id] ? 'translate(' + pos[n.id].x.toFixed(1) + ',' + pos[n.id].y.toFixed(1) + ')' : ''"
           @pointerdown.stop="onDown($event, n)" @pointerenter="hoverId = n.id" @pointerleave="hoverId === n.id && (hoverId = null)">
          <circle v-if="nodeClass(n).alarm" :r="n.r + 4" class="lm-pulse"></circle>
          <circle v-if="selId === n.id" :r="n.r + 7" class="lm-halo"></circle>
          <circle :r="n.r" fill="var(--panel)" :class="['lm-ring', nodeTone(n)]" :stroke-width="n.hub ? 3 : 2.2"
                  :stroke-dasharray="n.d ? null : '4 3'"></circle>
          <g transform="translate(-12,-12)" fill="none" stroke="var(--text)" stroke-width="1.7"
             stroke-linecap="round" stroke-linejoin="round"><path :d="ICONS[n.type] || ICONS.other"></path></g>
          <circle v-if="n.d && !n.d.known" :cx="n.r * 0.72" :cy="-n.r * 0.72" r="5" fill="var(--info)" stroke="var(--panel)" stroke-width="1.5"></circle>
          <circle v-if="n.d && n.d.live_x != null" :cx="-n.r * 0.72" :cy="-n.r * 0.72" r="3.5" fill="var(--muted)"></circle>
          <text v-if="showLabels || n.hub || selId === n.id || hoverId === n.id" :y="n.r + 15" text-anchor="middle" class="lm-label">{{ nodeLabel(n) }}</text>
          <text v-if="(selId === n.id || hoverId === n.id) && n.d" :y="n.r + 28" text-anchor="middle" class="lm-sub">{{ n.d.ip || n.d.mac }}</text>
        </g>
        <text v-for="z in zoneShapes.filter(x => !x.main)" :key="'zl' + z.key" :x="z.lx" :y="z.ly" text-anchor="middle" class="lm-zone-label" :fill="z.color">{{ z.label }}</text>
      </svg>

      <div class="lm-stats">
        <span><span class="dot up"></span> {{ counts.up }} en ligne</span>
        <span><span class="dot down"></span> {{ counts.down }} hors ligne</span>
        <span v-if="links.enabled"><span class="dot info"></span> {{ counts.wifi }} en Wi-Fi</span>
      </div>

      <div v-if="sel" class="lm-panel card">
        <div class="t"><b>{{ sel.d ? deviceLabel(sel.d) : (sel.ghost.name || $tx('Borne Omada')) }}</b>
          <button class="btn ghost icon sm" @click="selId = null" title="Fermer">✕</button></div>
        <template v-if="sel.d">
          <div><span class="badge" :class="sel.d.online ? 'up' : 'down'">{{ sel.d.online ? 'En ligne' : 'Hors ligne' }}</span>
            <span class="muted small"> · vu {{ ago(sel.d.last_seen) }}</span></div>
          <dl class="kv small">
            <dt>IP</dt><dd class="mono">{{ sel.d.ip || '—' }}</dd>
            <dt>MAC</dt><dd class="mono">{{ sel.d.mac }}</dd>
            <dt>Type</dt><dd>{{ typeLabel(sel) }}</dd>
            <template v-if="sel.d.vendor"><dt>Fabricant</dt><dd>{{ sel.d.vendor }}</dd></template>
            <dt>Découvert par</dt><dd>{{ SOURCES[sourceOf(sel.d)][0] }}</dd>
            <template v-if="selUp"><dt>Relié à</dt><dd>{{ selUp.label }}</dd></template>
            <template v-if="selLink && selLink.wireless">
              <template v-if="selLink.ssid"><dt>SSID</dt><dd>{{ selLink.ssid }}</dd></template>
              <template v-if="selLink.rssi != null"><dt>Signal</dt><dd>
                <span class="lm-bars"><i v-for="i in 4" :key="i" :class="{ on: i <= signalBars(selLink.rssi) }"></i></span>
                {{ selLink.rssi }} dBm</dd></template>
            </template>
          </dl>
          <div v-if="selMonitors.length" class="lm-mons">
            <router-link v-for="m in selMonitors" :key="m.id" :to="'/monitors/' + m.id" class="small">
              <span class="dot" :class="statusOf(m).cls"></span> {{ m.name }}</router-link>
          </div>
          <div class="lm-actions">
            <router-link :to="'/devices/' + sel.d.id" class="btn sm">Ouvrir la fiche →</router-link>
            <button v-if="editable && !sel.d.online && !sel.d.is_self" class="btn sm" @click="wake(sel.d)"><i class="i-power"></i> Réveiller</button>
            <button v-if="editable && sel.d.live_x != null" class="btn sm" @click="unpin(sel)" title="Rendre sa place à la disposition automatique">Libérer</button>
          </div>
        </template>
        <div v-else class="muted small">Équipement Omada absent de l'inventaire (borne ou switch sur un autre réseau).</div>
      </div>

      <svg class="lm-mini" viewBox="0 0 180 120" @pointerdown="miniDown" @pointermove="miniMove($event)">
        <svg :viewBox="miniViewBox()" width="180" height="120" preserveAspectRatio="xMidYMid meet">
          <circle v-for="n in nodes" :key="n.id" v-show="pos[n.id]" :cx="pos[n.id]?.x" :cy="pos[n.id]?.y" :r="n.hub ? bounds.w / 60 : bounds.w / 110"
                  :class="['lm-dot', n.d && !n.d.online ? 't-down' : n.hub ? 't-hub' : 't-up']"></circle>
          <rect :x="view.x" :y="view.y" :width="view.w" :height="view.h" fill="var(--accent)" fill-opacity="0.08"
                stroke="var(--accent)" :stroke-width="bounds.w / 150"></rect>
        </svg>
      </svg>

      <div class="lm-legend small">
        <span><i class="lg wifi good"></i> Wi-Fi bon</span><span><i class="lg wifi mid"></i> moyen</span>
        <span><i class="lg wifi weak"></i> faible</span><span><i class="lg wired"></i> Filaire</span>
        <span><i class="lg implicit"></i> Non relié</span>
      </div>
      <div v-if="!nodes.length" class="empty diagram-empty">Aucun appareil à afficher.</div>
    </div>
    <div class="muted small diagram-help">Molette : zoom · glisser le fond : déplacer la vue · clic : détails ·
      glisser un appareil : le déplacer<template v-if="editable"> et l'épingler (position enregistrée, « Libérer » pour la rendre)</template>.<br>
      Les liens Wi-Fi et leur signal viennent du contrôleur Omada ; les autres de « Branché sur ».</div>
  </div>`,
};
