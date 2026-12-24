# Module 3 — prévisions (fichiers WRF / NetCDF)

Lecture des fichiers de sortie du modèle **WRF** (Weather Research and Forecasting) fournis par
l'ANAM, et extraction d'un résumé journalier (température, précipitations, vent, humidité) pour
chaque zone (commune/région). Contrairement au Module 1, ce module ne fait aucun appel réseau :
lecture locale d'un fichier NetCDF, intégrée au backend via `backend/app/module3_bridge.py` (même
principe que `module1_bridge.py`).

## Ce qu'on a reçu

Trois fichiers (23, 24, 25 mai 2022), nommés `wrfout_d02_<AAAA-MM-JJ>_<HH:MM:SS>` — la convention
de nommage standard de WRF. Chacun :

- couvre **24 échéances horaires** (une journée complète) ;
- une grille de **400 × 300 points à 3 km de résolution** (domaine imbriqué `d02`), centrée sur
  12,68° N / -1,64° O (région de Ouagadougou, Burkina Faso). Vérifié sur les données : la grille
  va de 8,10°N à 17,18°N et de -7,85° à 4,58° — **tout le Burkina Faso**, avec de la marge dans
  les pays voisins (Mali, Niger, Bénin, Togo, Côte d'Ivoire) ;
- **242 variables** au total. Celles utilisées pour le résumé journalier par point :
  `T2` (température à 2 m), `Q2` (humidité spécifique à 2 m), `PSFC` (pression de surface),
  `U10`/`V10` (vent à 10 m), `RAINC`+`RAINNC` (précipitations cumulées depuis le début de la
  simulation — la pluie du jour est la différence entre la dernière et la première échéance du
  fichier) ;
- ~5 Go chacun. L'équipe en a reçu une trentaine au total (tous les fichiers n'ont pas pu être
  transférés en une fois, faute d'espace disque) — un répertoire `wrf_incoming/` à la racine du
  dépôt (jamais versionné, voir `.gitignore`) reçoit ceux à traiter.

## ⚠️ Piège Windows : les ':' dans le nom de fichier

La convention WRF met des `:` dans le nom (`..._01:00:00`). **Windows (NTFS/Win32) refuse ce
caractère**, à la création comme à l'ouverture d'un fichier — ce n'est pas propre à une clé USB :
même constat sur le disque système. Un fichier déposé par un outil Linux (ex. `ntfs-3g`) peut
exister sur le disque avec ces `:` et rester *listable*, mais aucune API Windows normale
(Python, PowerShell, `cmd`, `robocopy`...) ne peut l'ouvrir ; seul un outil lisant le volume en
brut (ex. `7z l/x \\.\<lettre>:`) y parvient.

**Avant de placer un fichier wrfout dans `wrf_incoming_dir` sur un serveur Windows**, renommez-le
en remplaçant les `:` par des `-` (ex. `wrfout_d02_2022-05-23_01-00-00`). Un serveur Linux n'a pas
cette contrainte (ext4 et la plupart des systèmes de fichiers Linux acceptent les `:`).

`sanitize_incoming.ps1` automatise cette étape pour un support externe (clé USB, disque...) dont
les fichiers ont encore leur nom d'origine : il lit le volume en brut via 7-Zip (nécessaire tant
que les `:` y sont, Windows ne peut même pas les copier normalement) et les recopie dans
`wrf_incoming_dir` avec un nom sans `:`.

```powershell
.\module3\sanitize_incoming.ps1 -Volume D: -Destination .\wrf_incoming
```

## `wrf_reader.py`

