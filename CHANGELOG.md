# WakeMyLAN — journal des versions

Numérotation `0.<étape>.<correctif>` pendant le développement : chaque étape du projet
incrémente le numéro du milieu, chaque correctif livré entre deux étapes le dernier.
La version est définie dans `app/__init__.py` et affichée en bas du menu de l'interface.

## 0.37.0 — 1er janvier 2027
**Notifications Pushover : priorité, durée de vie et titre**, à régler dans chaque canal.
- **Priorité** : automatique comme avant (haute pour une panne, normale sinon), ou fixe, de la plus basse à l'urgence. Une
  urgence est répétée chaque minute jusqu'à ce que vous l'acquittiez (50 fois au plus) ; elle ne concerne que les pannes
  et les réveils sans effet, pas les retours en ligne.
- **Durée de vie (TTL)** : passé ce délai, Pushover efface le message de vos appareils.
- **Titre du message** : le vôtre à la place du titre automatique, qui passe alors en première ligne du message pour que
  l'alerte dise toujours quelle machine est concernée.
- Les canaux existants ne changent pas tant que ces champs restent vides.

## 0.36.0 — 1er janvier 2027
- **Page Wake-on-LAN : machines réveillées par les moniteurs.** Juste avant le journal des réveils, la liste des machines
  dont un moniteur a le réveil automatique activé : adresse MAC, moniteur et son état, nombre d'échecs avant le réveil,
  plage horaire, dernier réveil et son résultat. Un bouton permet de réveiller la machine tout de suite. Une machine
  suivie par plusieurs moniteurs n'a qu'une ligne, et les moniteurs en pause restent affichés.

## 0.35.2 — 1er janvier 2027
- **Listes déroulantes de groupes et de moniteurs** : le retrait est visible dès le premier niveau. Un groupe rangé sous
  un autre n'avait qu'une flèche, presque alignée sur son parent. Concerne le choix du groupe d'un moniteur et l'ajout à
  une page de statut.

## 0.35.1 — 1er janvier 2027
**La hiérarchie des groupes est visible partout où l'on choisit un moniteur ou un groupe**, au lieu d'une liste à plat.
- **Groupe d'un moniteur** : la liste déroulante range chaque groupe sous son parent (« Services réseau », puis « DNS »,
  puis « DNS Internet »).
- **Membres d'un groupe**, **moniteurs d'une maintenance** et **ajout à une page de statut** : même présentation, chaque
  moniteur sous son groupe. Sur une page de statut, un groupe déjà ajouté reste affiché en gris tant qu'un de ses membres
  peut encore l'être.

## 0.35.0 — 31 décembre 2026
**Authentification des sondes HTTP(S)** : une page protégée est vérifiée pour de bon, et plus seulement sa porte d'entrée.
- Méthodes proposées : **aucune**, **authentification de base HTTP** (Transmission, par exemple), **jeton Bearer**,
  **OAuth2** (client credentials), **NTLM** et **mTLS** (certificat client). Les moniteurs existants ne changent pas.
- **OAuth2** : le jeton obtenu est réutilisé jusqu'à son expiration, au lieu d'en demander un à chaque vérification.
  S'il est révoqué entre-temps, un nouveau est demandé avant de conclure à une panne.
- **mTLS** : certificat, clé privée et, au besoin, autorité personnelle, au format PEM. Une clé qui ne correspond pas au
  certificat est refusée à l'enregistrement.
- Un refus est dit clairement : mot de passe ou jeton refusé, méthode non acceptée par le serveur, serveur OAuth2
  injoignable, certificat client refusé.
- **Secrets** : jamais renvoyés au navigateur, absents d'un export sans secrets, et envoyés seulement au serveur de l'URL. Une
  redirection vers un autre serveur n'est pas suivie : l'adresse à indiquer est affichée. Si le serveur, le compte ou la
  méthode change, le secret est à ressaisir.
- Mêmes bibliothèques que dans la 0.34.0, et pas de changement de schéma de la base.

## 0.34.0 — 31 décembre 2026
**Équipements TP-Link Omada** : l'état des bornes, switchs et routeurs est lu sur le contrôleur, au lieu d'un ping.
- Nouveau type de moniteur **Équipement Omada** : la liste vient du contrôleur, classée par bornes, switchs et routeurs.
  Un équipement déjà dans l'inventaire est relié à sa fiche ; un moniteur ping converti retrouve son équipement.
- **Hors ligne** dès que le contrôleur n'a plus de nouvelles, sans attendre qu'il déclare l'équipement déconnecté. Un
  redémarrage ou une mise à jour lancés depuis le contrôleur ne sont pas pris pour une panne. Un équipement vu mais pas
  adopté est « partiel ».
- La fiche donne aussi l'utilisation du processeur et de la mémoire.
- Contrôleur injoignable, ou qui redémarre et ne voit plus aucun équipement : l'état est gardé, sans alerte ni réveil.
- Une seule lecture par cycle, quel que soit le nombre de moniteurs, et seulement si l'un d'eux en a besoin. Si
  l'application Open API n'a pas le droit de lire les équipements, la présence Wi-Fi continue de fonctionner.
- **Paramètres → Réseau** : le test du contrôleur compte aussi les équipements.
- Mêmes bibliothèques que dans la 0.33.0, et pas de changement de schéma de la base.

## 0.33.0 — 31 décembre 2026
**MQTT : contrôle du message reçu**, et plus seulement de la connexion au broker.
- **Sujet** : le moniteur s'y abonne et juge le premier message reçu. Sans sujet, seule la connexion est vérifiée, comme
  avant : les moniteurs existants ne changent pas.
- **Type de vérification** : le message contient un mot-clé (ou ne doit pas le contenir), un champ JSON a la valeur attendue
  (`state`, `batterie.niveau`, `capteurs[0].etat`), ou un message arrive, quel que soit son contenu.
- Le message lu est affiché dans la fiche et dans les alertes. S'il était conservé par le broker (« retain »), c'est
  indiqué : il ne prouve pas que l'appareil publie encore. Sinon, il doit arriver pendant le délai d'attente du moniteur.
- Un mot-clé ou une valeur attendue sans sujet est refusé à l'enregistrement, au lieu d'être ignoré.
- Le temps de réponse est celui du broker, sans l'attente du message.
- Un opérateur ne peut pas lire un autre sujet avec un mot de passe enregistré par quelqu'un d'autre : il doit le ressaisir.
- Mêmes bibliothèques que dans la 0.32.0, et pas de changement de schéma de la base.

## 0.32.0 — 23 décembre 2026
**Durées plus simples à saisir** : un nombre et une unité, par exemple « 8 heures », au lieu d'un total en secondes.
- **Moniteurs** : intervalle, délai maximal sans battement (Push HTTP), délai entre deux réveils, et délai sans échange
  d'un pair WireGuard.
- **Paramètres** : intervalle entre deux scans, « Hors ligne après », et intervalle des instantanés InfluxDB.
- Une durée trop courte ou trop longue est refusée avec la limite écrite de la même façon. La fiche d'un moniteur affiche
  sa fréquence sans l'arrondir : « toutes les 90 s », « toutes les 8 h ».
- Rien ne change dans les réglages enregistrés, ni dans l'API, les exports et le schéma de la base. Mêmes bibliothèques
  que dans la 0.31.0.

## 0.31.0 — 23 décembre 2026
**OPNsense : pairs WireGuard et mises à jour**, et fréquences proposées selon le type de moniteur.
- **Pairs WireGuard** : un moniteur par pair, connecté si le dernier échange date de moins de 5 min ; ce délai se règle
  pour chaque moniteur. Droit à ajouter à la clé d'API : `VPN: WireGuard: Status`.
- **Services WireGuard et dpinger** : le formulaire et la fiche préviennent que leur état ne dit pas si le tunnel ou la
  passerelle fonctionne, et orientent vers le pair ou la passerelle.
- **Mises à jour du pare-feu** : une nouvelle version d'OPNsense est signalée en orange et par une alerte, sans compter
  comme une panne ni apparaître sur les pages de statut. Droit à ajouter : `Lobby: Dashboard`. WakeMyLAN n'installe rien,
  et n'utilise pas le droit `System: Firmware`.
- **Création d'un moniteur** : intervalle et nombre d'essais proposés selon le type. 60 s pour le réseau, le web et le
  DNS ; 2 min pour les bases de données et MQTT ; 3 min pour OPNsense et Omada ; 5 min pour la messagerie et NTP ; 1 h
  pour les mises à jour du pare-feu. Les moniteurs existants gardent leurs réglages.
- **Moins d'appels aux API** : une même lecture d'OPNsense ou d'Omada sert jusqu'à 60 s à tous leurs moniteurs.
- Mêmes bibliothèques que dans la 0.30.5, et pas de changement de schéma de la base.

## 0.30.5 — 23 décembre 2026
**Outils de publication** : aucun changement dans l'application elle-même.
- Les 7 actions GitHub qui testent le code et construisent l'image Docker passent à leur dernière version : les
  anciennes reposaient sur Node.js 20, que GitHub abandonne. Elles restent figées sur un commit précis.
- Mêmes bibliothèques que dans la 0.30.4, et pas de changement de schéma de la base.

