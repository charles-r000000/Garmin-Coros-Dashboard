# Garmin Dashboard et Coros Dashboard (Android)

Deux applications personnelles dans un seul dépôt : **Garmin Dashboard** pour Garmin Connect et **Coros Dashboard** pour COROS.

## Garmin Dashboard
Application personnelle qui affiche les statistiques Garmin Connect : tableau de bord, forme, récap, records, entraînements, prévisions de course, sommeil et notifications.

**Projet non officiel, sans lien avec Garmin.** Il utilise l'API officielle Garmin Connect Personal API, avec une clé personnelle gratuite créée sur Garmin Connect Web (Paramètres > Personal API Key). La lecture est seule : aucune donnée n'est modifiée dans le compte Garmin. Certaines données de l'appli Garmin Connect ne sont pas fournies par cette API (liste des entraînements, prédictions de course, tracé GPS).

## Coros Dashboard
Application personnelle qui affiche les statistiques COROS : tableau de bord, récap, records, entraînements, prévisions de course (5 km, 10 km, semi-marathon, marathon), VO₂max, santé et sommeil.

**Projet non officiel, sans lien avec COROS.** Elle utilise l'accès officiel COROS (serveur MCP) avec une connexion OAuth faite dans l'application. La lecture est seule : aucune donnée n'est modifiée dans le compte COROS.

## Télécharger les APK
La dernière version de chaque application est dans la release **Dernière version APK** (onglet **Releases**), sans compte GitHub :
<https://github.com/charles-r000000/Garmin-Coros-Dashboard/releases/latest>

| Application | Fichier |
|---|---|
| Garmin Dashboard | `GarminDashboard.apk` |
| Coros Dashboard | `CorosDashboard.apk` |

Chaque version garde aussi sa propre release (par exemple `v1.14-c1.10`).

## Site web
Présentation des deux apps et téléchargement des APK : <https://charles-r000000.github.io/Garmin-Coros-Dashboard/>
Le site est dans le dossier `site/` et se publie sur GitHub Pages à chaque mise à jour de `main`.

## Compiler
Chaque mise à jour de `main` compile les deux applications et met à jour la release. Onglet **Actions** > **APK** > artefacts :

| Application | Artefact |
|---|---|
| Garmin Dashboard | `GarminDashboard-apk` |
| Coros Dashboard | `CorosDashboard-apk` |

## Organisation
### Garmin (`app/src/main`)
| Fichier | Rôle |
|---|---|
| `assets/index.html` | interface |
| `python/bridge.py` | lien Android et Python |
| `python/app.py`, `garmin_core.py` | données et calculs |
| `java/.../MainActivity.java` | écran |
| `java/.../CheckJob.java`, `Notifier.java` | arrière-plan et notifications |

### Coros (`coros/src/main`)
| Fichier | Rôle |
|---|---|
| `assets/index.html` | interface (animation du logo, onglet Prévision) |
| `python/coros.py` | connexion OAuth, lecture des données COROS (MCP) et prévisions |
| `java/.../MainActivity.java` | écran et page de connexion COROS |

## Vie privée
La clé API Garmin et les jetons sont gardés dans l'espace privé de l'application, sur le téléphone. Ne jamais les ajouter au dépôt.

Pour COROS, la session (jetons OAuth) est gardée dans `coros_session.json`, dans l'espace privé de l'application. La position GPS et le numéro de série ne sont pas affichés.
