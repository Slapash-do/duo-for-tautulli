<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-fond-sombre.svg">
    <img src="docs/logo-fond-clair.svg" alt="Duo for Tautulli" width="420">
  </picture>
</p>

<p align="center">
  <a href="README.md">English</a> · <b>Français</b>
</p>

# Duo for Tautulli

Un seul tableau de bord pour deux serveurs Plex suivis chacun par leur propre Tautulli. Duo ne fait que lire leur API : les deux Tautulli continuent de fonctionner exactement comme avant.

> Duo for Tautulli est un **projet indépendant, sans lien avec l'équipe de Tautulli**.

<p align="center">
  <img src="docs/demo.gif" alt="Démonstration de Duo for Tautulli" width="800">
</p>

## Pourquoi

Avec Plex à deux endroits (par exemple un NAS à la maison et une seedbox), on se retrouve avec deux Tautulli et tout en double : deux pages « en cours », deux historiques, deux jeux de statistiques. Duo les réunit dans une seule page, avec un badge qui indique de quel serveur vient chaque élément.

**Tautulli reste en place.** Duo fonctionne par-dessus les deux Tautulli que vous avez déjà : rien à remplacer ni à migrer, et des années d'historique des deux serveurs s'affichent ensemble tout de suite. Vos deux Tautulli continuent de fonctionner exactement comme avant (notifications, newsletters, intégrations comme Home Assistant), et Duo ajoute un seul petit conteneur, sans base de données à faire tourner.

Vous voulez remplacer complètement Tautulli, ou vous utilisez Jellyfin, Emby ou plus de deux serveurs ? [Tracearr](https://github.com/connorgallopo/tracearr) et les outils du même genre sont de très bonnes alternatives tout-en-un, et ils savent importer votre historique Tautulli.

## Ce que fait Duo

- **En cours** : les lectures des deux serveurs, avec le détail du transcodage (vidéo, audio, conteneur), la position, l'heure de fin, la bande passante locale et extérieure, et une alerte en cas de transcodage 4K.
- **Récemment ajoutés** : les deux serveurs dans une seule grille, filtrable par serveur et par type, épisodes regroupés par série.
- **Bibliothèques** : comptes et taille de chaque bibliothèque, titres déjà vus (par qui, quand) et jamais regardés. L'inventaire se met à jour tout seul toutes les 6 heures.
- **Historique** : fusionné et regroupé par jour, avec recherche, filtres, pagination et détail technique de chaque lecture.
- **Statistiques** : temps de visionnage par jour et par utilisateur, classements (films, séries, utilisateurs, plateformes) par durée ou par nombre de lectures, pic de lectures simultanées, répartition entre les deux serveurs.
- **Notifications** : une notification pour chaque film ou épisode ajouté, sur le serveur de votre choix ou sur les deux, via [ntfy](https://ntfy.sh) (gratuit) ou Pushover, en français ou en anglais.
- **Français / anglais** : bouton 🌐 en haut de la page. La langue du navigateur est choisie par défaut, puis le choix est mémorisé.
- **Thème clair / sombre**, et une mise en page adaptée au téléphone.

| En cours | Récemment ajoutés |
|---|---|
| ![En cours](docs/screenshots/now-playing-fr.png) | ![Récemment ajoutés](docs/screenshots/recently-added-fr.png) |
| **Historique** | **Statistiques** |
| ![Historique](docs/screenshots/history-fr.png) | ![Statistiques](docs/screenshots/statistics-fr.png) |

<p align="center">
  <img src="docs/screenshots/iphone-fr.png" alt="Duo for Tautulli sur iPhone" width="600">
</p>

<sub>Captures faites avec des données de démonstration : utilisateurs inventés et films du domaine public.</sub>

## Prérequis

- Deux Tautulli (version récente), joignables depuis la machine qui fait tourner Duo.
- La clé API de chacun : Tautulli > Settings > Web Interface > API.
- Docker (par exemple Container Manager sur un NAS Synology).

## Installation (Docker)

1. Téléchargez [`duo-for-tautulli.zip`](https://github.com/Slapash-do/duo-for-tautulli/releases/latest/download/duo-for-tautulli.zip) (dernière version) et décompressez-le sur la machine qui fera tourner Duo, par exemple dans le dossier `docker` d'un NAS Synology.
2. Lancez-le avec le `docker-compose.yml` fourni :

   ```
   docker compose up -d --build
   ```

   Sur un Synology : Container Manager > Projet > Créer, choisissez le dossier et gardez le `docker-compose.yml` existant.
3. Ouvrez `http://ADRESSE-DE-LA-MACHINE:8585`. L'onglet **Réglages** s'ouvre au premier lancement.

Tout se règle dans la page : adresse et clé API de chaque Tautulli, noms affichés, notifications et mot de passe. Les réglages sont enregistrés dans `data/config.json`, lisible seulement par le conteneur.

### Mise à jour

Téléchargez le dernier [`duo-for-tautulli.zip`](https://github.com/Slapash-do/duo-for-tautulli/releases/latest/download/duo-for-tautulli.zip), remplacez le dossier `app`, le `Dockerfile` et le `requirements.txt` par les nouveaux, gardez `data` (vos réglages), puis reconstruisez :

```
docker compose up -d --build
```

Le numéro de version est affiché en bas de l'onglet Réglages. Voir [CHANGELOG.fr.md](CHANGELOG.fr.md).

## Notifications

1. Installez l'app gratuite **ntfy** sur votre téléphone, touchez « + » et abonnez-vous à un sujet au nom long et unique (la page Réglages peut en générer un).
2. Dans les Réglages de Duo, saisissez le même sujet et cochez le ou les serveurs à surveiller : seedbox, NAS ou les deux.
3. Enregistrez, puis cliquez sur **Tester** à côté de « Notifications » en haut de la page. Sujet vide = aucune notification envoyée par Duo.

Pushover fonctionne aussi : remplissez plutôt le token de l'application et la clé utilisateur.

## Home Assistant

Duo peut fournir les affiches à une carte Home Assistant. Cochez **Affiches lisibles sans mot de passe** dans les Réglages : seules les images d'affiches deviennent publiques, tout le reste reste protégé par le mot de passe. Cette option est désactivée par défaut.

## Sécurité

- Mettez un mot de passe dans les Réglages. Sans lui, n'importe qui sur votre réseau peut ouvrir Duo.
- N'exposez pas le port 8585 sur Internet. Pour un accès à distance, passez par un VPN.
- Seules la page de santé et les icônes sont publiques. Les clés API ne sont jamais renvoyées à la page, et une clé n'est envoyée qu'à l'adresse pour laquelle elle a été saisie.
- Une page web étrangère ne peut pas modifier vos réglages.
- Ne partagez jamais le dossier `data` ni d'anciens journaux du conteneur : ils peuvent contenir vos clés API.

## Licence

[MIT](LICENSE)

Tautulli et Plex sont des marques de leurs propriétaires respectifs. Duo for Tautulli utilise leurs API publiques et n'est pas approuvé par eux.