## 0.30.4 — 23 décembre 2026
**Suivi de sécurité des bibliothèques** : aucun changement dans l'application elle-même.
- `requirements.txt` contient désormais la version exacte des 42 bibliothèques Python installées : GitHub peut ainsi
  signaler celles qui deviennent vulnérables. Il remplace `constraints.txt` ; les bibliothèques utilisées directement
  sont listées dans `requirements.in`.
- Mêmes versions installées que dans la 0.30.3, et pas de changement de schéma de la base.

## 0.30.3 — 23 décembre 2026
**Fin des corrections issues de la revue du code** : export et import, droits des comptes, interface, installation.
- **Export et import de la configuration** :
  - appareils fusionnés, positions sur la carte et éléments de même nom correctement repris ;
  - branchements ou groupes en boucle ignorés, et comptés dans le résultat ;
  - un fichier invalide est refusé en entier, avec un message qui dit quel élément pose problème.
- **Maintenances** : choisir un groupe de moniteurs couvre aussi tous ses membres.
- **Push HTTP** :
  - délai de 5 min par défaut et commandes adaptées au délai choisi : celle proposée pour 60 s causait de fausses pannes ;
  - après une pause ou une maintenance, un délai complet est accordé avant de compter un échec ;
  - disponibilité calculée sur le temps, et non sur le nombre de battements.
- **Wake-on-LAN** : si le serveur n'a pas de réseau, aucun essai n'est compté et l'interface le signale.
- **Alertes** : une alerte en cours de nouvel essai n'est plus perdue quand une maintenance commence.
- **Découverte du réseau** : un appareil n'est jamais hors ligne avant deux balayages manqués ; listes Omada de plus de
  1000 clients lues en entier.
- **Interface** :
  - fiche ouverte remise à jour après une coupure de connexion, et dès la première vérification d'un nouveau moniteur ;
  - les noms que vous choisissez ne sont plus traduits ;
  - Paramètres : seuls les réglages modifiés sont enregistrés ;
  - page Notifications de nouveau visible par les opérateurs.
- **Comptes et droits** :
  - changer un mot de passe ferme les autres sessions du compte ;
  - comptes limités à des groupes : plus aucune information sur les machines hors de leur périmètre, et réglages
    choisis par un administrateur conservés.
- **Installation** : port, adresse et dossier des données personnalisés pris en compte par `install.sh` ; contrôles
  supplémentaires dans `cle-usb.sh` ; contrôle de santé Docker avec une adresse d'écoute précise ; liste complète des
  licences des composants.
- Trois nouvelles suites de tests (export et import, comptes et droits, installation).
- Pas de changement de schéma de la base.

## 0.30.2 — 23 décembre 2026
**Fiabilité et sécurité** : corrections issues d'une revue complète du code. Mise à jour conseillée à tous.
- **Alertes** :
  - un retour en ligne est toujours annoncé, même après un essai « en attente », et une alerte n'est plus répétée ;
  - base de données impossible à écrire (carte SD pleine ou en lecture seule) : les alertes et les réveils partent
    quand même, et une notification signale le problème.
- **Groupes** : un membre sans résultat ne bloque plus tout le groupe, il est cité dans le message.
- **Changement d'adresse IP (DHCP)** : la nouvelle adresse est prise dès la fin du balayage suivant. Si l'ancienne passe
  à une autre machine, la panne de l'appareil n'est plus masquée.
- **OPNsense et Omada** : une réponse vide ou imprévue donne un état inconnu au lieu d'une fausse panne.
- **Fiche d'un moniteur** : heures et durées des arrêts exactes sur 7 et 30 jours, disponibilités à jour à l'ouverture.
- **Sécurité** :
  - moniteurs HTTP : taille des réponses et redirections limitées ;
  - connexion : limitation des essais renforcée, taille des requêtes sans session limitée ;
  - secrets : jamais envoyés à un autre serveur que celui pour lequel ils ont été saisis, masqués dans les messages
    d'erreur et dans les URL de l'export sans secrets ;
  - fusion d'appareils : réservée aux administrateurs si un moniteur concerné contient un mot de passe.
- Deux nouvelles suites de tests (moteur de surveillance, durcissement).
- Pas de changement de schéma de la base.

## 0.30.1 — 22 décembre 2026
**Fiche d'un moniteur adaptée à ce qu'il mesure** : un service OPNsense, la présence Wi-Fi Omada ou un groupe n'ont pas de
temps de réponse, leur fiche n'affiche donc plus de valeur ni de courbe en ms vides.
- **État et durée** à la place du temps de réponse : « En marche / Arrêté » pour un service OPNsense, « Connecté /
  Déconnecté » pour le Wi-Fi Omada, avec « depuis… ».
- **Changements d'état** à la place de la courbe : début, fin, durée et message de chaque période (aussi pour les groupes).
- **Pare-feu ou contrôleur injoignable** : la fiche indique de quand date la dernière lecture.
- Passerelle OPNsense : courbe « Latence de la passerelle », mesurée par le pare-feu.
- Push HTTP sans temps envoyé : heure du dernier battement et délai maximal.
- Listes et tableau de bord : plus de « — » quand il n'y a pas de temps de réponse.
- Pas de changement de schéma de la base.

## 0.30.0 — 22 décembre 2026
**Supervision d'un pare-feu OPNsense** par son API, sans agent à installer.
- **Nouveau type de moniteur « Service ou passerelle OPNsense »** :
  - services du pare-feu (Unbound, WireGuard, Kea, NTP, Suricata…) : en ligne s'ils tournent, hors ligne s'ils sont
    arrêtés ;
  - passerelles : état, latence et pertes ;
  - le service ou la passerelle se choisit dans une liste lue sur le pare-feu.
- **Carte OPNsense dans Paramètres → Intégrations** : URL, clé et secret d'API, vérification TLS facultative, bouton
  « Tester la connexion ». Droits nécessaires : « Status: Services » et, pour les passerelles, « System: Gateways ».
- Une seule lecture de l'API toutes les 15 s, partagée par tous les moniteurs OPNsense. Si le pare-feu ne répond
  pas, leur état devient inconnu au lieu de hors ligne.
- Le secret d'API est masqué dans l'interface et exclu de l'export de configuration, comme les autres secrets.
- Correctif : la confirmation de fusion de deux appareils (0.29.0) affichait « ({1}) » au lieu de la MAC.
- Pas de changement de schéma de la base.

## 0.29.0 — 21 décembre 2026
**Appareils à plusieurs adresses MAC** : une machine vue sous deux MAC (bond Wi-Fi + câble, passage du Wi-Fi au câble,
carte réseau remplacée) n'apparaît plus comme deux appareils.
- **Fusion de deux fiches** depuis la fiche appareil :
  - la MAC de l'autre fiche devient une MAC secondaire ;
  - ses adresses IP, son historique, ses moniteurs et ses groupes sont repris, puis sa fiche est supprimée ;
  - un événement « Appareil fusionné » est ajouté à l'historique.
- **Suggestion automatique** quand deux fiches ont utilisé la même adresse IP avec le même nom d'hôte. L'IP seule ne
  suffit pas : le DHCP la redonne à d'autres machines.