Fonctions pures (pas de base de données, pas d'API) :

- `open_wrf(path)` — ouvre le fichier (import de `netCDF4` différé : pas besoin de l'installer
  si le Module 3 n'est pas utilisé).
- `run_date(ds)` — jour couvert (lu dans la variable `Times`, pas dans le nom du fichier).
- `daily_summary_at_point(ds, lat, lon)` — résumé journalier au point de grille le plus proche
  de `(lat, lon)` : min/max/moyenne de température, pluie du jour, vent moyen/max, humidité
  relative moyenne. La distance réelle au point de grille utilisé (`distance_km`) est renvoyée :
  une valeur élevée signale un point hors du domaine couvert par le fichier (grille à 3 km :
  `backend` ignore une zone au-delà de `wrf_max_distance_km`, 15 km par défaut).
- `daily_summaries(path, points)` — plusieurs points en un seul passage sur le fichier
  (`{clé: (lat, lon)}` -> `{clé: résumé}`), résumé CORE + EXTENDED (voir "Les variables" plus bas).
- `list_variables()` — catalogue des 242 variables (lu depuis `wrf_variables.json`, figé : ne lit
  aucun fichier wrfout).
- `raw_variable_at_point(ds, lat, lon, variable, level=None)` / `raw_variables_at_point(path, lat,
  lon, variables, level=None)` — valeurs horaires BRUTES de n'importe quelle variable du catalogue
  à un point (pas un résumé pré-calculé) ; `level` est obligatoire pour une variable à 4 dimensions
  (profil vertical `bottom_top`, niveau de sol `soil_layers_stag`).

L'humidité relative est calculée à partir de `T2`/`Q2`/`PSFC` par la formule de Magnus (approche
standard en post-traitement WRF, ex. NCL/wrf-python) — WRF ne fournit pas directement l'humidité
relative à 2 m dans cette sortie.

## Intégration backend

- `backend/app/module3_bridge.py` — pont (ajoute ce dossier à `sys.path`, pattern identique à
  `module1_bridge.py`).
- `backend/app/forecast_jobs.py` — tâche de fond : ouvre un fichier, extrait le résumé pour
  chaque zone qui a des coordonnées, enregistre les résultats.
- `backend/app/routers/forecasts.py` — API : `GET /forecasts/incoming` (fichiers en attente),
  `POST /forecasts/ingest` (lance l'extraction), `GET /forecasts/runs[/{id}]` (suivi),
  `GET /forecasts` (résultats par zone, public), `GET /forecasts/variables` (catalogue),
  `GET /forecasts/raw` (valeurs brutes à la demande).
- Modèles `ForecastRun` (une ingestion = un fichier) et `ZoneForecast` (un résumé = une zone pour
  un jour donné, avec sa colonne `extended`) dans `backend/app/models_content.py`.

## Les 351 communes

`backend/app/data/burkina_communes.json` liste les **351 communes officielles** du Burkina Faso
(nom, région, province, coordonnées) — source : OCHA/Institut Géographique du Burkina
(data.humdata.org, limites administratives, admin niveau 3, valide au 01/08/2025), pas des
approximations. `seed.py` crée une `Zone` (kind=commune) pour chacune au premier démarrage ; les
5 communes pilotes d'origine (Kaya, Ziniaré, Zitenga, Absouya, Korsimoro) gardent `is_pilot=true`
et leur orthographe déjà utilisée ailleurs dans l'app (la source officielle écrit "Ambsouya").

Vérifié : les 351 sont toutes à moins de 2,4 km de leur point de grille le plus proche dans le
fichier WRF — confirme que le domaine couvre bien tout le pays (cf. plus haut).

Une fois un fichier ingéré, `GET /forecasts` peut renvoyer les résultats de trois façons
(combinables avec `forecast_date`) :
- sans filtre -> toutes les communes qui ont une prévision enregistrée ;
- `?pilot_only=true` -> seulement les 5 communes pilotes ;
- `?zone_id=<id>` ou `?zone_name=Kaya` -> une seule commune. `zone_id` est l'identifiant interne
  (obtenu via `GET /zones`) ; `zone_name` est une alternative pratique quand on connaît juste le
  nom (exact, insensible à la casse) et pas l'identifiant.

## Les variables : trois niveaux d'accès

Comme pour les communes (351 plutôt que 5), le même principe s'applique aux variables : accès
large par défaut, avec la possibilité de cibler précisément.

1. **`core`** (par défaut, `GET /forecasts`) — les 4 indicateurs habituels (temp. min/max/moyenne,
   pluie, vent moyen/max, humidité), pré-calculés à l'ingestion et stockés en base pour chaque zone.
2. **`extended`** (`GET /forecasts?fields=extended`) — en plus : nébulosité moyenne, rayonnement
   solaire et infrarouge moyens, hauteur de la couche limite atmosphérique, humidité et température
   du sol en surface (0-10 cm). Aussi pré-calculé et stocké à l'ingestion (colonne `extended`,
   `module3.wrf_reader.EXTENDED_VARIABLES` pour la liste exacte et les unités).
3. **N'importe quelle variable, ou toutes** (`GET /forecasts/variables` pour le catalogue des 242,
   `GET /forecasts/raw?run_id=...&zone_id=...&variable=...` pour les valeurs horaires brutes —
   `variable=all` pour les 242 d'un coup, ou répéter le paramètre pour plusieurs variables précises).
   **Différence importante avec `core`/`extended`** : ceci n'est PAS stocké en base (242 variables
   x 351 communes x chaque jour serait énorme et presque tout inutile) — calculé à la demande en
   relisant le fichier source, qui doit donc **encore exister** dans `wrf_incoming_dir` (409 sinon).
   Une variable à 4 dimensions (profil vertical, niveau de sol) demande un `level` explicite.

