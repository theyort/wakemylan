import { api, store, connectWs, disconnectWs, loadAll, can, ROLES, toast, clearPrivate } from './store.js';
import { setupI18n, browserLang, rememberLang, localizeComponent, tx, t, LANGS } from './i18n.js';
import { Beats, StatusBadge, LatencyChart, StateTimeline, StateLog, BeatGaps, DurationInput } from './components.js';
import { StatusStrip, uiPrefs } from './ui.js';
import Login from './views/auth.js';
import { MfaWizard, MfaSetupPage } from './views/mfa.js';
import Dashboard from './views/dashboard.js';
import { DevicesList, DeviceDetail } from './views/devices.js';
import { MonitorsList, MonitorDetail } from './views/monitors.js';
import Wol from './views/wol.js';
import Settings from './views/settings.js';
import { GroupsList, GroupForm } from './views/groups.js';
import Users from './views/users.js';
import Notifications from './views/notifications.js';
import Maintenances from './views/maintenances.js';
import StatusPages from './views/statuspages.js';
import NetworkMap from './views/map.js';
import Logs from './views/logs.js';
import Help from './views/help.js';
import About from './views/about.js';

const { createApp } = Vue;
const { createRouter, createWebHashHistory } = VueRouter;

const routes = [
  { path: '/login', component: Login, meta: { public: true } },
  { path: '/mfa-setup', component: MfaSetupPage, meta: { bare: true } },
  { path: '/', component: Dashboard },
  { path: '/devices', component: DevicesList, meta: { keep: 'devices' } },
  { path: '/devices/:id', component: DeviceDetail, props: true },
  { path: '/monitors', component: MonitorsList, meta: { keep: 'monitors' } },
  // création et édition : panneau à droite de la liste des moniteurs
  { path: '/monitors/new', component: MonitorsList, props: { isNew: true }, meta: { role: 'operator', keep: 'monitors' } },
  { path: '/monitors/:id', component: MonitorDetail, props: true },
  { path: '/monitors/:id/edit', component: MonitorsList, props: true, meta: { role: 'operator', keep: 'monitors' } },
  { path: '/groups', component: GroupsList },
  { path: '/groups/new', component: GroupForm, meta: { role: 'admin' } },
  { path: '/groups/:id/edit', component: GroupForm, props: true, meta: { role: 'admin' } },
  { path: '/users', component: Users, meta: { role: 'admin' } },
  { path: '/notifications', component: Notifications, meta: { role: 'operator' } },
  { path: '/maintenances', component: Maintenances },
  { path: '/status-pages', component: StatusPages, meta: { role: 'admin' } },
  { path: '/map', component: NetworkMap },
  { path: '/logs', component: Logs, meta: { role: 'admin' } },
  { path: '/wol', component: Wol },
  { path: '/settings', component: Settings },
  { path: '/help', component: Help },
  { path: '/about', component: About },
  { path: '/:p(.*)*', redirect: '/' },
];

const router = createRouter({ history: createWebHashHistory(), routes });

async function boot() {
  const st = await api('/auth/state');
  store.user = st.user; store.setupRequired = st.setup_required; store.version = st.version;
  store.publicUrl = st.public_url;
}

// langue : celle du compte connecté, sinon celle choisie sur ce navigateur, sinon celle du navigateur
let initialLang = browserLang();
try {
  await boot(); store.ready = true;
  if (store.user?.lang && LANGS[store.user.lang]) { initialLang = store.user.lang; rememberLang(initialLang); }
} catch (e) { /* serveur injoignable : l'écran de connexion s'affichera */ }
await setupI18n(initialLang);

router.beforeEach(async (to) => {
  if (!store.ready) {
    // serveur injoignable au chargement de la page : écran de connexion (avec un message) plutôt
    // qu'une coque vide ; la navigation suivante refait l'essai
    try { await boot(); store.ready = true; } catch (e) {
      if (to.path !== '/login') { toast('Serveur injoignable : nouvel essai dans quelques secondes', 'down'); return '/login'; }
      return true;
    }
  }
  if (!to.meta.public && !store.user) return { path: '/login', query: to.fullPath !== '/' ? { next: to.fullPath } : {} };
  if (to.meta.public && store.user) return store.user.mfa_setup ? '/mfa-setup' : '/';
  // MFA imposée mais pas encore configurée : seule la page de configuration est accessible
  if (store.user?.mfa_setup) return to.path === '/mfa-setup' ? true : '/mfa-setup';
  if (to.path === '/mfa-setup') return '/';
  if (to.meta.role && !can(to.meta.role)) return '/';
  if (store.user && !store.wsOnline) {
    // un seul chargement : celui fait à l'ouverture du temps réel ; sans temps réel au bout de 4 s
    // (proxy sans WebSocket, réseau lent), chargement direct comme avant
    const ready = await Promise.race([connectWs().then(() => true), new Promise(r => setTimeout(r, 4000, false))]);
    if (!ready || !store.wsOnline) await loadAll().catch(() => {});
  }
});

