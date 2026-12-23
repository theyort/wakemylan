// Carte du réseau : topologie (à quoi chaque appareil est branché) et vue par groupe.
// Réaffectation : glisser-déposer à la souris, ou bouton ✎ (menus « Branché sur… » et « Permuter avec… »,
// utilisables au tactile).
import { api, store, can, deviceLabel, shortHost, ipKey, groupColor, toast } from '../store.js';
import { tx, tn, own } from '../i18n.js';
import NetworkDiagram from './diagram.js';
import LiveMap from './livemap.js';

const byIp = (a, b) => ipKey(a.ip) - ipKey(b.ip);
const DRAG_TYPE = 'application/x-wolw-device';

// nœud récursif de l'arbre
const TreeNode = {
  name: 'TreeNode',
  inject: ['map'],
  props: { node: Object, kids: Object, depth: { type: Number, default: 0 } },
  data() { return { open: this.depth < 2, editing: false }; },
  computed: {
    children() { return (this.kids[this.node.id] || []).slice().sort(byIp); },
    stats() {
      const walk = id => (this.kids[id] || []).reduce((acc, c) => {
        const sub = walk(c.id);
        return [acc[0] + (c.online ? 1 : 0) + sub[0], acc[1] + 1 + sub[1]];
      }, [0, 0]);
      return walk(this.node.id);
    },
    isOver() { return this.map.dnd.overId === this.node.id; },
    isDragged() { return this.map.dnd.dragIds.includes(this.node.id); },
  },
  methods: {
    deviceLabel,
    onDragOver(ev) {
      ev.stopPropagation();                // survoler un nœud ne vise jamais la zone « racine »
      if (this.map.dnd.zone) this.map.dnd.zone = null;
      if (!this.map.canDrop(this.map.dnd.dragId, this.node.id)) { if (this.isOver) this.map.dnd.overId = null; return; }
      ev.preventDefault();                 // autorise le dépôt ici
      ev.dataTransfer.dropEffect = 'move';
      this.map.dnd.overId = this.node.id;
    },
    onDragLeave(ev) {
      if (!ev.currentTarget.contains(ev.relatedTarget) && this.isOver) this.map.dnd.overId = null;
    },
    onDrop(ev) {
      ev.preventDefault(); ev.stopPropagation();
      const id = this.map.dnd.dragId;
      this.map.endDrag();
      if (this.map.canDrop(id, this.node.id)) { this.open = true; this.map.placeMany(this.map.dragIds(id), this.node.id); }
    },
    async choose(value) {
      this.editing = false;
      if (value === '') return;
      await this.map.place(this.node.id, value === 'none' ? null : Number(value));
    },
    async swapWith(ev) {
      const v = ev.target.value;
      ev.target.value = '';
      if (!v) return;
      if (await this.map.swap(this.node.id, Number(v))) this.editing = false;
    },
  },
  template: `
  <li>
    <div class="node" :class="{ off: !node.online, over: isOver, dragging: isDragged, picked: map.sel[node.id] }"
         :draggable="map.editable" @dragstart.stop="map.startDrag($event, node.id)" @dragend="map.endDrag()"
         @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop">
      <button v-if="children.length" class="toggle" @click="open = !open" :title="open ? 'Replier' : 'Déplier'">{{ open ? '−' : '+' }}</button>
      <span v-else class="toggle-space"></span>
      <input v-if="map.editable" type="checkbox" class="pick" :checked="!!map.sel[node.id]" @change="map.toggleSel(node.id)"
             title="Sélectionner (pour déplacer plusieurs appareils ensemble)">
      <span v-if="map.editable" class="grip" title="Glisser pour brancher ailleurs">⠿</span>
      <span class="dot" :class="node.online ? 'up' : 'down'"></span>
      <router-link :to="'/devices/' + node.id" class="n" draggable="false">{{ deviceLabel(node) }}</router-link>
      <span class="mono muted small">{{ node.ip }}</span>
      <span v-if="node.port" class="badge">{{ node.port }}</span>
      <span v-if="node.vendor" class="muted small vendor">{{ node.vendor }}</span>
      <span v-if="children.length" class="badge" :title="stats[0] + ' en ligne sur ' + stats[1]">{{ stats[0] }}/{{ stats[1] }}</span>
      <button v-if="map.editable" class="btn ghost icon sm node-edit" @click="editing = !editing" title="Changer le branchement">✎</button>
    </div>
    <div v-if="editing" class="node-select">
      <select @change="choose($event.target.value)" :value="''">
        <option value="">Branché sur…</option>
        <option value="none">— détacher (non placé) —</option>
        <option v-for="p in map.parentsFor(node.id)" :key="p.id" :value="p.id" :disabled="p.id === node.parent_id">{{ p.label }}</option>
      </select>
      <!-- remplacement d'un équipement (nouvelle box, nouveau switch) : il prend la place de l'ancien -->
      <select @change="swapWith" :value="''" title="L'autre appareil prend sa place et récupère les appareils qui y sont branchés">
        <option value="">Permuter avec…</option>
        <option v-for="p in map.swapCandidates(node.id)" :key="p.id" :value="p.id">{{ p.label }}</option>
      </select>
      <button class="btn sm" @click="editing = false">Annuler</button>
    </div>
    <ul v-if="children.length && open">
      <tree-node v-for="c in children" :key="c.id" :node="c" :kids="kids" :depth="depth + 1"></tree-node>
    </ul>
  </li>`,
};