- **Adresses MAC listées sur la fiche** : la principale sert au Wake-on-LAN. Une MAC secondaire peut devenir la principale
  (le watchdog WoL des moniteurs de l'appareil suit) ou être détachée.
- **Découverte** : une MAC secondaire vue sur le réseau met à jour l'appareil fusionné, sans créer de nouvelle fiche.
- **Moniteurs** : la présence ARP et Wi-Fi Omada accepte toutes les MAC de l'appareil. L'historique WoL, les droits des
  comptes limités et la sauvegarde de la configuration en tiennent compte.
- Liste Réseau : badge « +1 » à côté de la MAC ; la recherche trouve aussi les MAC secondaires.
- Version 2 du schéma de la base (table `device_macs`) : une version antérieure refusera de démarrer sur cette base.

## 0.28.1 — 21 décembre 2026
- **Membres obligatoires d'un groupe de moniteurs repérés** par un badge « obligatoire » dans le tableau de bord et
  la page Moniteurs (liste et cartes). Son info-bulle rappelle la règle : s'il tombe, le groupe passe hors ligne.
  Même couleur sur la fiche du groupe, où le badge était bleu comme celui du WoL.
- README : captures de la page Wake-on-LAN et des réglages du watchdog.

## 0.28.0 — 21 décembre 2026
Fin de l'harmonisation de l'interface : la page Paramètres adopte le style des autres pages.
- **Menu latéral avec pictogrammes** à la place des onglets. Il reste visible pendant le défilement ; sur mobile, il
  devient un bandeau horizontal qui se place sur l'onglet ouvert.
- **Cartes avec en-tête** à la place des blocs encadrés ; la Sauvegarde est découpée en trois cartes (configuration,
  base de données, copie hors de la carte SD).
- **Général** : informations système en tuiles (version, interface surveillée, passerelle, écoute ARP, dernier scan).
- **Intégrations** :
  - une tuile d'état par service (Home Assistant, InfluxDB, Syslog, Omada) : désactivé, à enregistrer, connecté,
    fonctionne, en erreur. Un clic mène à la carte du service ;
  - en-tête de carte avec pictogramme, badge d'état et interrupteur d'activation.
- Champs numériques de largeur raisonnable.

## 0.27.1 — 21 décembre 2026
- **Fiche appareil** harmonisée avec les autres pages :
  - pictogramme du type et étoile des favoris dans l'en-tête ;
  - tuiles État, Moniteurs, Réveils WoL, Événements et Découvert ; un clic sur les trois du milieu mène à la section ;
  - carte Identité sans doublons, avec le lien vers l'appareil parent ;
  - moniteurs présentés comme sur le tableau de bord.
- **Fiche moniteur** harmonisée :
  - tuiles Réponse actuelle, Disponibilité 24 h, 7 j et 30 j (colorées, avec jauge ; un clic change la période de
    l'historique), Dernière vérification, Réveils WoL ;
  - membres d'un groupe présentés comme dans la liste des moniteurs.
- Boutons Pause / Reprendre : pictogrammes au lieu de ⏸ ▶, qui s'affichaient comme un carré vide avec certaines
  polices.
- Favoris du tableau de bord : « vu il y a… » traduit.
- README : nouvelles captures d'écran, mise à jour vers la dernière version publiée, réglages du service conservés
  avec `systemctl edit`.

## 0.27.0 — 21 décembre 2026
Audit complet du code (fiabilité, sécurité, interface, exploitation) et corrections.

**Surveillance**
- Contrôleur Omada injoignable (redémarrage, mise à jour) ou moteur ARP arrêté : les moniteurs gardent leur dernier
  état avec le message « API Omada indisponible », sans alerte, sans réveil WoL et sans fausser la disponibilité.
  Une seule requête au contrôleur toutes les 15 s pendant la panne, au lieu d'une par moniteur.
- Enregistrer un moniteur (renommage, intervalle, notifications) ne remet plus son état à zéro : plus d'alerte en
  double ni de nouvelle salve de réveils. Seul un changement de la vérification (type, cible, sonde) le fait.
- Fin de maintenance : l'alerte « de nouveau en ligne » est envoyée pour une machine tombée avant la maintenance ;
  une machine toujours hors ligne ne déclenche pas de seconde alerte.
- Une notification réessayée après une coupure n'est plus envoyée si l'état du moniteur a changé entre-temps
  (plus de « hors ligne » reçu après le « rétabli »).
- Maintenance illisible : refusée à l'import, ignorée (et signalée) si elle est déjà en base, au lieu d'arrêter la
  surveillance.
- Réveil manuel d'une machine déjà allumée : compté comme réussi, et non plus « sans effet » à la panne suivante.
- Liste des moniteurs bien plus rapide à charger (disponibilité 7 et 30 jours tirée des totaux journaliers) ; les
  pages Moniteurs et Réseau gardent recherche, tri et sélection quand on change de filtre ou de moniteur.
- Moins d'écritures sur la carte SD (appareil revu à la même adresse : une écriture toutes les 30 s au plus) ;
  premières vérifications étalées au démarrage.

**Sécurité**
- Création du compte initial : refus immédiat une fois l'installation faite, essais limités.
- Réveil manuel : l'adresse de diffusion doit être une adresse IPv4 du réseau local.
- Jeton InfluxDB et mot de passe MQTT à ressaisir si le serveur change ; à l'import d'une configuration, un secret
  en place n'est jamais réutilisé vers un autre serveur (paramètres, canaux de notification, sondes).
- Mot de passe ou jeton écrit dans l'adresse d'une sonde HTTP : masqué pour les lecteurs et dans l'export « sans
  secrets », comme le sujet ntfy et l'adresse d'un webhook (repris tels quels au réimport sur la même installation).
- Codes MFA et codes de secours : un même code envoyé deux fois en même temps n'ouvre qu'une session.
- Droits d'un compte limité toujours à jour, même modifiés pendant un calcul ; maintenances limitées à ses moniteurs.
- WebSocket limité au serveur de la page (CSP) ; HSTS en HTTPS.

**Interface**
- Notifications, Utilisateurs et Journal harmonisés : compteurs cliquables, recherche, pictogrammes d'état,
  avatars des comptes (rôle, session ouverte).
- Notifications à l'écran limitées à 5 et regroupées (« 30 nouveaux appareils »).
- Déconnexion : toutes les données du compte précédent sont effacées de la page.
- Préférences d'affichage corrompues ignorées au lieu de bloquer une page ; carte vivante sans minuterie oubliée.
- Fiche d'un appareil ou d'un moniteur supprimé pendant sa consultation : signalée.
- Accessibilité : menu mobile, liens au clavier dans les tableaux, raccourcis du Journal, notifications annoncées.
- Mobile : la barre du haut ne s'étire plus sur les pages courtes.

**Exploitation**
- Tests de l'application lancés sur GitHub avant chaque publication de l'image (`tests/run_all.sh`), contrôle de
  la version, droits du workflow réduits.
- Journaux Docker limités à 3 × 10 Mo.
- Version du schéma enregistrée dans la base : une version plus ancienne du programme refuse de l'ouvrir.

## 0.26.0 — 21 décembre 2026
- **Barre d'état sur toutes les pages** : appareils et moniteurs en ligne, pannes (pastille rouge clignotante),
  moniteurs dégradés, en maintenance, appareils non reconnus. Chaque pastille ouvre la page filtrée ; mise à jour
  en temps réel, sans requête de plus.
- **Paramètres → Options d'affichage** (aussi pour les comptes non administrateurs) : afficher ou masquer la barre
  d'état, la placer en haut de la page ou en bas de l'écran, afficher ou non les favoris du tableau de bord, thème
  automatique, clair ou sombre. Réglages enregistrés dans le navigateur.
- **Tableau de bord** : le bandeau d'état général est remplacé par la tuile « Moniteurs en ligne », qui affiche le
  pourcentage, une jauge en trois couleurs (en ligne, partiels, en panne) et une couleur qui passe du vert au rouge
  selon la part de moniteurs qui ne répondent pas. La tuile « En panne » liste les moniteurs concernés au survol.
- **Groupes, Wake-on-LAN, Maintenances et Pages de statut** harmonisés avec la base d'interface commune :
  - Groupes : compteurs, recherche, cartes (jauge, pictogramme et état de chaque machine) ou tableau.
  - Wake-on-LAN : compteurs (réussis avec temps moyen de réveil, sans effet, non vérifiés), réveil rapide des
    favoris hors ligne, recherche dans le journal.
  - Maintenances : compteurs (en cours, planifiées, récurrentes, terminées), recherche, délai avant la prochaine.
  - Pages de statut : compteurs, recherche, cartes avec l'état des services publiés.
- Un tableau large défile dans sa carte au lieu d'élargir la page sur mobile.

## 0.25.0 — 21 décembre 2026
- **Tableau de bord repensé**, avec la base d'interface commune :
  - **Bandeau d'état général** : vert quand tous les moniteurs sont en ligne (appareils en ligne, disponibilité
    moyenne sur 24 h), orange s'il y a des moniteurs dégradés, rouge avec la liste cliquable des moniteurs en panne
    et leur dernier message.
  - **Compteurs cliquables** : appareils en ligne, non reconnus, moniteurs en ligne, en panne, dégradés, réveils
    WoL sur 24 h. Chacun ouvre la page Réseau, Moniteurs ou Wake-on-LAN déjà filtrée.
  - **Favoris** : accès rapide aux appareils favoris, avec leur état et un bouton de réveil s'ils sont hors ligne.
  - **Moniteurs** : mêmes lignes que la page Moniteurs (pictogramme du type, pastille d'état, historique,
    disponibilité 24 h) ; présentation et groupes repliés mémorisés.

## 0.24.0 — 21 décembre 2026
- **Page Moniteurs repensée**, sur le modèle de la page Réseau :
  - **Bandeau de compteurs cliquables** : moniteurs (et disponibilité moyenne sur 24 h), en ligne (jauge), en panne,
    dégradés (partiels ou en attente), en maintenance, en pause. Un clic filtre la liste.
  - **Affichage en liste ou en cartes** : pictogramme du type de moniteur avec pastille d'état (clignotante en
    cas de panne), disponibilité 24 h, historique des derniers relevés ; les cartes ajoutent la disponibilité sur
    7 et 30 jours, le groupe parent et le temps de réponse. Pendant l'édition, la colonne de gauche reste en liste.
  - **Regroupement** par groupe de moniteurs (arborescence), état, type ou appareil, avec sections repliables, et
    filtre par type.
  - Affichage, regroupement, sections et groupes repliés mémorisés dans le navigateur.
- **Base d'interface commune** (bandeau, bascule d'affichage, sections repliables, pictogrammes d'état) partagée
  par les pages Réseau et Moniteurs, pour harmoniser les autres pages dans les prochaines versions.

## 0.23.0 — 21 décembre 2026
- **Page Réseau repensée** :
  - **Bandeau de compteurs cliquables** : appareils (et nouveaux en 24 h), en ligne (pourcentage et jauge), hors ligne,
    non reconnus, favoris, et en Wi-Fi avec Omada. Un clic filtre la liste, un second clic retire le filtre.
  - **Affichage en tableau (par défaut) ou en cartes** : icône du type d'appareil avec pastille d'état, adresses,
    badges et groupes, borne Wi-Fi et barres de signal ou switch et port (Omada), favori, réveil et sélection des
    nouveaux. Le tableau montre aussi l'icône et la borne sous le nom.
  - **Regroupement** par sous-réseau, groupe, borne ou switch (Omada), type, fabricant ou découverte. Chaque
    section indique ses appareils en ligne et se replie d'un clic ; en regroupement par groupe, bouton « Réveiller »
    pour ses machines hors ligne.
  - Le mode d'affichage, le regroupement et les sections repliées sont mémorisés dans le navigateur.