## Extraction par polygone (contour réel de commune)

Les 351 communes ont en réalité déjà un contour GeoJSON officiel disponible : OCHA/Institut
Géographique du Burkina (même source que `burkina_communes.json`, admin niveau 3,
`data.humdata.org`), simplement pas encore exploité. `Zone.geometry` (déjà prévu dans le modèle,
"fourni par l'ANAM") est maintenant rempli pour les 351 communes à partir de ce contour, par
correspondance exacte de `pcode`.

Quand une zone a un `geometry`, `daily_summary_in_polygon` (`wrf_reader.py`) moyenne CORE et
EXTENDED sur tous les points de grille dont le centre tombe dans le polygone (grille 3 km : en
général plusieurs dizaines de points pour une commune de taille moyenne), au lieu du seul point le
plus proche de son centre -- plus représentatif pour une commune qui couvre plusieurs points de
grille. Repli automatique sur le point le plus proche si le polygone est trop petit pour contenir
un point de grille (`daily_summaries_for_zones`, utilisé par l'ingestion). Une zone sans
`geometry` continue de fonctionner exactement comme avant (point le plus proche). `distance_km`
vaut `0.0` dans la réponse quand le résumé vient d'une moyenne sur polygone (pas de point unique
mesuré) -- une valeur positive signale un résumé par point (repli, ou zone sans contour).

