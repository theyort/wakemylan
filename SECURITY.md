# Politique de sécurité

*English: please report vulnerabilities privately through
[GitHub's private reporting form](https://github.com/theyort/wakemylan/security/advisories/new), not in a
public issue. Reports in English or French are welcome.*

## Signaler une faille

**N'ouvrez pas d'*issue* publique pour une faille.** Utilisez le formulaire privé de GitHub :
[signaler une vulnérabilité](https://github.com/theyort/wakemylan/security/advisories/new) (onglet
**Security** du dépôt, puis **Report a vulnerability**).

Indiquez si possible :

- la version de WakeMyLAN et le mode d'installation (Docker ou systemd) ;
- les étapes pour reproduire le problème, et le rôle du compte utilisé (aucun, lecteur, opérateur,
  administrateur) ;
- ce qu'un attaquant pourrait en faire.

Retirez de vos journaux et captures d'écran les mots de passe, jetons, liens secrets et adresses de votre
réseau. Ne testez que sur vos propres installations.

WakeMyLAN est un projet personnel, maintenu sur du temps libre : aucun délai de réponse n'est garanti et il
n'y a pas de prime. Merci de laisser le temps de publier une correction avant de rendre la faille publique.

## Versions suivies

Seule la **dernière version publiée** reçoit les corrections de sécurité. Les corrections sont signalées
dans [CHANGELOG.md](CHANGELOG.md).

## Conseils de déploiement

- **Créez le compte administrateur dès le premier démarrage** : tant qu'il n'existe pas, toute personne
  qui ouvre l'interface peut le créer.
- **Gardez WakeMyLAN sur votre réseau local**, ou passez par un VPN. Pour l'exposer sur Internet, suivez les
  consignes de la section [Configuration](README.fr.md#configuration) : HTTPS, adresse publique et MFA.
- **Protégez le dossier `data/` et ses sauvegardes.** Les mots de passe des comptes y sont hachés (scrypt),
  mais les secrets des services reliés (MQTT, InfluxDB, partage réseau, bases de données surveillées,
  notifications) y sont enregistrés **en clair**, car l'application doit pouvoir les utiliser.
- **Un export de configuration « avec secrets »** contient lui aussi ces informations : ne le partagez pas.
- **Les liens des pages de statut et des moniteurs Push** donnent accès sans compte à qui les connaît :
  traitez-les comme des mots de passe.
- **Donnez à chacun le rôle le plus limité possible**, et utilisez pour les bases de données surveillées un
  compte dédié, sans droit d'écriture.