export default {
  components: { TreeNode, NetworkDiagram, LiveMap },
  provide() { return { map: this }; },
  data: () => ({ view: 'tree', q: '', busy: {}, sel: {}, dnd: { dragId: null, dragIds: [], overId: null, zone: null },
         gdnd: { id: null, from: null, over: null, copy: false } }),
  computed: {
    editable() { return can('operator'); },
    groupEditable() { return can('admin'); },          // groupes d'une machine : administrateurs seulement
    devices() { return Object.values(store.devices); },
    gateway() {
      const gw = store.scan?.interface?.gateway;
      return this.devices.find(d => d.ip === gw) || null;
    },
    // enfants par parent ; les appareils sans parent mais qui en ont (switch, borne) sont des racines
    kids() {
      const k = {};
      for (const d of this.devices) if (d.parent_id && store.devices[d.parent_id]) (k[d.parent_id] ||= []).push(d);
      return k;
    },
    roots() {
      const r = this.devices.filter(d => (!d.parent_id || !store.devices[d.parent_id]) && (this.kids[d.id] || d === this.gateway));
      return r.sort((a, b) => (b === this.gateway) - (a === this.gateway) || byIp(a, b));
    },
    unplaced() {
      const q = this.q.trim().toLowerCase();
      return this.devices
        .filter(d => (!d.parent_id || !store.devices[d.parent_id]) && !this.kids[d.id] && d !== this.gateway)
        .filter(d => !q || [d.name, d.hostname, d.ip, d.mac, d.vendor].some(v => v && v.toLowerCase().includes(q)))
        .sort(byIp);
    },
    // sélection multiple (appareils encore présents)
    selIds() { return Object.keys(this.sel).map(Number).filter(id => store.devices[id]); },
    allUnplacedPicked() { return this.unplaced.length > 0 && this.unplaced.every(d => this.sel[d.id]); },
    hubs() { return new Set([...Object.keys(this.kids).map(Number), ...(this.gateway ? [this.gateway.id] : [])]); },
    groups() {
      const list = Object.values(store.groups).sort((a, b) => a.name.localeCompare(b.name)).map(g => ({
        ...g, devices: this.devices.filter(d => d.groups?.includes(g.id)).sort(byIp),
      }));
      const none = this.devices.filter(d => !d.groups?.length).sort(byIp);
      // « Sans groupe » reste affiché pendant un glisser, pour pouvoir y déposer une machine
      if (none.length || this.gdnd.id) list.push({ id: 'none', name: tx('Sans groupe'), color: null, devices: none });
      return list;
    },
  },
  watch: { view() { this.clearSel(); } },          // sélection propre à chaque vue
  mounted() { addEventListener('keydown', this.onKey); },
  beforeUnmount() { removeEventListener('keydown', this.onKey); },
  methods: {
    can, deviceLabel, shortHost, groupColor,
    onKey(ev) {
      if (ev.key === 'Escape' && this.selIds.length && !ev.target.closest?.('select, textarea, input:not([type=checkbox])')) this.clearSel();
    },
    toggleSel(id) { if (this.sel[id]) delete this.sel[id]; else this.sel[id] = true; },
    clearSel() { this.sel = {}; },
    toggleUnplaced() {
      const all = this.allUnplacedPicked;
      for (const d of this.unplaced) { if (all) delete this.sel[d.id]; else this.sel[d.id] = true; }
    },
    // appareils emmenés par un glisser : toute la sélection si l'appareil saisi en fait partie
    dragIds(id) { return this.sel[id] && this.selIds.length > 1 ? this.selIds : [id]; },
    // un appareil et tous ses descendants (on ne peut pas le brancher sur l'un d'eux)
    subtree(id) {
      const out = new Set([id]);
      const stack = [id];
      while (stack.length) for (const c of this.kids[stack.pop()] || []) if (!out.has(c.id)) { out.add(c.id); stack.push(c.id); }
      return out;
    },
    canDrop(dragId, targetId) {
      if (!dragId || !targetId || !this.editable) return false;
      const ids = this.dragIds(dragId);
      if (ids.every(id => store.devices[id]?.parent_id === targetId)) return false;   // déjà branchés là
      return !ids.some(id => this.subtree(id).has(targetId));
    },
    // points de branchement possibles pour un appareil : box / switch / bornes d'abord
    parentsFor(idOrIds) {
      const excluded = new Set();
      for (const id of [].concat(idOrIds || [])) for (const x of this.subtree(id)) excluded.add(x);
      return this.devices.filter(d => !excluded.has(d.id))
        .sort((a, b) => this.hubs.has(b.id) - this.hubs.has(a.id) || byIp(a, b))
        .map(d => ({ id: d.id, label: own(`${this.hubs.has(d.id) ? '★ ' : ''}${deviceLabel(d)} — ${d.ip || d.mac}`) }));
    },
    // permutation : tous les autres appareils, nouveaux (non placés) d'abord, puis box / switch / bornes
    swapCandidates(id) {
      const placed = d => (d.parent_id && store.devices[d.parent_id]) || this.kids[d.id] || d === this.gateway;
      const rank = d => (!placed(d) ? 0 : this.hubs.has(d.id) ? 1 : 2);
      return this.devices.filter(d => d.id !== id)
        .sort((a, b) => rank(a) - rank(b) || byIp(a, b))
        .map(d => ({ id: d.id, label: own(`${placed(d) ? (this.hubs.has(d.id) ? '★ ' : '') : '＋ '}${deviceLabel(d)} — ${d.ip || d.mac}`) }));
    },
    // remplacement d'un équipement : b prend la place de a (branchement, port, position, appareils
    // branchés) et a celle de b ; renvoie true si effectué
    async swap(a, b) {
      const da = store.devices[a], db_ = store.devices[b];
      if (!da || !db_) return false;
      const old = deviceLabel(da), neu = deviceLabel(db_);
      const n = (this.kids[a] || []).filter(c => c.id !== b).length;
      if (!confirm(n ? tn`Permuter ${old} et ${neu} ? ${neu} prend la place de ${old} et récupère ses ${n} appareil(s) branché(s), et inversement.`
        : tn`Permuter ${old} et ${neu} ? ${neu} prend la place de ${old}, et inversement.`)) return false;
      this.busy[a] = this.busy[b] = true;
      try {
        const rows = await api('/devices/swap', { method: 'POST', body: { a, b } });
        for (const row of rows) store.devices[row.id] = { ...store.devices[row.id], ...row };
        toast(tn`${deviceLabel(db_)} a pris la place de ${deviceLabel(da)}`, 'up');
        return true;
      } catch (e) { toast(e.message, 'down'); return false; }
      finally { this.busy[a] = this.busy[b] = false; }
    },
    startDrag(ev, id) {
      if (!this.editable) return;
      const ids = this.dragIds(id);
      this.dnd.dragId = id; this.dnd.dragIds = ids;
      ev.dataTransfer.effectAllowed = 'move';
      ev.dataTransfer.setData(DRAG_TYPE, String(id));
      ev.dataTransfer.setData('text/plain', ids.length > 1 ? tx(`${ids.length} appareils`) : deviceLabel(store.devices[id] || {}));
    },
    endDrag() { this.dnd.dragId = null; this.dnd.dragIds = []; this.dnd.overId = null; this.dnd.zone = null; },
    // zones de dépôt « détacher » (colonne Non placés) et « racine » (fond de l'arbre)
    zoneOver(ev, zone) {
      const id = this.dnd.dragId;
      if (!id || !this.editable || !this.dragIds(id).some(i => store.devices[i]?.parent_id)) return;   // déjà sans parent
      ev.preventDefault(); ev.dataTransfer.dropEffect = 'move';
      this.dnd.zone = zone; this.dnd.overId = null;
    },
    zoneLeave(ev, zone) { if (!ev.currentTarget.contains(ev.relatedTarget) && this.dnd.zone === zone) this.dnd.zone = null; },
    zoneDrop(ev) {
      ev.preventDefault();
      const id = this.dnd.dragId;
      this.endDrag();
      if (!id) return;
      const ids = this.dragIds(id).filter(i => store.devices[i]?.parent_id);
      if (ids.length) this.placeMany(ids, null);
    },
    // plusieurs appareils d'un coup : un seul appel, refusé en entier en cas de boucle
    async placeMany(ids, parentId) {
      if (ids.length === 1) return this.place(ids[0], parentId);
      for (const id of ids) this.busy[id] = true;
      try {
        const rows = await api('/devices/topology', { method: 'POST', body: { ids, parent_id: parentId } });
        for (const row of rows) store.devices[row.id] = { ...store.devices[row.id], ...row };
        const p = parentId && store.devices[parentId];
        toast(p ? tn`${ids.length} appareils branchés sur ${deviceLabel(p)}` : `${ids.length} appareils détachés`, 'up');
        this.clearSel();
      } catch (e) { toast(e.message, 'down'); }
      for (const id of ids) this.busy[id] = false;
    },
    selChoose(ev) {
      const v = ev.target.value;
      ev.target.value = '';
      if (v) this.placeMany(this.selIds, v === 'none' ? null : Number(v));
    },
    // vue par groupe : glisser une machine vers un autre groupe (Ctrl : ajout, sans retrait du groupe de départ)
    gStart(ev, d, g) {
      if (!this.groupEditable) return;
      this.gdnd.id = d.id; this.gdnd.from = g.id;
      ev.dataTransfer.effectAllowed = 'copyMove';
      ev.dataTransfer.setData(DRAG_TYPE, String(d.id));
    },
    gEnd() { this.gdnd.id = null; this.gdnd.from = null; this.gdnd.over = null; this.gdnd.copy = false; },
    gCanDrop(gid, copy) {
      const d = store.devices[this.gdnd.id];
      if (!d || gid === this.gdnd.from) return false;
      if (gid === 'none') return !copy && this.gdnd.from !== 'none';          // retirer du groupe d'origine
      return !(copy && d.groups?.includes(gid));
    },
    gOver(ev, g) {
      if (!this.gdnd.id) return;
      const copy = (ev.ctrlKey || ev.metaKey) && this.gdnd.from !== 'none';
      if (!this.gCanDrop(g.id, copy)) { if (this.gdnd.over === g.id) this.gdnd.over = null; return; }
      ev.preventDefault();
      ev.dataTransfer.dropEffect = copy ? 'copy' : 'move';
      this.gdnd.over = g.id; this.gdnd.copy = copy;
    },
    gLeave(ev, g) {
      if (this.gdnd.over === g.id && !ev.currentTarget.contains(ev.relatedTarget)) this.gdnd.over = null;
    },
    async gDrop(ev, g) {
      ev.preventDefault();
      const { id, from } = this.gdnd;
      const copy = (ev.ctrlKey || ev.metaKey) && from !== 'none';
      const ok = this.gCanDrop(g.id, copy);
      this.gEnd();
      const d = store.devices[id];
      if (!ok || !d) return;
      const set = new Set(d.groups || []);
      if (!copy && from !== 'none') set.delete(from);
      if (g.id !== 'none') set.add(g.id);
      const name = gid => store.groups[gid]?.name || '?';
      this.busy[id] = true;
      try {
        const row = await api(`/devices/${id}`, { method: 'PATCH', body: { groups: [...set] } });
        store.devices[id] = { ...store.devices[id], ...row };
        const label = deviceLabel(d);
        toast(g.id === 'none' ? tn`${label} retiré de ${name(from)}`
          : copy || from === 'none' ? tn`${label} ajouté à ${name(g.id)}`
          : tn`${label} déplacé de ${name(from)} vers ${name(g.id)}`, 'up');
      } catch (e) { toast(e.message, 'down'); }
      delete this.busy[id];
    },
    async place(id, parentId) {
      const d = store.devices[id];
      if (!d) return;
      this.busy[id] = true;
      try {
        const row = await api(`/devices/${id}`, { method: 'PATCH', body: { parent_id: parentId } });
        store.devices[id] = { ...store.devices[id], ...row };
        const p = parentId && store.devices[parentId];
        toast(p ? tn`${deviceLabel(d)} branché sur ${deviceLabel(p)}` : tn`${deviceLabel(d)} détaché`, 'up');
      } catch (e) { toast(e.message, 'down'); }
      this.busy[id] = false;
    },
    async placeAllOnGateway() {
      if (!this.gateway) return;
      if (!confirm(tn`Brancher les ${this.unplaced.length} appareils non placés sur ${deviceLabel(this.gateway)} ?`)) return;
      await this.placeMany(this.unplaced.map(d => d.id), this.gateway.id);
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Carte du réseau</h1>
      <div class="actions chips">
        <button class="chip" :class="{ active: view === 'tree' }" @click="view = 'tree'">Topologie</button>
        <button class="chip" :class="{ active: view === 'groups' }" @click="view = 'groups'">Par groupe</button>
        <button class="chip" :class="{ active: view === 'diagram' }" @click="view = 'diagram'">Schéma</button>
        <button class="chip" :class="{ active: view === 'live' }" @click="view = 'live'">Vue vivante</button>
      </div>
    </div>

    <div v-if="editable && selIds.length && view !== 'groups' && view !== 'live'" class="sel-bar card">
      <b>{{ selIds.length }} appareil(s) sélectionné(s)</b>
      <select @change="selChoose" :disabled="selIds.some(id => busy[id])">
        <option value="">Brancher la sélection sur…</option>
        <option value="none">— détacher (non placés) —</option>
        <option v-for="p in parentsFor(selIds)" :key="p.id" :value="p.id">{{ p.label }}</option>
      </select>
      <button class="btn sm" @click="clearSel">Tout désélectionner</button>
      <span class="muted small">ou glissez l'un d'eux : toute la sélection suit.</span>
    </div>

    <template v-if="view === 'tree'">
      <p class="muted" style="margin:-8px 0 16px" v-if="editable">Glissez un appareil (poignée ⠿) sur celui auquel il est branché :
        box, switch ou borne Wi-Fi. Déposez-le dans « Non placés » pour le détacher. Au clavier ou sur tablette : bouton ✎.
        Pour remplacer un équipement (nouvelle box, nouveau switch) : bouton ✎ puis « Permuter avec… ».
        Cochez plusieurs appareils pour les déplacer ensemble.</p>
      <div class="grid two-col">
        <div class="card card-pad tree-zone" :class="{ 'zone-over': dnd.zone === 'root' }"
             @dragover="zoneOver($event, 'root')" @dragleave="zoneLeave($event, 'root')" @drop="zoneDrop">
          <div v-if="!roots.length" class="empty">Aucune topologie pour l'instant : glissez un appareil de la colonne
            « Non placés » sur un autre pour commencer.</div>
          <ul class="tree">
            <tree-node v-for="r in roots" :key="r.id" :node="r" :kids="kids"></tree-node>
          </ul>
          <div v-if="dnd.zone === 'root'" class="zone-hint">Déposer ici : appareil non branché (racine)</div>
        </div>
        <div class="card" :class="{ 'zone-over': dnd.zone === 'unplaced' }"
             @dragover="zoneOver($event, 'unplaced')" @dragleave="zoneLeave($event, 'unplaced')" @drop="zoneDrop">
          <div class="card-head"><h2>Non placés <span class="muted">({{ unplaced.length }})</span></h2>
            <div class="actions" v-if="editable && gateway && unplaced.length">
              <button class="btn sm" @click="placeAllOnGateway">Tout brancher sur la box</button></div></div>
          <div class="toolbar"><input type="search" v-model="q" placeholder="Rechercher…">
            <label v-if="editable && unplaced.length" class="check small"><input type="checkbox" :checked="allUnplacedPicked"
              @change="toggleUnplaced"> Tout sélectionner</label></div>
          <div v-if="dnd.zone === 'unplaced'" class="zone-hint">Déposer ici pour détacher l'appareil</div>
          <div v-if="!unplaced.length" class="empty">Tous les appareils sont placés. 🎉</div>
          <div class="mon-list" style="max-height:640px;overflow:auto">
            <div v-for="d in unplaced" :key="d.id" class="mon-row unplaced-row" style="grid-template-columns:auto auto auto minmax(0,1fr)"
                 :class="{ dragging: dnd.dragIds.includes(d.id), picked: sel[d.id] }" :draggable="editable"
                 @dragstart="startDrag($event, d.id)" @dragend="endDrag()">
              <input v-if="editable" type="checkbox" class="pick" :checked="!!sel[d.id]" @change="toggleSel(d.id)"
                     title="Sélectionner (pour déplacer plusieurs appareils ensemble)"><span v-else></span>
              <span v-if="editable" class="grip" title="Glisser sur l'appareil auquel il est branché">⠿</span><span v-else></span>
              <span class="dot" :class="d.online ? 'up' : 'down'"></span>
              <div class="info">
                <div class="t"><router-link :to="'/devices/' + d.id" draggable="false">{{ deviceLabel(d) }}</router-link>
                  <span class="mono muted small">{{ d.ip }}</span></div>
                <select v-if="editable" :disabled="busy[d.id]" @change="$event.target.value && place(d.id, Number($event.target.value))" style="margin-top:6px">
                  <option value="">Branché sur…</option>
                  <option v-for="p in parentsFor(d.id)" :key="p.id" :value="p.id">{{ p.label }}</option>
                </select>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <live-map v-else-if="view === 'live'"></live-map>
    <network-diagram v-else-if="view === 'diagram'" :devices="devices" :kids="kids" :roots="roots"
                     :unplaced="unplaced" :gateway="gateway"></network-diagram>

    <template v-else>
    <p class="muted" style="margin:-8px 0 16px" v-if="groupEditable">Glissez une machine d'un groupe à un autre pour l'y
      déplacer ; maintenez Ctrl pour l'ajouter sans la retirer de son groupe. Déposez-la dans « Sans groupe » pour la retirer.</p>
    <div class="grid group-grid">
      <div v-for="g in groups" :key="g.id" class="card" :class="{ 'zone-over': gdnd.over === g.id }"
           @dragover="gOver($event, g)" @dragleave="gLeave($event, g)" @drop="gDrop($event, g)">
        <div class="card-head"><span class="gdot" :style="{ background: groupColor(g) }"></span><h2>{{ g.name }}</h2>
          <span class="muted small" style="margin-left:auto">{{ g.devices.filter(d => d.online).length }}/{{ g.devices.length }} en ligne</span></div>
        <div class="tiles">
          <router-link v-for="d in g.devices" :key="d.id" :to="'/devices/' + d.id" class="tile"
                       :class="{ off: !d.online, dragging: gdnd.id === d.id && gdnd.from === g.id, busy: busy[d.id] }"
                       :draggable="groupEditable" @dragstart="gStart($event, d, g)" @dragend="gEnd()"
                       :title="(d.ip || '') + ' · ' + d.mac + (d.vendor ? ' · ' + d.vendor : '')">
            <span class="dot" :class="d.online ? 'up' : 'down'"></span>
            <span class="tn">{{ deviceLabel(d) }}</span>
            <span class="ti mono">{{ d.ip }}</span>
          </router-link>
          <div v-if="!g.devices.length" class="muted small tiles-empty">{{ gdnd.id ? 'Déposez ici' : 'Aucune machine' }}</div>
        </div>
      </div>
    </div>
    </template>
  </div>`,
};
