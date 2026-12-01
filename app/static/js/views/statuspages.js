import { api, store, toast } from '../store.js';

const blank = () => ({ id: null, title: '', description: '', show_latency: true, enabled: true, monitors: [] });

export default {
  data: () => ({ list: [], f: null, error: '', busy: false, add: '' }),
  created() { this.load(); },
  computed: {
    available() {
      const used = new Set(this.f?.monitors.map(m => m.id));
      return Object.values(store.monitors).filter(m => !used.has(m.id)).sort((a, b) => a.name.localeCompare(b.name));
    },
  },
  methods: {
    async load() { this.list = await api('/status-pages'); },
    url(p) { return location.origin + p.path; },
    edit(p) {
      this.error = ''; this.add = '';
      this.f = p ? { ...p, show_latency: !!p.show_latency, enabled: !!p.enabled, monitors: p.monitors.map(m => ({ ...m })) } : blank();
    },
    name(id) { return store.monitors[id]?.name || `moniteur #${id}`; },
    addMonitor() {
      if (this.add) this.f.monitors.push({ id: Number(this.add), label: '' });
      this.add = '';
    },
    move(i, d) {
      const m = this.f.monitors; const j = i + d;
      if (j < 0 || j >= m.length) return;
      [m[i], m[j]] = [m[j], m[i]];
    },
    async save() {
      this.error = ''; this.busy = true;
      const { id, title, description, show_latency, enabled, monitors } = this.f;
      try {
        await api(id ? `/status-pages/${id}` : '/status-pages', { method: id ? 'PUT' : 'POST',
          body: { title, description: description || null, show_latency, enabled, monitors } });
        toast('Page de statut enregistrée', 'up');
        this.f = null; await this.load();
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async regenerate(p) {
      if (!confirm("Générer un nouveau lien ? L'ancien lien cessera immédiatement de fonctionner.")) return;
      await api(`/status-pages/${p.id}/regenerate`, { method: 'POST' });
      toast('Nouveau lien généré', 'up'); this.load();
    },
    async remove(p) {
      if (!confirm(`Supprimer la page « ${p.title} » ?`)) return;
      await api(`/status-pages/${p.id}`, { method: 'DELETE' });
      if (this.f?.id === p.id) this.f = null;
      this.load();
    },
    async copy(p, ev) {
      const text = this.url(p);
      try { await navigator.clipboard.writeText(text); toast('Lien copié', 'up'); }
      catch (e) {                                   // http sur le réseau local : pas d'API presse-papiers
        const input = ev.target.closest('.link-row').querySelector('input');
        input.select(); toast('Lien sélectionné : Ctrl+C pour le copier');
      }
    },
  },
  template: `
  <div>
    <div class="page-head"><h1>Pages de statut</h1>
      <div class="actions"><button class="btn primary" @click="edit(null)">+ Nouvelle page</button></div></div>
    <p class="muted" style="margin:-8px 0 18px">Une page de statut se consulte <b>sans compte</b>, via un lien secret impossible
      à deviner. Elle n'affiche que le nom choisi pour chaque moniteur, son état et sa disponibilité : jamais d'adresse IP ni d'URL.</p>

    <div class="grid" :class="{ 'two-col': f }">
      <div class="card">
        <div v-if="!list.length" class="empty">Aucune page de statut.</div>
        <div class="mon-list">
          <div v-for="p in list" :key="p.id" class="mon-row" style="grid-template-columns:minmax(0,1fr)">
            <div class="info">
              <div class="t">{{ p.title }} <span v-if="!p.enabled" class="badge">désactivée</span>
                <span class="badge">{{ p.monitors.length }} moniteur(s)</span></div>
              <div class="link-row" style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">
                <input type="text" class="mono" :value="url(p)" readonly style="flex:1;min-width:220px" @focus="$event.target.select()">
                <button class="btn sm" @click="copy(p, $event)">Copier</button>
                <a class="btn sm" :href="p.path" target="_blank" rel="noopener">Ouvrir ↗</a>
              </div>
              <div style="display:flex;gap:6px;margin-top:8px">
                <button class="btn sm" @click="edit(p)">✎ Modifier</button>
                <button class="btn sm" @click="regenerate(p)">↻ Nouveau lien</button>
                <button class="btn sm danger" @click="remove(p)">Supprimer</button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <form v-if="f" class="card card-pad form" @submit.prevent="save">
        <h2>{{ f.id ? 'Modifier la page' : 'Nouvelle page de statut' }}</h2>
        <label class="field"><span>Titre</span><input type="text" v-model="f.title" placeholder="ex. Services de la maison" required></label>
        <label class="field"><span>Description (facultatif)</span><textarea v-model="f.description"></textarea></label>
        <label class="check"><input type="checkbox" v-model="f.show_latency"> Afficher le temps de réponse</label>
        <label class="check"><input type="checkbox" v-model="f.enabled"> Page accessible</label>

        <fieldset>
          <legend>Moniteurs affichés</legend>
          <div class="form">
            <div v-for="(m, i) in f.monitors" :key="m.id" style="display:flex;gap:6px;align-items:center">
              <div style="display:flex;flex-direction:column">
                <button type="button" class="btn ghost icon sm" @click="move(i, -1)" :disabled="i === 0" title="Monter">▲</button>
                <button type="button" class="btn ghost icon sm" @click="move(i, 1)" :disabled="i === f.monitors.length - 1" title="Descendre">▼</button>
              </div>
              <label class="field" style="flex:1"><span class="muted small">{{ name(m.id) }}</span>
                <input type="text" v-model="m.label" :placeholder="'Nom public (par défaut : ' + name(m.id) + ')'"></label>
              <button type="button" class="btn ghost icon danger" @click="f.monitors.splice(i, 1)" title="Retirer">✕</button>
            </div>
            <div style="display:flex;gap:6px">
              <select v-model="add" style="flex:1"><option value="">— Ajouter un moniteur —</option>
                <option v-for="m in available" :key="m.id" :value="m.id">{{ m.name }}</option></select>
              <button type="button" class="btn" @click="addMonitor" :disabled="!add">Ajouter</button>
            </div>
          </div>
        </fieldset>

        <div v-if="error" class="error-box">{{ error }}</div>
        <div class="form-foot">
          <button type="button" class="btn" @click="f = null">Annuler</button>
          <button class="btn primary" :disabled="busy">Enregistrer</button>
        </div>
      </form>
    </div>
  </div>`,
};
