// Configuration de l'authentification à deux facteurs (TOTP) : assistant réutilisable.
import { api, store, toast } from '../store.js';

export const MfaWizard = {
  emits: ['done', 'cancel'],
  props: { forced: Boolean },
  data: () => ({ step: 'intro', setup: null, code: '', codes: [], error: '', busy: false, showSecret: false }),
  methods: {
    async start() {
      this.error = ''; this.busy = true;
      try { this.setup = await api('/auth/mfa/setup', { method: 'POST' }); this.step = 'scan'; this.$nextTick(() => this.$refs.code?.focus()); }
      catch (e) { this.error = e.message; }
      this.busy = false;
    },
    async confirm() {
      this.error = ''; this.busy = true;
      try {
        const r = await api('/auth/mfa/enable', { method: 'POST', body: { code: this.code } });
        this.codes = r.recovery_codes; this.step = 'codes';
        const st = await api("/auth/state"); store.user = st.user; store.version = st.version;
      } catch (e) { this.error = e.message; this.code = ''; }
      this.busy = false;
    },
    codesText() {
      return `WakeMyLAN — codes de secours (${store.user?.username})\n` +
        `Chaque code ne fonctionne qu'une seule fois.\n\n${this.codes.join('\n')}\n`;
    },
    download() {
      const url = URL.createObjectURL(new Blob([this.codesText()], { type: 'text/plain' }));
      const a = Object.assign(document.createElement('a'), { href: url, download: 'wakemylan-codes-de-secours.txt' });
      document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 5000);
    },
    async copy() {
      try { await navigator.clipboard.writeText(this.codesText()); toast('Codes copiés', 'up'); }
      catch (e) { toast('Copie impossible ici : utilisez « Télécharger »'); }
    },
  },
  template: `
  <div class="form">
    <template v-if="step === 'intro'">
      <p>La vérification en deux étapes demande, en plus du mot de passe, un code à 6 chiffres généré par une application
        sur votre téléphone : Google Authenticator, Microsoft Authenticator, Aegis, 2FAS, FreeOTP, Bitwarden…</p>
      <div v-if="error" class="error-box">{{ error }}</div>
      <div class="form-foot">
        <button v-if="!forced" type="button" class="btn" @click="$emit('cancel')">Annuler</button>
        <button type="button" class="btn primary" @click="start" :disabled="busy">Commencer</button>
      </div>
    </template>

    <form v-else-if="step === 'scan'" class="form" @submit.prevent="confirm">
      <p><b>1.</b> Scannez ce QR code avec l'application.</p>
      <div class="qr" v-html="setup.qr_svg"></div>
      <p class="muted small" style="text-align:center">
        <button type="button" class="btn ghost sm" @click="showSecret = !showSecret">Impossible de scanner ? Saisir la clé à la main</button></p>
      <p v-if="showSecret" class="note" style="text-align:center">Clé : <code class="secret">{{ setup.secret.match(/.{1,4}/g).join(' ') }}</code><br>
        <span class="small">type « basé sur l'heure » (TOTP), 6 chiffres, 30 secondes</span></p>
      <label class="field"><span><b>2.</b> Saisissez le code affiché par l'application</span>
        <input ref="code" type="text" class="otp-input" v-model="code" inputmode="numeric" autocomplete="one-time-code"
               maxlength="7" placeholder="123456" required></label>
      <div v-if="error" class="error-box">{{ error }}</div>
      <div class="form-foot">
        <button v-if="!forced" type="button" class="btn" @click="$emit('cancel')">Annuler</button>
        <button class="btn primary" :disabled="busy">Activer</button>
      </div>
    </form>

    <template v-else>
      <p class="note" style="color:var(--text)">✅ Vérification en deux étapes activée.</p>
      <p><b>Conservez ces codes de secours</b> en lieu sûr : ils permettent de vous connecter si vous perdez votre téléphone.
        Chacun ne fonctionne qu'une fois. Ils ne seront plus affichés.</p>
      <div class="recovery-codes mono"><span v-for="c in codes" :key="c">{{ c }}</span></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn" @click="download">⇩ Télécharger</button>
        <button type="button" class="btn" @click="copy">Copier</button>
      </div>
      <div class="form-foot"><button type="button" class="btn primary" @click="$emit('done')">J'ai conservé mes codes</button></div>
    </template>
  </div>`,
};

// page imposée après connexion quand la MFA est obligatoire pour le rôle
export const MfaSetupPage = {
  components: { MfaWizard },
  methods: {
    done() { this.$router.replace('/'); },
    async logout() {
      await api('/auth/logout', { method: 'POST' });
      store.user = null; this.$router.replace('/login');
    },
  },
  template: `
  <div class="auth-wrap">
    <div class="card auth-card" style="max-width:460px">
      <div class="brand"><img class="logo" src="/static/img/logo.png" alt=""> WakeMyLAN</div>
      <h2 style="text-align:center;margin-bottom:10px">Vérification en deux étapes obligatoire</h2>
      <p class="muted small" style="text-align:center;margin-top:0">L'administrateur l'impose pour votre rôle : configurez-la pour continuer.</p>
      <mfa-wizard forced @done="done"></mfa-wizard>
      <p style="text-align:center;margin-top:12px"><button class="btn ghost sm" @click="logout">Se déconnecter</button></p>
    </div>
  </div>`,
};
