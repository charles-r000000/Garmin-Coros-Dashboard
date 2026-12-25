# Garmin Dashboard (Android)

Application personnelle qui affiche les statistiques Garmin Connect : tableau de bord, forme, récap, records, entraînements, sommeil et notifications.

**Projet non officiel, sans lien avec Garmin.** Il utilise la bibliothèque non officielle `garminconnect` (licence jointe), qui peut cesser de fonctionner.

## Compiler
Onglet **Actions** > **APK** > télécharger `GarminDashboard-apk`.

## Organisation
| Fichier (dans `app/src/main`) | Rôle |
|---|---|
| `assets/index.html` | interface |
| `python/bridge.py` | lien Android et Python |
| `python/app.py`, `garmin_core.py` | données et calculs |
| `java/.../MainActivity.java` | écran |
| `java/.../CheckJob.java`, `Notifier.java` | arrière-plan et notifications |

## Vie privée
Le mot de passe n'est pas enregistré. Les jetons et les données restent sur le téléphone. Ne jamais les ajouter au dépôt.
