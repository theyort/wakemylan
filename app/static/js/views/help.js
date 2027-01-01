// Aide : instructions de base, liens vers les vues concernées et vers la documentation complète.
import { can } from '../store.js';

export const REPO = 'https://github.com/theyort/wakemylan';

export default {
  methods: { can },
  data: () => ({ REPO }),
  template: `
  <div class="help" style="max-width:900px">
    <div class="page-head"><h1>Aide</h1></div>

    <div class="card card-pad">
      <h2>Premiers pas</h2>
      <ol>
        <li>Ouvrez la vue Réseau : les appareils apparaissent au fil des scans ARP (toutes les 2 minutes par défaut).</li>
        <li>Donnez un nom aux appareils importants et marquez-les comme connus, ou en favoris.</li>
        <li>Créez des moniteurs pour les machines et services à surveiller, avec le Wake-on-LAN si besoin.</li>
        <li>Ajoutez un canal de notification (ntfy, Telegram, Discord, WhatsApp, Signal, webhook…) pour être prévenu des pannes.</li>
      </ol>
      <div class="help-links"><router-link to="/devices">→ Réseau</router-link>
        <router-link to="/monitors">→ Moniteurs</router-link>
        <router-link v-if="can('operator')" to="/notifications">→ Notifications</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Réseau</h2>
      <p>Chaque adresse MAC vue sur le réseau devient un appareil. Un appareil nouveau est signalé par le badge « nouveau »
        jusqu'à ce qu'il soit marqué comme connu. Les téléphones et tablettes utilisent souvent une adresse MAC aléatoire :
        les anciens appareils de ce type peuvent être purgés depuis la vue Réseau.</p>
      <p>Le bandeau du haut résume le réseau (appareils, en ligne, hors ligne, non reconnus, favoris, en Wi-Fi) ; un
        clic sur un chiffre filtre la liste. Les appareils s'affichent en cartes ou en tableau, et peuvent être
        regroupés par sous-réseau, groupe, borne Wi-Fi ou switch (avec Omada), type, fabricant ou découverte ; un clic
        sur l'en-tête d'une section la replie. Ces choix sont mémorisés dans le navigateur.</p>
      <p>La colonne « Découvert par » indique comment l'appareil a été trouvé : scan ARP, écoute passive du trafic ARP
        ou contrôleur Omada. Quand un contrôleur Omada est réglé (Paramètres → Réseau), ses clients connectés sont
        ajoutés chaque minute, y compris ceux d'autres réseaux ou VLAN que le scan ARP ne voit pas ; le badge
        « + Omada » signale un appareil trouvé par ARP et vu aussi par le contrôleur.</p>
      <p>Les groupes rassemblent des machines (par pièce, par usage…) : ils servent à filtrer, à réveiller plusieurs
        machines d'un coup et à limiter ce que voit un utilisateur. Dans la carte du réseau, vue « Par groupe », un
        administrateur range une machine en la glissant d'un groupe à un autre (Ctrl : l'ajouter sans la retirer).</p>
      <p>La vue vivante de la carte place les appareils toute seule autour de la box, des switchs et des bornes Wi-Fi,
        et suit les états en direct (onde verte ou rouge à chaque changement, pulsation rouge pour un appareil
        surveillé en panne). Les liens Wi-Fi viennent du contrôleur Omada : leur couleur et leur épaisseur suivent le
        signal. Un appareil glissé à la souris y reste épinglé ; « Libérer » le rend à la disposition automatique.</p>
      <div class="help-links"><router-link to="/devices">→ Réseau</router-link>
        <router-link to="/map">→ Carte du réseau</router-link><router-link to="/groups">→ Groupes</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Moniteurs</h2>
      <p>Un moniteur vérifie régulièrement une machine ou un service : ping, présence ARP, port TCP, page web,
        DNS, base de données, serveur de messagerie… Il passe « en attente » au premier échec, puis « hors ligne »
        après le nombre de nouveaux essais choisi.</p>
      <p>Le bandeau du haut compte les moniteurs en ligne, en panne, dégradés, en maintenance ou en pause ; un clic sur
        un chiffre filtre la liste. Les moniteurs s'affichent en liste ou en cartes, regroupés par groupe de moniteurs,
        état, type ou appareil ; ces choix sont mémorisés dans le navigateur.</p>
      <p>Une page protégée se vérifie avec une authentification de base HTTP, un jeton Bearer, OAuth2, NTLM ou un certificat
        client (mTLS). Le secret n'est envoyé qu'au serveur de l'URL (OAuth2 : au serveur de jetons).</p>
      <p>Le type Push HTTP fonctionne à l'envers : c'est la machine (tâche planifiée, script de sauvegarde…) qui appelle
        régulièrement le lien du moniteur ; sans appel dans le délai prévu, le moniteur passe hors ligne.</p>
      <p>Un groupe de moniteurs représente un service complet : il est en panne si un membre obligatoire l'est, et
        partiellement en ligne selon le nombre de membres facultatifs disponibles.</p>
      <p>Le type Présence Wi-Fi (Omada) lit la liste des clients d'un contrôleur TP-Link Omada, réglé dans les Paramètres :
        rien n'est envoyé à l'appareil. C'est le bon choix pour les caméras et objets sur batterie, qu'un ping réveille.</p>
      <p>Le type Équipement Omada donne l'état des bornes, switchs et routeurs TP-Link tel que le contrôleur le connaît,
        sans ping. Si le contrôleur ne répond plus, l'état est gardé et aucune alerte n'est envoyée : ajoutez un moniteur
        pour le contrôleur lui-même.</p>
      <div class="help-links"><router-link to="/monitors">→ Moniteurs</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Wake-on-LAN et watchdog</h2>
      <p>Le Wake-on-LAN réveille une machine éteinte par le réseau. Il doit être activé dans le BIOS / UEFI et sur la
        carte réseau de la machine.</p>
      <p>Sur un moniteur, l'option Wake-on-LAN active le watchdog : après le nombre d'échecs choisi, un paquet de réveil
        est envoyé automatiquement, éventuellement seulement dans une plage horaire, avec un nombre limité de tentatives.</p>
      <p>La page Wake-on-LAN liste les machines concernées, avec leur moniteur et leur dernier réveil.</p>
      <div class="help-links"><router-link to="/wol">→ Wake-on-LAN</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Maintenances et pages de statut</h2>
      <p>Pendant une maintenance (ponctuelle, quotidienne ou hebdomadaire), les moniteurs concernés ne déclenchent ni
        alerte ni réveil. Choisir un groupe de moniteurs couvre aussi tous ses membres.</p>
      <p>Une page de statut publique montre l'état et la disponibilité des moniteurs choisis, via un lien secret, sans
        compte ni adresse IP affichée.</p>
      <div class="help-links"><router-link to="/maintenances">→ Maintenances</router-link>
        <router-link v-if="can('admin')" to="/status-pages">→ Pages de statut</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Notifications et intégrations</h2>
      <p>Les alertes (panne, retour en ligne, réveil, nouvel appareil) partent vers des applications de notification
        (ntfy, Pushover, Gotify), des messageries (Telegram, Discord, WhatsApp, Signal) ou un webhook. Home Assistant
        reçoit les appareils et les moniteurs par MQTT (auto-découverte), InfluxDB l'historique, et un serveur Syslog le
        journal. Ces intégrations se règlent dans les paramètres.</p>
      <p>Chaque canal peut n'envoyer qu'à certaines heures : semaine de travail, week-end, heures de bureau, ou une grille
        par jour et par demi-heure.</p>
      <div class="help-links"><router-link v-if="can('operator')" to="/notifications">→ Notifications</router-link>
        <router-link v-if="can('admin')" to="/settings?tab=integrations">→ Paramètres</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Comptes et sécurité</h2>
      <p>Trois rôles : l'administrateur a tous les droits ; l'opérateur réveille les machines et gère appareils et
        moniteurs ; le lecteur consulte seulement. Un opérateur ou un lecteur peut être limité à certains groupes de
        machines. La vérification en deux étapes (MFA) se configure dans les paramètres de chaque compte.</p>
      <div class="help-links"><router-link v-if="can('admin')" to="/users">→ Utilisateurs</router-link>
        <router-link to="/settings?tab=account">→ Mon compte</router-link></div>
    </div>

    <div class="card card-pad">
      <h2>Sauvegarde</h2>
      <p>Une copie de la base est faite chaque jour. La configuration peut aussi être exportée puis importée (par exemple
        pour une nouvelle installation) depuis les paramètres.</p>
      <p>Ces copies sont sur la même carte SD que la base : pour les protéger d'une panne de la carte, activez leur copie automatique
        vers un partage réseau ou une clé USB (Paramètres, section Sauvegarde).</p>
    </div>

    <div class="card card-pad">
      <h2>Documentation complète</h2>
      <p>Installation, mise à jour, configuration détaillée, Home Assistant et historique des versions : voir la
        documentation sur GitHub (accès au dépôt nécessaire).</p>
      <div class="help-links">
        <a :href="REPO + '#readme'" target="_blank" rel="noopener">Documentation ↗</a>
        <a :href="REPO + '/blob/main/CHANGELOG.md'" target="_blank" rel="noopener">Historique des versions ↗</a>
        <router-link to="/about">→ À propos</router-link>
      </div>
    </div>
  </div>`,
};