**Limite restante** : l'unique ingestion déjà faite (23/05/2022) a été calculée avant ce
changement -- ses résultats stockés restent par point (déjà précis, 0.46 km d'écart pour Kaya).
Seules les ingestions FUTURES bénéficient automatiquement de la moyenne par polygone.

## Automatisation de l'ingestion

`backend/scripts/auto_ingest_wrf.py` tourne désormais via une tâche cron de l'utilisateur
`citadelle` sur le serveur (toutes les 15 min, propre venv léger sous
`anam-data/auto_ingest/`, aucun paquet système touché) : liste les fichiers de
`wrf_incoming_dir` (`GET /forecasts/incoming`), compare aux ingestions déjà connues
(`GET /forecasts/runs`), et lance `POST /forecasts/ingest` pour chaque nouveau fichier -- plus
besoin d'appeler l'ingestion à la main après un dépôt de fichier. Log :
`anam-data/auto_ingest/auto_ingest.log`.

## Format réel reçu sur CITADEL : "WEBGIS" (différent du wrfout brut ci-dessus)

Les fichiers réellement déposés par l'ANAM sur le serveur partagé (`/home/data/prevision/
<AAAAMMJJ>/<00h|12h>/wrfout_d0*_*.nc`, synchronisés par `/home/data/prevision/wrfdownload.sh`
depuis un serveur amont) ne sont **pas** des wrfout bruts comme les 3 premiers fichiers reçus
(ci-dessus) : ce sont un dérivé reprocédé en amont par ce même serveur (confirmé via l'attribut
global `history` du fichier, qui contient la chaîne complète de commandes `cdo`/`ncrename`
utilisées pour le produire). Différences, détectées par `wrf_reader.is_webgis_format(ds)`
(absence de `XLAT`) plutôt que par le nom de fichier :

- `XLAT`/`XLONG` (2D par échéance) renommées `lat`/`lon` (2D statiques, mêmes coordonnées réelles).
- `Times` (chaîne de caractères) absente ; remplacée par `XTIME` (minutes depuis une référence,
  avec un attribut `units` CF standard, ex. `"minutes since 2026-12-16 01:00:00"`) — lu avec
  `netCDF4.num2date`, pas de parsing manuel.
- `PSFC` (pression de surface) **absente** : la formule de Magnus (`_relative_humidity_pct`) ne
  peut plus être utilisée. **Décision ANAM (2026-12-24)** : approximer l'humidité à 2 m par la RH
  au niveau de pression le plus proche du sol (`RH` est fournie par niveaux de pression, variable
  `level` en Pa — on prend l'index de pression maximale) plutôt que de laisser le champ vide.
  Implémenté dans `_surface_rh_webgis`.
- **Un fichier par ÉCHÉANCE HORAIRE** plutôt qu'un fichier par journée. Les fonctions `*_multi` de
  `wrf_reader.py` (`daily_summary_at_point_multi`, `daily_summary_in_polygon_multi`,
  `daily_summaries_for_zones_multi`, `run_date_multi`) prennent une **liste** de fichiers (un
  dataset déjà ouvert par fichier, triés par échéance croissante, tous pour UNE SEULE date cible)
  au lieu d'un fichier unique ; `module3_bridge.py`/`forecast_jobs.py` basculent automatiquement
  dessus selon que la source résolue est un fichier (`Path`) ou une liste (`list[Path]`).
- Variables `EXTENDED` (nébulosité, rayonnement, sol...) absentes du jeu réduit conservé par le
  reprocessing amont : `extended` est toujours `{}` pour un run de ce format.

### Un dossier de run contient en réalité DEUX domaines et PLUSIEURS jours (constaté le 2026-12-24)

Hypothèse de départ fausse (faite sur 3 fichiers seulement) : un dossier `<AAAAMMJJ>/<00h|12h>/`
ne contient PAS ~24 fichiers d'une seule journée, mais (exemple réel, `20261215/00h`, 156
fichiers) **deux domaines mélangés** -- `d01` (9 km, région élargie Burkina + pays voisins,
356 x 526 points) et `d02` (3 km, centré Burkina Faso, 288 x 537 points -- même résolution que
les 3 échantillons d'origine ci-dessus) -- et **plusieurs jours calendaires par run** (ce run
`00h` du 15/12 couvre les échéances du 15/12 1h au 18/12 7h, soit ~78 h de délai). **Décision ANAM
(2026-12-24)** : on ne retient que `d02`, plus précis par commune.

Conséquence directe : une même date cible peut être couverte par PLUSIEURS runs à des échéances
différentes (le run du 15/12 à 00h ET un run plus récent, ex. 16/12 à 12h, peuvent tous deux
fournir une prévision pour le 17/12, à des échéances différentes -- 48 h contre 24 h, donc plus ou
moins fiable). **Décision ANAM (2026-12-24) : le run le plus récent gagne.**

### Côté serveur (CITADEL)

- Pour ce format, `wrf_incoming_dir` (vu par le conteneur) contient un **sous-dossier par date
  cible** (pas par run) : `wrf_incoming_dir/<AAAA-MM-JJ>/`, avec les fichiers `d02` de cette date
  provenant du run le PLUS RÉCENT qui la couvre. `GET /forecasts/incoming` liste les dossiers (un
  '/' final) à côté des fichiers bruts classiques ; `POST /forecasts/ingest` avec
  `filename=<AAAA-MM-JJ>` déclenche l'extraction -- et REMPLACE (au lieu de refuser en 409) une
  ingestion déjà faite pour cette date, cohérent avec "le run le plus récent gagne" (voir
  `routers/forecasts.py:ingest_forecast` -- ce remplacement ne s'applique qu'aux dossiers nommés
  par date, un fichier wrfout brut classique garde le 409 historique sur un nom répété).
- `backend/scripts/auto_sync_wrf_incoming.py` (nouveau, tourne sur l'hôte `citadelle`, aucune
  dépendance tierce) parcourt `/home/data/prevision/` et regroupe les fichiers `d02` de chaque run
  par date cible (extraite du nom de fichier, pas du nom du dossier de run) ; pour chaque date, ne
  (re)synchronise que si le run disponible est plus récent que celui déjà utilisé pour cette date
  (état persisté, `AUTO_SYNC_WRF_STATE`) et si ses fichiers sont stables (aucun modifié depuis
  `AUTO_SYNC_WRF_STABLE_SECONDS`, 5 min par défaut -- évite de copier une date encore en cours de
  dépôt par `wrfdownload.sh`). **Fenêtre glissante `AUTO_SYNC_WRF_LOOKBACK_DAYS` (4 jours par
  défaut)** : ne regarde jamais tout l'historique (`/home/data/prevision/` en garde depuis fin
  octobre) -- voir "Incident évité" ci-dessous. Chaîné dans `run.sh` AVANT `auto_ingest_wrf.py`
  (inchangé, appelle toujours juste l'API) -- même cron que l'ingestion existante.
- **⚠️ Production amont arrêtée depuis le 16/12/2026** (constaté le 24/12/2026) : le serveur
  source (`webgis@...`) ne fournit plus de nouveau dossier quotidien (`rsync: ... No such file or
  directory`) — dernier run réellement disponible : `20261215/00h` (couvrant jusqu'au 18/12). Le
  pipeline décrit ici reprendra automatiquement dès que la production amont reprend ; ce n'est pas
  un bug côté ANAM-BF.
- **Incident évité (2026-12-24)** : la toute première version de `auto_sync_wrf_incoming.py`
  n'avait ni fenêtre glissante ni filtre de domaine -- sur `/home/data/prevision/` (archive depuis
  fin octobre), elle a commencé à tout copier (deux domaines, ~15 runs, ~9 Go chacun). Repérée et
  arrêtée avant de remplir le disque (1,2 To restaient libres), fichiers copiés supprimés, cron
  temporairement ramené à l'ancien comportement (ingestion seule) le temps du correctif. Aucune
  perte de données ni d'indisponibilité du service.

## Limites connues / à faire

- **Un seul fichier ingéré jusqu'ici** (23/05/2022). Deux autres (24, 25 mai 2022) ont existé en
  local mais ne sont plus disponibles sur cette machine (espace disque insuffisant pour en garder
  une copie) -- à redéposer (USB/SFTP) si un test multi-dates est voulu.
- **`GET /forecasts/raw` dépend d'un fichier encore présent.** Si `wrf_incoming/` est nettoyé après
  ingestion pour économiser l'espace disque (ce qui est fait manuellement aujourd'hui, cf. plus
  haut), l'accès à une variable "à la demande" pour cette ingestion devient impossible -- seuls
  `core` et `extended` (déjà stockés) restent disponibles. À garder en tête si l'accès aux 242
  variables doit rester possible longtemps après l'ingestion.
- **Espace disque.** ~252 Go utilisés / 1,4 To libres sur le serveur partagé au 25/11/2026 (chaque
  fichier wrfout ingéré reste ~5 Go+) -- large marge pour l'instant, à surveiller si beaucoup
  d'autres fichiers sont ingérés.
- **`GET /forecasts/raw` ne prend pas encore en charge un run "WEBGIS"** (409 explicite plutôt
  qu'un plantage) : chaque variable brute y est lue dans un seul fichier via les conventions de
  dimensions du format brut (`Time`/`south_north`/`west_east`), qui ne correspondent plus à ce
  format (`time`/`nlat`/`nlon`, variables à 4 dimensions en profil de pression plutôt qu'en profil
  de sol). `GET /forecasts` (résumé déjà calculé) reste disponible pour ces runs. À adapter si le
  besoin de parcourir les variables brutes d'un run "WEBGIS" se confirme.
- **Humidité approximée, pas calculée**, pour les runs "WEBGIS" (voir section dédiée plus haut) :
  RH au niveau de pression le plus proche du sol, pas une vraie RH à 2 m (PSFC absente en amont).
