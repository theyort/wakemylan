import { api, store, disconnectWs, clearPrivate } from '../store.js';
import { LANGS, currentLang, rememberLang } from '../i18n.js';

export default {
  data: () => ({ username: 'admin', password: '', password2: '', error: '', busy: false,
                 challenge: null, code: '', recovery: false }),
  computed: { setup: () => store.setupRequired },
  setup() { return { LANGS, lang: currentLang() }; },
  methods: {
    async finish(r) {
      disconnectWs(); clearPrivate();       // aucun flux ni journal d'une session précédente
      const st = await api('/auth/state');
      store.user = st.user; store.setupRequired = false; store.version = st.version;
      // langue du compte : enregistrée à la première connexion, sinon appliquée (rechargement)
      const cur = currentLang();
      if (st.user && !st.user.lang) await api('/auth/lang', { method: 'PUT', body: { lang: cur } }).catch(() => {});
      else if (st.user && st.user.lang !== cur) {
        rememberLang(st.user.lang);
        location.hash = (r?.mfa_setup_required || st.user.mfa_setup) ? '#/mfa-setup' : '#' + (this.$route.query.next || '/');
        location.reload();
        return;
      }
      if (r?.mfa_setup_required || st.user?.mfa_setup) this.$router.replace('/mfa-setup');
      else this.$router.replace(this.$route.query.next || '/');
    },
    async submit() {
      this.error = '';
      if (this.setup && this.password !== this.password2) { this.error = 'Les mots de passe ne correspondent pas'; return; }
      this.busy = true;
      try {
        const r = await api(this.setup ? '/auth/setup' : '/auth/login', { method: 'POST', body: { username: this.username, password: this.password } });
        if (r.mfa_required) {
          this.challenge = r.challenge; this.code = ''; this.password = '';
          this.$nextTick(() => this.$refs.code?.focus());
        } else await this.finish(r);
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async submitCode() {
      this.error = ''; this.busy = true;
      try {
        await api('/auth/login/mfa', { method: 'POST', body: { challenge: this.challenge, code: this.code } });
        await this.finish();
      } catch (e) {
        this.error = e.message; this.code = '';
        if (/reconnectez-vous/i.test(e.message)) this.challenge = null;
      }
      this.busy = false;
    },
    cancel() { this.challenge = null; this.error = ''; this.recovery = false; },
    pickLang(l) { rememberLang(l); location.reload(); },
  },
  template: `
  <div class="auth-wrap">
    <form v-if="!challenge" class="card auth-card form" @submit.prevent="submit">
      <div class="brand"><img class="logo" src="/static/img/logo.png" alt=""> WakeMyLAN</div>
      <p v-if="setup" class="note">Première utilisation : créez le compte administrateur.</p>
      <label class="field"><span>Identifiant</span><input type="text" v-model="username" autocomplete="username" required></label>
      <label class="field"><span>Mot de passe</span>
        <input type="password" v-model="password" :autocomplete="setup ? 'new-password' : 'current-password'" required :minlength="setup ? 8 : 1">
        <span v-if="setup" class="hint">8 caractères minimum</span></label>
      <label v-if="setup" class="field"><span>Confirmation</span><input type="password" v-model="password2" autocomplete="new-password" required></label>
      <div v-if="error" class="error-box">{{ error }}</div>
      <button class="btn primary" :disabled="busy">{{ setup ? 'Créer le compte' : 'Se connecter' }}</button>
      <select class="lang-pick" :value="lang" @change="pickLang($event.target.value)" aria-label="Langue">
        <option v-for="(name, code) in LANGS" :key="code" :value="code">{{ name }}</option></select>
    </form>

    <form v-else class="card auth-card form" @submit.prevent="submitCode">
      <div class="brand"><img class="logo" src="/static/img/logo.png" alt=""> WakeMyLAN</div>
      <h2 style="text-align:center">Vérification en deux étapes</h2>
      <label v-if="!recovery" class="field"><span>Code de l'application d'authentification</span>
        <input ref="code" type="text" class="otp-input" v-model="code" inputmode="numeric" autocomplete="one-time-code"
               pattern="[0-9 ]{6,7}" maxlength="7" placeholder="123456" required></label>
      <label v-else class="field"><span>Code de secours</span>
        <input ref="code" type="text" class="mono" v-model="code" autocomplete="off" placeholder="abcd-efgh" required>
        <span class="hint">Chaque code de secours ne fonctionne qu'une seule fois.</span></label>
      <div v-if="error" class="error-box">{{ error }}</div>
      <button class="btn primary" :disabled="busy">Valider</button>
      <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn ghost sm" @click="recovery = !recovery; code = ''; $nextTick(() => $refs.code?.focus())">
          {{ recovery ? 'Utiliser le code de l\\'application' : 'Utiliser un code de secours' }}</button>
        <button type="button" class="btn ghost sm" @click="cancel">← Retour</button>
      </div>
    </form>
  </div>`,
};