## 0.22.0 — 21 décembre 2026
- **Carte du réseau : vue vivante** (dernier onglet, après Topologie, Par groupe et Schéma) : carte animée du réseau
  disposée en éventail autour de la box, sans croisement de liens. Chaque switch ou borne reçoit un secteur à la
  taille de sa branche. Les liens Wi-Fi sont repris du contrôleur Omada, colorés selon le signal ; les bornes
  inconnues de l'inventaire apparaissent en fantôme. Zones colorées par sous-réseau ou par groupe, onde à chaque
  changement d'état ou réveil, pulsation rouge des appareils surveillés en panne, recherche, mini-carte, zoom,
  plein écran et panneau de détail (signal, moniteurs, Réveiller, Ouvrir la fiche). Un appareil glissé est
  épinglé avec sa branche, indépendamment du Schéma ; « Disposition automatique » libère tout. Animations
  désactivables (et coupées si le système demande moins d'animations).
- La Carte du réseau s'ouvre toujours sur la vue **Topologie**.

## 0.21.1 — 21 décembre 2026
- **Groupes : nom des machines de nouveau visible** dans l'encadré « Machines » de l'édition d'un groupe. Un style
  prévu pour les cases à cocher de la carte du réseau écrasait les lignes de la liste depuis la 0.15.0 : seules
  l'adresse IP et l'adresse MAC restaient lisibles.

## 0.21.0 — 20 décembre 2026
- **Clients Omada dans la page Réseau** : quand un contrôleur Omada est réglé, ses clients connectés sont ajoutés
  chaque minute à l'inventaire, y compris ceux d'autres réseaux ou VLAN que le scan ARP ne voit pas (nom d'hôte et
  fabricant repris du contrôleur s'ils manquent). Aucun paquet n'est envoyé aux appareils. Option « Ajouter les
  clients du contrôleur à la page Réseau » dans **Paramètres → Réseau** (activée par défaut). Si le contrôleur
  devient injoignable, les appareils qu'il était seul à voir gardent leur dernier état.
- **Colonne « Découvert par »** : procédé qui a trouvé chaque appareil (scan ARP, écoute ARP, Omada, local,
  sauvegarde), badge « + Omada » pour un appareil trouvé par ARP et vu aussi par le contrôleur, tri et filtre par
  procédé (dont « Vus par le contrôleur Omada »). La fiche de l'appareil indique aussi sa dernière vue par Omada,
  et l'en-tête de la page le nombre de clients connectés au contrôleur ou son erreur.

## 0.20.0 — 19 décembre 2026
- **Pause depuis l'édition d'un moniteur** : bouton « ⏸ Pause » / « ▶ Reprendre » dans l'en-tête du panneau
  d'édition. La surveillance s'arrête ou reprend tout de suite, historique et réglages conservés, sans
  enregistrer les autres modifications en cours.
- **Cloner un moniteur** : bouton « ❐ Cloner » dans l'édition et sur la page du moniteur. Il ouvre un nouveau
  moniteur avec les mêmes réglages (type, cible, fréquence, groupe, Wake-on-LAN, canaux de notification), nommé
  « … (copie) », à ajuster avant d'enregistrer. Un mot de passe enregistré n'est repris que si la copie vise le
  même serveur, le même port et le même compte ; sinon il faut le ressaisir. Une copie de Push HTTP reçoit son
  propre lien secret, une copie de groupe part sans membres.

## 0.19.0 — 19 décembre 2026
- **Plages horaires des notifications** : chaque canal peut n'envoyer qu'à certaines heures. Choix rapides
  combinables (24/7/365, semaine de travail, week-end, heures de bureau, hors heures de bureau, journée), outil
  « jours + plage horaire » (de … à …, y compris à cheval sur minuit) et grille de la semaine à la demi-heure, à
  cocher en cliquant ou en glissant (clic sur un jour ou une heure pour toute la ligne ou toute la colonne).
  Hors plage, l'alerte n'est pas envoyée sur ce canal (heure du serveur) ; le bouton « Envoyer un test » ignore
  les plages. Les plages sont incluses dans l'export de la configuration.

## 0.18.0 — 19 décembre 2026
- **Présence Wi-Fi par le contrôleur Omada** : nouveau type de moniteur « Présence Wi-Fi (Omada) ». La présence
  d'un appareil est lue dans la liste des clients d'un contrôleur TP-Link Omada (Open API), sans lui envoyer aucun
  paquet : les caméras et objets sur batterie ne sont plus réveillés par la surveillance. Le message indique la
  borne, le réseau Wi-Fi et le signal (« signal faible » sous -75 dBm). Contrôleur à régler une fois dans
  **Paramètres → Réseau** (application Open API en mode « Client », bouton « Tester la connexion ») ;
  tous les moniteurs Omada partagent la même lecture. Contrôleurs 5.x et 6.x, appareil choisi dans le réseau ou
  adresse MAC saisie.
- **Paramètres réorganisés en onglets** : Général (état du système, notifications, conservation des données),
  Réseau (découverte, contrôleur Omada), Intégrations (Home Assistant, InfluxDB, Syslog), Sécurité (MFA
  obligatoire, durée des sessions), Sauvegarde et Mon compte (langue, MFA, mot de passe). Une seule barre
  « Enregistrer » en bas de l'écran indique les modifications non enregistrées, avec « Annuler » ; quitter la page
  sans enregistrer demande confirmation.

## 0.17.3 — 15 décembre 2026
- **Réseau** : les nouveaux appareils ont une case à cocher. Cochez ceux qui vous intéressent (ou tous ceux
  affichés, avec la case de l'en-tête), puis « Marquer comme connus ».
- **Journaux du service** (`journalctl`, `docker logs`) : les liens secrets des moniteurs Push HTTP et des pages
  de statut y sont maintenant masqués (`/api/push/••••`), comme ils l'étaient déjà dans la page Journal et l'envoi
  Syslog. Les lignes déjà enregistrées ne changent pas : masquez-les avant de partager un ancien extrait.

## 0.17.2 — 15 décembre 2026
- **Interface en anglais, allemand, italien et espagnol** : traduction de textes restés en français
  (« groupe », « 7 j », « 30 j », « nouveau », « obligatoire », « facultatif », « jamais », seuils des groupes,
  alertes affichées à l'écran…).
- **Documentation** : README en anglais avec captures d'écran, version française dans `README.fr.md`.

## 0.17.1 — 15 décembre 2026
**Correctifs de sécurité — mise à jour recommandée à tous.** Après la mise à jour, chaque utilisateur doit se
reconnecter une fois.
- **Vérification en deux étapes** : les codes faux sont maintenant comptés par compte, et le blocage ne peut
  plus être contourné en se reconnectant. Auparavant, une personne connaissant déjà le mot de passe pouvait
  essayer des codes sans limite.
- **Sondes de bases de données et de messagerie** : un opérateur ne peut plus changer la requête, le chiffrement
  ou un autre réglage d'une sonde en gardant le mot de passe enregistré ; il doit le ressaisir.
- **MFA obligatoire** : appliquée tout de suite aux sessions déjà ouvertes (utilisateur promu, réglage modifié)
  et dès la création du premier compte administrateur.
- **Sessions** : la base ne contient plus que l'empreinte des jetons. Une copie de la base ne permet plus de
  reprendre une session ouverte.
- **Mot de passe ou code redemandé dans une session ouverte** : essais limités, comme à la connexion.
- **Sondes MariaDB / MySQL, PostgreSQL, MongoDB et Redis en TLS** : nouvelle option « Vérifier le certificat TLS »,
  active pour les nouveaux moniteurs. Les moniteurs existants gardent leur comportement : cochez-la si votre
  serveur a un certificat reconnu.
- **Journal** : un texte reçu de l'extérieur ne peut plus créer de fausses lignes.
- **Pages de statut** : les liens inconnus n'occupent plus de mémoire.

## 0.17.0 — 15 décembre 2026
- **Copie automatique des sauvegardes hors de la carte SD** (Paramètres → Sauvegarde), au choix :
  - **partage réseau** SMB 2 / 3 (NAS, Windows, Samba), sans montage ni droits root, Docker compris ;
  - **clé USB**, préparée une fois par `sudo bash deploy/cle-usb.sh` (jamais formatée). Rien n'est écrit
    si elle est absente.
- Copies manquées rattrapées toutes les heures, nombre de copies conservées réglable (30 par défaut),
  boutons « Tester l'écriture » et « Copier maintenant », alerte sur le tableau de bord après 3 jours d'échec.
- Un dossier par installation (`wakemylan-<machine>`) : plusieurs peuvent partager le même emplacement.
- Les copies contiennent toute la base, secrets compris, et ne sont pas chiffrées : réservez l'accès à
  l'emplacement choisi.
- Installation sans Docker : relancer `install.sh` (nouvelle dépendance `smbprotocol`, accès du service à
  `/mnt` et `/media`).

## 0.16.5 — 15 décembre 2026
- **Home Assistant (MQTT) — machines plus complètes** : pour chaque machine exposée, nouvelles entités
  « Présent » (présence), « Adresse IP », « Adresse MAC », « Fabricant », « Dernière connexion »
  (dernière arrivée sur le réseau), « Première connexion » et « Nouveau » (appareil pas encore reconnu),
  en plus du `device_tracker` et du bouton « Réveiller ». Dates au format horodatage de Home Assistant.
  État complet en JSON sur `wakemylan/device/<mac>/state`.

## 0.16.4 — 12 décembre 2026
- **Tableau de bord — présentation des moniteurs** : « Liste » (tous les moniteurs, les pannes d'abord)
  ou « Par groupe » (chaque moniteur sous son groupe, groupes repliables). Choix mémorisé dans le navigateur.
- **Moniteurs — édition directe** : un clic sur un moniteur ouvre son édition à droite de la liste, qui
  reste affichée (création au même endroit). Enregistrer garde le moniteur ouvert ; confirmation avant
  d'abandonner des modifications non enregistrées ; bouton Supprimer dans le formulaire ; « Historique → »
  mène aux graphiques. Les comptes en lecture seule ouvrent toujours la page du moniteur.

## 0.16.3 — 11 décembre 2026
- **Carte du réseau, vue « Par groupe » — glisser-déposer** : une machine glissée d'un groupe à un autre
  y est déplacée ; avec Ctrl, elle est ajoutée sans quitter son groupe ; déposée dans « Sans groupe »,
  elle est retirée du groupe de départ. Groupe survolé encadré, confirmation après chaque changement.
  Réservé aux administrateurs (comme le choix des groupes sur la fiche d'une machine).

## 0.16.2 — 10 décembre 2026
- **Docker — correction** : erreur « No such file or directory: 'ip' » et réseau non détecté. Depuis la
  0.15.0, la commande `ip` était absente de l'image (retirée avec un paquet dont elle dépend).
  L'installation sans Docker n'est pas concernée.
- Le test de l'image avant publication vérifie désormais la détection des interfaces réseau.

## 0.16.1 — 10 décembre 2026
- **Carte du réseau — remplacement d'un équipement** : bouton ✎ puis « Permuter avec… ». Le nouvel
  appareil (nouvelle box, nouveau switch) prend la place de l'ancien : point de branchement, port,
  position sur le schéma et tous les appareils qui y étaient branchés ; l'ancien prend la place du
  nouveau (en général « Non placés »). Fonctionne aussi si le nouveau était branché derrière l'ancien.
  Opération en tout ou rien, inscrite au journal d'audit ; une seconde permutation rétablit l'état initial.

## 0.16.0 — 9 décembre 2026
- **Six nouveaux canaux de notification** :
  - **Gotify** (serveur auto-hébergé) : priorité respectée, lien cliquable ;
  - **Telegram** (bot créé avec @BotFather) : discussion privée, groupe, canal ou sujet d'un groupe ;
  - **Discord** (webhook d'un salon) : message encadré, coloré selon l'événement ;
  - **WhatsApp** par le service gratuit CallMeBot, vers son propre numéro ;
  - **Signal** par un serveur signal-cli-rest-api (numéros ou groupes) ;
  - **Webhook** : requête POST en JSON, en-tête d'authentification facultatif, champ `text` compris
    par Slack, Mattermost, Rocket.Chat…
- Choix du service **classé par catégories** (applications de notification, messageries,
  intégrations), et liste des canaux regroupée de la même façon.
- Jetons, clés et adresses de webhook jamais renvoyés au navigateur ; à ressaisir si la
  destination change. Un canal importé sans son secret est désactivé.
- Sécurité : les adresses des requêtes sortantes ne sont plus écrites dans le journal système
  (le jeton d'un bot Telegram en fait partie) ; secrets masqués dans les messages d'erreur.

## 0.15.1 — 9 décembre 2026
Optimisation des performances, sans changement de fonctionnement.
- **Base de données** : nouvel index sur l'historique des mesures, disponibilités 24 h / 7 j / 30 j
  calculées 3 à 4 fois plus vite (créé automatiquement au premier démarrage). Écritures regroupées
  sur la carte SD : une seule par vérification de moniteur (au lieu de trois) et une seule par lot
  d'appareils vus sur le réseau (au lieu de deux par appareil) ; moins d'usure, et plus de données
  à moitié écrites en cas de coupure.
- Enregistrement des groupes, membres, maintenances, pages de statut, notifications et accès des
  utilisateurs en tout ou rien.
- Événements temps réel diffusés après l'écriture en base : un navigateur lent ne bloque plus la base.
- Contextes TLS réutilisés (vérifications HTTPS et sondes), client InfluxDB réutilisé, états MQTT
  identiques non renvoyés, détection de l'interface réseau hors de la boucle principale, balayage
  ARP plus économe.
- Fichiers de l'interface compressés (environ 5 fois moins à transférer).
- Interface : un seul chargement des données au démarrage, Journal qui ne redessine plus toutes ses
  lignes à chaque arrivée, formats de date et traductions plus rapides, schéma du réseau plus fluide,
  pas de rafraîchissement quand l'onglet est caché.

## 0.15.0 — 8 décembre 2026
- **Docker : le conteneur ne tourne plus en root.** L'application s'exécute sous un utilisateur dédié
  (uid/gid 1000) avec la seule capacité NET_RAW, attachée à Python ; l'image ne contient plus aucun
  programme setuid. ⚠️ **Mise à jour d'une installation Docker existante** : avant de redémarrer,
  lancez `sudo chown -R 1000:1000 data` dans le dossier du `docker-compose.yml`, et reprenez le
  nouveau `docker-compose.yml` (option `no-new-privileges` retirée). Si le dossier n'est pas
  accessible, WakeMyLAN s'arrête au démarrage en indiquant cette commande.
- **Carte du réseau — sélection multiple** : cases à cocher dans la vue Topologie (et « Tout
  sélectionner » parmi les non placés), barre « Brancher la sélection sur… » ; glisser un appareil
  sélectionné emmène toute la sélection. Dans le Schéma : Ctrl / Maj + clic, sélection par zone
  (Maj + glisser) et déplacement groupé. Le branchement groupé est atomique : refusé en entier s'il
  créait une boucle.
- « Tout brancher sur la box » en une seule opération.
- Image Docker testée automatiquement avant publication (utilisateur, capacités, démarrage) ; plus
  d'attestation de provenance, qui contenait l'adresse e-mail de la personne ayant publié.
- README : section « Pré-requis » (processeur, mémoire, disque, réseau), avec des mesures réelles.

## 0.14.2 — 4 décembre 2026
- **Nouvelle licence : PolyForm Noncommercial 1.0.0.** WakeMyLAN peut être utilisé, modifié, redistribué
  et repris comme base d'un autre projet, à des fins non commerciales (usage personnel, associations,
  enseignement, recherche, services publics). Tout usage commercial nécessite l'accord de l'auteur.
- Licences des composants tiers dans `THIRD-PARTY-NOTICES.md` ; page À propos et README mis à jour.
- Image Docker : fichiers de licence inclus et étiquette `org.opencontainers.image.licenses`.

## 0.14.1 — 3 décembre 2026
- **Menu Aide** : instructions de base (premiers pas, réseau, moniteurs, Wake-on-LAN et watchdog,
  maintenances, pages de statut, notifications, comptes, sauvegarde) avec liens vers les vues
  concernées, et renvoi vers la documentation sur GitHub.
- **Menu À propos** : version installée, auteur, licence, liens vers le projet et l'historique des
  versions, composants tiers et leurs licences.
- **Licence** : fichier `LICENSE` (tous droits réservés, usage personnel et non commercial) et section
  « Licence » du README.

## 0.14.0 — 3 décembre 2026
- **Logo de l'application** : barre latérale, écran de connexion, icône d'onglet (interface et pages
  de statut publiques), icône d'écran d'accueil (iPhone, Android) et README.
- **Vue Réseau — purge des vieux appareils à MAC aléatoire** (administrateurs) : aperçu, suppression
  immédiate et suppression automatique horaire au choix, au-delà d'une durée hors ligne (30 jours par
  défaut). Ne sont supprimés que les appareils ni reconnus, ni favoris, ni nommés, ni annotés, ni
  utilisés par un moniteur, un groupe ou comme parent d'un autre appareil.
- **Home Assistant (MQTT)** : changer de broker, de port, de préfixe de découverte ou de sujet de base
  retire les anciennes entités (plus de doublons) ; les états conservés des moniteurs supprimés et des
  appareils retirés sont effacés du broker ; un moniteur créé apparaît tout de suite dans Home
  Assistant (jusqu'à 10 min auparavant).
- **Dépendances Python figées** : `constraints.txt` fixe la version exacte des 37 bibliothèques ;
  l'installation et l'image Docker n'installent que ces versions testées. Mise à jour :
  `tools/freeze_deps.py` (voir README, « Dépendances »).
- Installation : plus de message d'erreur curl pendant la vérification du démarrage.

## 0.13.4 — 3 décembre 2026
Audit complet de fiabilité et de sécurité (5 audits en parallèle : moteur, réseau, API, données, interface).

**Interface**
- **Critique** : enregistrer un moniteur de service ou TCP sans rien modifier remettait son port, sa base,
  sa requête et sa sécurité à leurs valeurs par défaut (ex. IMAP 993/SSL -> 143). Corrigé.
- Passer d'un canal de notification à un autre n'efface plus la configuration du second.
- Fiche appareil : la saisie en cours n'est plus effacée quand l'appareil change d'état.
- Session expirée : le flux temps réel est coupé (il survivait au compte suivant dans le même onglet),
  reconnexion progressive (3 à 30 s) puis retour à l'écran de connexion.
- Toute action qui échoue affiche désormais un message (plus d'échec muet) ; déconnexion possible même
  serveur injoignable ; écran de connexion si le serveur ne répond pas au chargement.
- Journal : le défilement automatique continue une fois les 3000 lignes atteintes ; page Paramètres :
  plus d'interrogations qui s'accumulent ; groupe : membres ajoutés visibles tout de suite ; nom d'un
  nouvel appareil correct dans l'activité du tableau de bord.

**Surveillance**
- Un moniteur hors ligne ne renvoie plus d'alerte à chaque redémarrage ou modification, et le watchdog
  WoL reprend ses tentatives où il en était (plus de nouvelle salve de réveils).
- Groupes : un sous-groupe vide ne bloque plus son groupe parent ; une seule évaluation par cycle (plus
  de fausse panne) ; nouveaux essais comptés une fois par intervalle.
- Push HTTP : un battement arrivé pendant le constat d'absence ne fait plus perdre l'alerte de retour.
- Délai total borné pour toute vérification (un serveur HTTP qui répond octet par octet bloquait la
  surveillance) ; sondes à pilote : une sonde ne démarre que si un fil est libre.
- Sonde ARP liée à un appareil : une autre machine ayant récupéré son IP n'est plus prise pour lui.
- Plage WoL avec début = fin : toujours active (au lieu de jamais) ; fin de maintenance prise en compte
  en une minute au plus ; démarrage après la synchronisation de l'heure.

**Réseau et intégrations**
- Découverte : une demande de scan pendant un balayage n'est plus perdue ; moteur ARP arrêté : les
  appareils ne passent plus tous hors ligne (Home Assistant : plus de fausse absence générale) ;
  bascule Ethernet / Wi-Fi : une seule fiche pour le Pi.
- MQTT : la synchronisation survit à un broker lent ; commandes de réveil acceptées seulement si le
  message vaut PRESS, n'est pas conservé (retain) et vise une machine publiée ; anti-rafale.
- Notifications : 3 nouvelles tentatives (30 s, 2 min, 10 min) après une panne réseau ; canaux en
  parallèle ; message « nouveaux appareils » tronqué pour Pushover.
- InfluxDB : plus de points perdus quand le tampon est plein ; retours à la ligne échappés.

**Sécurité**
- Jeton Push HTTP jamais transmis aux lecteurs par le temps réel.
- Flux temps réel fermé à la déconnexion et au changement de mot de passe ; rôle modifié appliqué
  immédiatement ; session revérifiée chaque minute.
- Opérateur limité : plus de rattachement à un groupe de moniteurs hors périmètre ; il ne voit plus la
  configuration des canaux de notification (sujet ntfy, clé Pushover).
- MFA déjà active : plus remplaçable par une simple session (il faut la désactiver avec mot de passe + code).
- Secret ntfy conservé seulement si le serveur et le compte ne changent pas.
- Corps de requête limité (1 Mo, 32 Mo pour l'import) ; nombres démesurés refusés proprement ;
  réglages bornés (ex. durée de session 1 à 365 jours) ; dates de maintenance bornées.
- Un identifiant bloqué par des essais depuis d'autres adresses reste utilisable depuis une adresse
  déjà connectée avec succès.
- Fichiers de données créés en accès réservé au service, y compris sous Docker.

**Données**
- Import de sauvegarde vérifié entièrement avant écriture et fait en une seule transaction (une
  erreur ne laisse plus un import à moitié fait ni des réglages invalides).
- Migrations en une transaction : une coupure pendant la mise à jour ne peut plus laisser les comptes
  sans administrateur.
- Purge de l'historique par lots (la base n'est plus figée plusieurs secondes) et fichier -wal ramené
  à sa taille normale ; purge et sauvegarde quotidienne indépendantes.
- Téléchargement de la base : copies simultanées possibles, copie supprimée après envoi ; copies
  interrompues nettoyées ; espace disque vérifié avant copie.
- Arrêt propre : notifications en cours terminées avant la fermeture de la base.
- Installation : copie de la base avant mise à jour, démarrage vérifié par l'interface (60 s).
- Instructions de restauration complétées (supprimer les fichiers -wal / -shm).

## 0.13.3 — 3 décembre 2026
Revue de code (fiabilité, sécurité, performances) :
- **Fiabilité — boucle des moniteurs** : une erreur imprévue (base occupée, cas non prévu…) arrêtait
  définitivement la surveillance du moniteur jusqu'au redémarrage ; elle est désormais journalisée
  et la surveillance reprend 30 s plus tard.
- **Fiabilité — fils dédiés** : les sondes à pilote bloquant (bases de données, SMTP / IMAP / POP3)
  ont leurs propres fils, et le hachage des mots de passe (scrypt) les siens (2, mémoire bornée) :
  des serveurs qui ne répondent plus ne peuvent plus retarder la connexion des utilisateurs.
- **Sécurité — mot de passe des sondes** : laissé vide lors d'une modification, il n'est conservé
  que si la sonde vise toujours le même serveur (machine, port, identifiant) ; sinon il faut le
  ressaisir. Un opérateur ne peut plus rediriger une sonde pour récupérer le mot de passe enregistré.
- **Sécurité — anti force brute** : le garde-fou mémoire effaçait tous les compteurs au-delà de
  10 000 entrées (une attaque répartie pouvait lever les blocages) ; seuls les échecs anciens et les
  blocages expirés sont oubliés, au plus une fois par minute (pas de coût quadratique en rafale).
- **Sondes** : Redis lit la réponse complète (AUTH + PING en plusieurs paquets) ; une réponse
  malformée (MariaDB, SQL Server…) donne « réponse inattendue » au lieu d'une erreur interne ;
  NTP : nom inconnu ou réseau injoignable signalés proprement.
- **Performances** : la surveillance de l'interface réseau lit la table de routage du noyau toutes
  les 5 s au lieu de lancer deux fois `ip` (≈ 34 000 processus par jour en moins) ; contrôle complet
  chaque minute ou dès que la route par défaut change.

## 0.13.2 — 3 décembre 2026
- **Détail d'un moniteur : nouvelle carte « Historique »** (1 h à 30 j) :
  - **frise de disponibilité** pour toutes les sondes, groupes compris : bande continue en ligne /
    hors ligne / partiel / maintenance, durée de chaque période au survol, part du temps en ligne,
    durée et nombre de coupures ; une absence de vérification (pause, service arrêté) apparaît en
    « pas de données » au lieu de prolonger le dernier état ;
  - **Push HTTP : régularité des battements** à la place de la courbe de latence vide : délai écoulé
    entre deux battements reçus, comparé au délai maximal (ligne pointillée), barres en retard en
    rouge et battements signalant un problème en orange ;
  - la courbe du temps de réponse n'est affichée que si la sonde en mesure un (Push HTTP : avec
    `?ping=`), sur la même fenêtre de temps que la frise ; les pannes n'y sont plus figurées par des
    points rouges sur la ligne 0.
- Les battements réellement reçus sont distingués des échecs constatés faute de battement
  (historique existant compris).

## 0.13.1 — 3 décembre 2026
- **Correctif : QR code de la MFA tronqué, impossible à scanner.** Il était généré à taille fixe
  (265 px) puis affiché dans un cadre de 220 px : le navigateur le coupait au lieu de le réduire.
  Il est désormais vectoriel à l'échelle de son cadre (240 px), avec la marge blanche de 4 modules
  recommandée par la norme QR. Vérifié par décodage automatique de l'image affichée.

## 0.13.0 — 3 décembre 2026
- **Pages de statut personnalisables** (bouton « Personnaliser ») :
  - **durée d'observation** : 24 heures (48 tranches de 30 min), 7 jours (56 tranches de 3 h),
    30 ou 90 jours (un bloc par jour) ; la disponibilité affichée porte sur cette durée (+ 24 h) ;
  - **disposition à la souris** : chaque moniteur est un bloc sur une grille de 12 colonnes,
    déplaçable par sa poignée ⋮⋮ et **redimensionnable** par son coin (largeur de 3 à 12 colonnes,
    hauteur de 1 à 8 rangées) ; aperçu fidèle avec les vraies données pendant l'édition ;
  - **graphique du temps de réponse** par bloc, proposé seulement quand la sonde mesure une
    latence sur la période (moyenne, maximum, infobulle par tranche) ;
  - **largeur de la page** : normale, large ou toute la largeur ; sur mobile, les blocs
    s'empilent en pleine largeur.
- Les latences détaillées ne sont publiées que pour les blocs dont le graphique est affiché.
- Sauvegarde / import : la disposition des pages de statut est incluse.

## 0.12.4 — 3 décembre 2026
- **Couleurs des groupes** : palette de 24 couleurs (au lieu de 8) et sélecteur de couleur libre ;
  les couleurs déjà prises sont marquées d'un point (le survol indique par quels groupes). Un nouveau
  groupe reçoit par défaut une couleur encore inutilisée, sinon la moins utilisée.

## 0.12.3 — 3 décembre 2026
- L'interface réseau est surveillée toutes les 5 s : en cas de bascule (Ethernet <-> Wi-Fi, nouvelle
  IP), le moteur ARP est relancé aussitôt sur la bonne interface au lieu d'attendre le scan suivant
  (jusqu'à 2 min). Le changement est signalé dans le journal.

## 0.12.2 — 3 décembre 2026
Durcissement suite aux tests de sécurité de la connexion :
- **CSP** : plus aucun script écrit dans les pages (thème et page de statut déplacés dans des
  fichiers) ; `'unsafe-inline'` retiré de `script-src`. `'unsafe-eval'` reste nécessaire tant que
  Vue compile les modèles dans le navigateur (pas d'étape de construction).
- **MFA imposée par défaut** aux administrateurs et opérateurs sur les nouvelles installations
  (réglage existant conservé sur une installation en place).
- `GET /api/system` (interfaces réseau, état du scan) réservé aux administrateurs.
- La **version** n'est plus communiquée avant la connexion.
- **Cookie de session** `SameSite=Strict` ; marqué `Secure` en HTTPS direct, derrière un proxy de
  confiance (`WAKEMYLAN_TRUSTED_PROXIES`, en-tête `X-Forwarded-Proto`) ou quand la requête arrive
  par l'adresse publique `https://` configurée.
- **Écritures sur l'API en JSON uniquement** : un autre type de contenu est refusé d'emblée (415) ;
  le lien Push HTTP accepte toujours n'importe quel corps.

## 0.12.1 — 3 décembre 2026
- **Correctif important : moniteurs bloqués hors ligne après une coupure réseau** quand l'adresse
  MAC du Pi change sans que son IP change (agrégation de liens Ethernet + Wi-Fi en mode
  « active-backup », changement de carte…). Le moteur ARP continuait d'émettre avec l'ancienne
  MAC et empoisonnait le cache ARP de la box et des machines : leurs réponses partaient vers la
  carte inactive. La MAC est désormais relue avant chaque émission (au plus une fois par seconde)
  et un changement est signalé dans le journal.
- Délai d'attente par défaut d'un nouveau moniteur : **30 s** (au lieu de 2 s) ; maximum porté à
  120 s.

## 0.12.0 — 2 décembre 2026
- **Nouvelles sondes – bases de données** : MariaDB / MySQL, PostgreSQL, SQL Server, MongoDB, Redis.
  Sans identifiant, WakeMyLAN vérifie la poignée de main du protocole (le bon service répond, avec
  sa version quand elle est annoncée) ; avec un identifiant, il se connecte et exécute une requête
  (`SELECT 1` par défaut, ou celle indiquée ; commande `ping` pour MongoDB, `AUTH` + `PING` pour
  Redis). TLS en option.
- **Nouvelles sondes – services** : SMTP, IMAP, POP3 (aucune sécurité, STARTTLS ou SSL/TLS, port
  usuel proposé automatiquement, connexion en option), MQTT (connexion au broker, identifiants et
  TLS en option), NTP (strate et décalage d'horloge, seuil de décalage réglable).
- Les mots de passe des sondes ne sont jamais renvoyés au navigateur (champ laissé vide = mot de
  passe conservé) ni inclus dans un export sans secrets ; un import les conserve.
- **« Webhook » devient « Push HTTP »**.
- **Menu du type de sonde organisé en sections** : Réseau, Web et DNS, Bases de données,
  Messagerie et services, Passif et regroupement.
- Home Assistant : nom de modèle des nouvelles sondes. Nouvelles dépendances : PyMySQL,
  python-tds, pymongo, pg8000 (pilotes en Python pur ou avec paquets prêts pour ARM).
- Outil `tools/check_templates.py` : détecte dans les modèles Vue les apostrophes mal échappées
  (qui empêchent l'affichage d'une page).

## 0.11.0 — 2 décembre 2026
- **Journal en temps réel** (menu « Journal », administrateurs) : requêtes HTTP (méthode, chemin,
  code, durée, client, utilisateur), journaux de l'application et **audit** (connexions, échecs,
  codes MFA, comptes, mots de passe, paramètres modifiés, sauvegardes). Filtres par source, niveau
  et famille de codes HTTP, recherche, pause, téléchargement ; raccourcis clavier (Espace, /, 1-3,
  E, W, A). Les jetons secrets des liens (webhooks, pages de statut) sont toujours masqués.
- **Syslog / SIEM** (Paramètres) : UDP, TCP ou TLS ; formats RFC 5424 (données structurées),
  RFC 3164 ou JSON ; catégorie, niveau minimal, requêtes HTTP en option ; envoi en tâche de fond
  avec file d'attente et reconnexion ; message de test.
- **Moniteur Webhook (battement de cœur)** : la machine surveillée appelle un lien secret
  (`/api/push/<jeton>`, GET ou POST, `?status=down&msg=…&ping=…` en option) ; sans appel pendant le
  délai choisi, elle passe hors ligne (avec nouveaux essais, notifications et watchdog WoL). La fiche
  donne les commandes prêtes à copier : curl + cron (Linux / macOS), PowerShell + tâche planifiée
  (Windows). Lien régénérable ; jeton masqué pour les comptes « lecteur » ; un appel toutes les 2 s
  au plus.
- **Schéma réseau** (Carte du réseau → Schéma) : diagramme SVG de la topologie avec pictogramme par
  type d'appareil (deviné ou choisi : box, switch, borne Wi-Fi, serveur, NAS, PC, téléphone, TV,
  imprimante, caméra, objet connecté…), liens avec port / SSID, appareils hors ligne en pointillé ;
  tracé « en peigne » qui ne traverse jamais un appareil ; zoom, déplacement, nœuds repositionnables
  à la souris (positions enregistrées), disposition automatique, export SVG et PNG.
- Type d'appareil réglable aussi depuis la fiche de l'appareil.

## 0.10.0 — 2 décembre 2026
- **Home Assistant** par MQTT avec auto-découverte (Paramètres → Home Assistant) : appareil
  « WakeMyLAN » (appareils en ligne, non reconnus, moniteurs hors ligne, bouton « Scanner le
  réseau ») ; un appareil par moniteur (connectivité, état en ligne / partiel / en défaut, temps de
  réponse, bouton « Réveiller ») ; machines exposées au choix (favoris, connues, toutes) avec
  présence et bouton « Réveiller », rattachées par leur MAC. Disponibilité (entités indisponibles
  si WakeMyLAN s'arrête), reconnexion automatique, entités retirées quand elles disparaissent ou
  quand l'intégration est désactivée ; TLS facultatif ; test de connexion.
- **Docker** : `Dockerfile`, `docker-compose.yml` (réseau hôte, seule capacité NET_RAW, système de
  fichiers en lecture seule), image amd64 + arm64 construite et publiée sur ghcr.io par
  GitHub Actions (`.github/workflows/docker.yml`) ; base des fabricants livrée dans l'image.
- Dépôt : `README.md`, `.gitignore` (les données — base, secrets, sauvegardes — ne sont jamais
  versionnées) ; exemples de saisie neutres (plus d'adresses ni de noms du réseau local).

## 0.9.0 — 1er décembre 2026 (relecture sécurité et fiabilité)
Sécurité
- Anti force brute : 5 échecs de connexion (ou de code MFA) en 15 min pour une même adresse IP
  ou un même identifiant → blocage 5 min (HTTP 429).
- Temps de réponse identique pour un identifiant existant ou non (pas de découverte de comptes).
- Protection CSRF : toute écriture sur l'API doit venir d'une page de l'application (en-tête Origin,
  compatible reverse proxy via X-Forwarded-Host) ; même contrôle pour le flux temps réel (WebSocket).
- En-têtes de sécurité : Content-Security-Policy, X-Frame-Options (anti-clickjacking),
  X-Content-Type-Options, Referrer-Policy, Permissions-Policy ; réponses de l'API non mises en cache.
- Changer son mot de passe ferme ses autres sessions ; 8 caractères minimum aussi pour les comptes
  créés par un administrateur.
- Création du premier compte protégée contre deux demandes simultanées.
- Page de statut publique : lien régénéré invalide immédiatement, jetons anormaux rejetés.
- Événements temps réel des groupes filtrés selon le périmètre de l'utilisateur.
- Garde-fou sur les noms de tables / colonnes dans les requêtes SQL construites par le code.
- Dossier `data/` en 700 et bases en 600 ; service systemd durci (exposition 6,1 → 3,5 selon
  `systemd-analyze security`), avec retour automatique à la configuration précédente si le service
  ne démarre pas.
Fiabilité et performances
- Hachage des mots de passe (scrypt) hors de la boucle principale : une connexion ne fige plus les
  moniteurs ni le temps réel.
- Diffusion temps réel en parallèle : un navigateur lent ne retarde plus les autres ni les moniteurs.
- Moniteurs HTTP : au plus 1 Mo lu pour chercher le mot-clé (une très grosse page ne peut plus
  saturer la mémoire).
- Graphique d'un moniteur sur une longue période : agrégé côté serveur (≤ 1 500 points au lieu de
  ~43 000 sur 30 jours), les pannes restent visibles.
- Page de statut publique mise en cache 30 s ; index pour accélérer la purge de l'historique.

## 0.8.2 — 1er décembre 2026
- Identifiants techniques renommés : service systemd `wakemylan`, dossier `~/wakemylan`,
  base `data/wakemylan.db` (renommée automatiquement au premier démarrage, avec ses fichiers
  WAL/SHM), variables d'environnement `WAKEMYLAN_*` (les anciennes `WOLW_*` restent acceptées).
- `deploy/install.sh` installe le service `wakemylan` et ne retire l'ancien service `wol-watchdog`
  qu'une fois le nouveau démarré.
- Migration : `bash tools/migrate-to-wakemylan.sh --dry-run` (simulation) puis sans option.
  Un lien `~/wol-watchdog` est laissé vers le nouveau dossier ; en cas d'échec, l'ancien service
  est relancé automatiquement.
- Inchangés (pour ne pas déconnecter les utilisateurs ni couper les séries InfluxDB) :
  cookie de session et préfixe InfluxDB `wolw`.

## 0.8.1 — 1er décembre 2026
- Nom définitif : **WakeMyLAN** (remplace NEXORA) partout où le nom est visible ; exports
  `wakemylan-config-*.json` et `wakemylan-*.db`, User-Agent `WakeMyLAN/1.0`.
- Les sauvegardes faites sous les noms NEXORA et WoL Watchdog restent importables ; les anciennes
  copies quotidiennes sont prises en compte dans la rotation.

## 0.8.0 — 1er décembre 2026
- L'application s'appelle désormais **NEXORA** : interface, titres, notifications, libellé dans
  l'application d'authentification (nouvelles inscriptions MFA), exports (`nexora-config-*.json`,
  `nexora-*.db`), User-Agent des moniteurs HTTP et journaux.
- Inchangé pour ne rien casser : service systemd `wol-watchdog`, dossier d'installation, fichier
  `data/wol-watchdog.db`, cookie de session, préfixe InfluxDB `wolw`. Les sauvegardes faites avant
  le changement de nom restent importables, et les anciennes copies quotidiennes sont toujours
  prises en compte dans la rotation.

## 0.7.0 — 1er décembre 2026
- Interface disponible en **français, anglais, allemand, italien et espagnol**. Langue choisie par
  utilisateur (Paramètres → Langue, sélecteur sur l'écran de connexion) ; par défaut, celle du
  navigateur. Dates et heures au format de la langue.
- Tout est traduit : interface, messages des moniteurs (« Port 22 ouvert »…), erreurs du serveur,
  événements, maintenances, page de statut publique (dans la langue du visiteur) et notifications
  ntfy / Pushover (langue réglable dans Paramètres → Interface).
- Fonctionnement : le français reste la langue source ; `tools/i18n/translations.tsv` contient
  les traductions (une ligne par texte, {0}, {1}… pour les parties variables).
  Après avoir ajouté ou modifié un texte : `python tools/i18n_extract.py && python tools/i18n_build.py -v`
  liste les textes sans traduction.

## 0.6.0 — 1er décembre 2026
- Vérification en deux étapes (MFA) par code TOTP (RFC 6238) : Google Authenticator, Aegis,
  2FAS, FreeOTP, Bitwarden… Activation par QR code (ou clé à saisir), 10 codes de secours à usage
  unique (téléchargeables), régénération, changement de téléphone, désactivation (mot de passe + code).
- Connexion en deux temps : mot de passe puis code (5 essais, 5 minutes) ; code de secours accepté ;
  un code déjà utilisé est refusé (anti-rejeu).
- MFA obligatoire par rôle (Paramètres → Sécurité) : les comptes concernés doivent la configurer à
  leur connexion avant d'accéder à quoi que ce soit.
- Administration : colonne MFA dans Utilisateurs et réinitialisation pour un téléphone perdu
  (ferme aussi les sessions du compte).

## 0.5.0 — 1er décembre 2026
- Groupes : importance de chaque membre — **obligatoire** (hors ligne = groupe en défaut)
  ou **facultatif** (compté dans des seuils).
- Seuils sur les membres facultatifs en ligne : « en ligne si au moins N répondent » et
  « en défaut si moins de M répondent » (ou jamais) ; entre les deux, le groupe est **partiel**.
  Exemples : un serveur obligatoire + 5 capteurs facultatifs ; 5 sites web facultatifs pour
  surveiller l'accès Internet (en ligne si au moins 3, en défaut si aucun).
- Nouveau statut « Partiel » (jaune) : compté comme disponible, notifications dédiées
  (« ne fonctionne que partiellement », « partiellement rétabli », « rétabli »),
  affiché sur la page de statut publique et exporté vers InfluxDB (`monitors_partial`).
- Formulaire de groupe : importance par membre et aperçu de l'état du groupe pour chaque
  nombre de facultatifs en ligne. Remplace la règle « tous / au moins N » de la 0.4.0
  (convertie automatiquement).

## 0.4.0 — 1er décembre 2026
- Groupes de moniteurs (services) : nouveau type « Groupe (service) » dont l'état dépend de ses
  membres selon une règle — « tous les membres en ligne » ou « au moins N membres en ligne »
  (serveurs redondants). Règle respectée avec un membre tombé : en ligne, mention « dégradé ».
  Membres en maintenance ou en pause ignorés ; groupe entièrement en maintenance = maintenance.
- État du groupe recalculé dès qu'un membre change d'état ; historique, disponibilité,
  notifications, maintenances, page de statut et InfluxDB comme pour tout moniteur.
- Groupes imbriqués possibles (sans boucle) ; liste des moniteurs affichée en arbre repliable ;
  fiche d'un groupe avec l'état de ses membres ; export / import de l'appartenance aux groupes.

## 0.3.1 — 1er décembre 2026
- Carte du réseau : un appareil déjà placé peut être rebranché ailleurs ou détaché (bouton ✎).
- Glisser-déposer à la souris : déplacer un appareil (et ses descendants) dans l'arbre, depuis
  « Non placés » vers l'appareil auquel il est relié, ou vers « Non placés » pour le détacher.
  Les dépôts impossibles (sur lui-même ou un descendant) ne sont pas proposés.

## 0.3.0 — 1er décembre 2026 (étape 3)
- Maintenances planifiées (ponctuelles, chaque jour, certains jours ; peuvent passer minuit) :
  pas de vérification, d'alerte ni de réveil WoL pendant la fenêtre. Nouveau statut « maintenance »
  (bleu), exclu du calcul de disponibilité.
- Pages de statut publiques accessibles sans compte par lien secret (régénérable) : état global,
  maintenances en cours / à venir, historique de disponibilité sur 90 jours (agrégats journaliers
  conservés au-delà de la rétention des pulsations). Aucune IP ni URL exposée.
- Sauvegarde : export / import de la configuration en JSON (secrets en option, import par fusion
  sans suppression), téléchargement de la base complète, copie quotidienne automatique
  (`data/backups/`, nombre de copies réglable).
- Carte du réseau : topologie « branché sur » (box, switch, borne Wi-Fi) avec port / SSID,
  placement rapide des appareils non placés, vue par groupe.
- Versionnement : `CHANGELOG.md`, version affichée dans l'interface ; les fichiers JS/CSS sont
  revalidés par le navigateur à chaque chargement (pas de vieux code après une mise à jour).

## 0.2.0 — 1er décembre 2026 (étape 2)
- Moniteurs HTTP(S) (codes attendus, mot-clé présent/absent, TLS auto-signé, redirections),
  port TCP et DNS (A, AAAA, CNAME, MX, TXT, NS, PTR, SRV, SOA ; serveur au choix ; réponse attendue).
- Notifications ntfy et Pushover : chute / retour d'un moniteur (avec durée d'interruption),
  réveil WoL du watchdog et échec du réveil, nouveaux appareils (regroupés) ; bouton de test ;
  secrets jamais renvoyés au navigateur ; lien cliquable via « Adresse publique de l'interface ».
- Appareils à plusieurs IP pour une même MAC : historique des IP, IP principale stable,
  fin des faux « changements d'adresse IP ».
- Rôles (administrateur, opérateur, lecteur) et périmètre par groupes de machines.
- Groupes de machines, réveil d'un groupe entier.
- Export des métriques vers InfluxDB 1.x / 2.x / 3.x.
- Correctifs : pré-remplissage du formulaire de moniteur depuis un appareil,
  icônes SVG (⏻ et 🔔 absents de certaines polices).

## 0.1.0 — 1er décembre 2026 (étape 1)
- Découverte du réseau en temps réel : scan ARP actif + écoute passive, fabricant (OUI IEEE),
  nom d'hôte (DNS inverse), MAC aléatoires, historique des événements.
- Moniteurs ping et présence ARP, disponibilité 24 h / 7 j / 30 j, graphique de latence.
- Watchdog Wake-on-LAN : réveil après N échecs, délai entre réveils, tentatives max,
  plage horaire, vérification du réveil. Réveil manuel et journal.
- Interface web Vue 3 (sans compilation) temps réel, thème clair/sombre, mobile.
- Service systemd avec la seule capacité CAP_NET_RAW, script d'installation.