const Shell = {
  components: { StatusStrip },
  data: () => ({ menu: false }),
  computed: {
    downCount() { return Object.values(store.monitors).filter(m => m.enabled && m.status === 0).length; },
    newCount() { return Object.values(store.devices).filter(d => !d.known).length; },
    isPublic() { return this.$route.meta.public || this.$route.meta.bare; },
    stripPos() { return uiPrefs.strip ? (uiPrefs.stripPos === 'bottom' ? 'bottom' : 'top') : 'off'; },
  },
  watch: { $route() { this.menu = false; } },
  methods: {
    async logout() {
      // même si le serveur ne répond pas, on quitte la session côté navigateur
      await api('/auth/logout', { method: 'POST' }).catch(() => {});
      disconnectWs(); clearPrivate(); store.user = null;
      this.$router.push('/login');
    },
    theme() {
      const cur = document.documentElement.dataset.theme
        || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
      const next = cur === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem('wolw-theme', next); } catch (e) { /* stockage indisponible */ }
    },
    go(link) { if (link) this.$router.push(link); },
  },
  template: `
  <router-view v-if="isPublic"></router-view>
  <div v-else class="layout" :class="'strip-' + stripPos">
    <div class="mobile-bar"><button class="btn ghost icon" @click="menu = !menu" aria-label="Menu" title="Menu" :aria-expanded="menu ? 'true' : 'false'">☰</button><b>WakeMyLAN</b>
      <span class="live" :class="{ on: store.wsOnline }" style="margin-left:auto"></span></div>
    <aside class="sidebar" :class="{ open: menu }">
      <div class="brand"><img class="logo" src="/static/img/logo.png" alt=""> WakeMyLAN</div>
      <nav class="nav">
        <router-link to="/">▦ Tableau de bord</router-link>
        <router-link to="/devices">⌘ Réseau <span v-if="newCount" class="count info">{{ newCount }}</span></router-link>
        <router-link to="/map">▣ Carte du réseau</router-link>
        <router-link to="/monitors">♥ Moniteurs <span v-if="downCount" class="count">{{ downCount }}</span></router-link>
        <router-link to="/maintenances">⚒ Maintenances</router-link>
        <router-link v-if="can('admin')" to="/status-pages">◉ Pages de statut</router-link>
        <router-link to="/groups">▤ Groupes</router-link>
        <router-link to="/wol"><i class="i-power"></i> Wake-on-LAN</router-link>
        <router-link v-if="can('operator')" to="/notifications"><i class="i-bell"></i> Notifications</router-link>
        <router-link v-if="can('admin')" to="/users">☺ Utilisateurs</router-link>
        <router-link v-if="can('admin')" to="/logs">≡ Journal</router-link>
        <router-link to="/settings">⚙ {{ can('admin') ? 'Paramètres' : 'Mon compte' }}</router-link>
        <div class="nav-sep"></div>
        <router-link to="/help"><i class="i-help"></i> Aide</router-link>
        <router-link to="/about"><i class="i-info"></i> À propos</router-link>
      </nav>
      <div class="sidebar-foot">
        <span class="live" :class="{ on: store.wsOnline }">{{ store.wsOnline ? 'Temps réel connecté' : 'Reconnexion…' }}</span>
        <span>{{ store.user?.username }} · {{ ROLES[store.user?.role]?.label }} · v{{ store.version }}</span>
        <div style="display:flex;gap:6px">
          <button class="btn sm" @click="theme" title="Basculer clair / sombre">◐ Thème</button>
          <button class="btn sm" @click="logout">Déconnexion</button>
        </div>
      </div>
    </aside>
    <main class="main"><status-strip v-if="stripPos === 'top'"></status-strip><router-view :key="$route.meta.keep || $route.fullPath"></router-view>
      <status-strip v-if="stripPos === 'bottom'" class="at-bottom"></status-strip></main>
  </div>
  <div class="toasts" role="status" aria-live="polite">
    <component :is="t.link ? 'button' : 'div'" v-for="t in store.toasts" :key="t.id" class="toast" :class="t.kind"
               :type="t.link ? 'button' : null" @click="go(t.link)">{{ t.text }}</component>
  </div>`,
  setup() { return { store, can, ROLES }; },
};

// traduit les modèles avant leur compilation par Vue
for (const r of routes) localizeComponent(r.component);
[Shell, Beats, MfaWizard, StatusBadge, LatencyChart, StateTimeline, StateLog, BeatGaps].forEach(localizeComponent);

const app = createApp(Shell);
// action qui échoue (serveur injoignable, droits, validation…) : toujours un message, jamais un échec muet
const showError = err => {
  const msg = err?.message || String(err || '');
  if (msg && msg !== 'Session expirée') toast(msg, 'down');
};
app.config.errorHandler = (err, inst, info) => { console.error(err, info); showError(err); };
window.addEventListener('unhandledrejection', ev => { console.error(ev.reason); showError(ev.reason); });
app.config.globalProperties.$tx = tx;
app.config.globalProperties.$t = t;
app.component('beats', Beats);
app.component('mfa-wizard', MfaWizard);
app.component('status-badge', StatusBadge);
app.component('latency-chart', LatencyChart);
app.component('state-timeline', StateTimeline);
app.component('state-log', StateLog);
app.component('beat-gaps', BeatGaps);
app.component('duration-input', DurationInput);
app.use(router);
app.mount('#app');
