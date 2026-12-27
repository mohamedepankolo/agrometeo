"""Migration ponctuelle (pas d'Alembic dans ce projet, voir CLAUDE.md) pour l'audio mooré "météo du
point" (carte de l'app, Module 2) : ajoute les colonnes `audio_status`/`audio_mos_path`/`audio_error`
à la table `station_observations` existante -- même principe que `migrate_zone_forecast_audio.py`
(Module 3). `Base.metadata.create_all()` (appelé au démarrage de l'API) ne gère que les tables
manquantes, pas l'ajout de colonnes sur une table déjà là, d'où ce script.

Idempotent : sans effet si déjà appliquée (vérifie les colonnes avant d'agir), donc sûr à relancer.

    python -m app.migrate_station_observation_audio
"""

from __future__ import annotations

import sys

from sqlalchemy import inspect, text

from . import db as dbmod
from . import models, models_content  # noqa: F401 (enregistre les tables sur Base.metadata)


def main() -> int:
    engine = dbmod.get_engine()
    dbmod.Base.metadata.create_all(engine)

    existing_columns = {c["name"] for c in inspect(engine).get_columns("station_observations")}
    with engine.begin() as conn:
        if "audio_status" in existing_columns:
            print("Colonne station_observations.audio_status déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE station_observations ADD COLUMN audio_status VARCHAR(20) DEFAULT 'none'"))
            print("Colonne station_observations.audio_status ajoutée ('none' pour les lignes existantes).")

        if "audio_mos_path" in existing_columns:
            print("Colonne station_observations.audio_mos_path déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE station_observations ADD COLUMN audio_mos_path VARCHAR(255)"))
            print("Colonne station_observations.audio_mos_path ajoutée (NULL pour les lignes existantes).")

        if "audio_error" in existing_columns:
            print("Colonne station_observations.audio_error déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE station_observations ADD COLUMN audio_error VARCHAR(500)"))
            print("Colonne station_observations.audio_error ajoutée (NULL pour les lignes existantes).")

    print("Migration terminée.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
