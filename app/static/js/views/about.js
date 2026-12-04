// À propos : version, auteur, licence et composants tiers.
// Noms propres et identifiants de licence affichés par v-text : jamais passés au traducteur.
import { store } from '../store.js';
import { REPO } from './help.js';

const THIRD_PARTY = [
  ['Vue', '3.5.13', 'MIT'], ['Vue Router', '4.5.0', 'MIT'], ['Chart.js', '4.4.7', 'MIT'],
  ['FastAPI', '', 'MIT'], ['Uvicorn', '', 'BSD-3-Clause'], ['aiosqlite', '', 'MIT'], ['HTTPX', '', 'BSD-3-Clause'],
  ['dnspython', '', 'ISC'], ['icmplib', '', 'LGPL-3.0'], ['segno', '', 'BSD-3-Clause'], ['aiomqtt', '', 'BSD-3-Clause'],
  ['PyMySQL', '', 'MIT'], ['python-tds', '', 'MIT'], ['PyMongo', '', 'Apache-2.0'], ['pg8000', '', 'BSD-3-Clause'],
];

export default {
  data: () => ({ REPO, THIRD_PARTY, year: new Date().getFullYear() }),
  computed: { version() { return store.version; } },
  template: `
  <div style="max-width:760px">
    <div class="page-head"><h1>À propos</h1></div>

    <div class="card card-pad about-head">
      <img src="/static/img/logo.png" alt="" class="about-logo">
      <div>
        <h2 style="margin:0">WakeMyLAN</h2>
        <p class="muted" style="margin:4px 0 0">Surveillance du réseau local, découverte des appareils et réveil
          automatique (Wake-on-LAN) des machines.</p>
      </div>
    </div>

    <div class="card card-pad">
      <dl class="about-list">
        <dt>Version</dt><dd class="mono" v-text="version || '—'"></dd>
        <dt>Auteur</dt><dd>theyort</dd>
        <dt>Licence</dt><dd><a href="https://polyformproject.org/licenses/noncommercial/1.0.0/" target="_blank" rel="noopener"
          v-text="'PolyForm Noncommercial 1.0.0 ↗'"></a><br>
          Libre d'utiliser, de modifier et de redistribuer, y compris pour en faire un nouveau projet, à des fins non
          commerciales : usage personnel, associations, enseignement, recherche, services publics. Tout usage commercial
          nécessite l'accord de l'auteur. Logiciel fourni « tel quel », sans garantie.</dd>
        <dt>Projet</dt><dd><a :href="REPO" target="_blank" rel="noopener">github.com/theyort/wakemylan ↗</a></dd>
        <dt>Versions</dt><dd><a :href="REPO + '/blob/main/CHANGELOG.md'" target="_blank" rel="noopener">Historique des versions ↗</a></dd>
      </dl>
      <p class="muted small" style="margin:12px 0 0">© 2026{{ year > 2026 ? '–' + year : '' }} theyort.
        Texte complet : fichiers LICENSE et THIRD-PARTY-NOTICES.md du projet.</p>
    </div>

    <div class="card card-pad">
      <h2 style="margin-top:0">Composants tiers</h2>
      <p class="muted small" style="margin-top:6px">WakeMyLAN s'appuie sur ces logiciels libres, qui restent soumis à leur
        propre licence. La base des fabricants provient du registre public de l'IEEE.</p>
      <table class="about-table">
        <tbody><tr v-for="[name, ver, lic] in THIRD_PARTY" :key="name">
          <td v-text="name"></td><td class="mono muted" v-text="ver"></td><td class="mono" v-text="lic"></td></tr></tbody>
      </table>
    </div>
  </div>`,
};
