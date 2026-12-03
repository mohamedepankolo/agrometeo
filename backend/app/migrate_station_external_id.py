"""Migration ponctuelle (pas d'Alembic dans ce projet, voir CLAUDE.md) pour le format Excel
officiel du Module 2 (reçu de l'ANAM le 2026-12-03) : ajoute les colonnes `external_id`/
`station_kind` à la table `stations` existante. `Base.metadata.create_all()` (appelé au démarrage
de l'API) ne gère que les tables manquantes, pas l'ajout de colonnes sur une table déjà là, d'où
ce script.

Idempotent : sans effet si déjà appliquée (vérifie les colonnes avant d'agir), donc sûr à relancer.

    python -m app.migrate_station_external_id
"""

from __future__ import annotations

import sys

from sqlalchemy import inspect, text

from . import db as dbmod
from . import models, models_content  # noqa: F401 (enregistre les tables sur Base.metadata)


def main() -> int:
    engine = dbmod.get_engine()
    dbmod.Base.metadata.create_all(engine)

    existing_columns = {c["name"] for c in inspect(engine).get_columns("stations")}
    with engine.begin() as conn:
        if "external_id" in existing_columns:
            print("Colonne stations.external_id déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE stations ADD COLUMN external_id VARCHAR(20)"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_stations_external_id ON stations (external_id)"))
            print("Colonne stations.external_id ajoutée (NULL pour les stations déjà connues via l'ancien format GeoJSON).")

        if "station_kind" in existing_columns:
            print("Colonne stations.station_kind déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE stations ADD COLUMN station_kind VARCHAR(20)"))
            print("Colonne stations.station_kind ajoutée (NULL pour les lignes existantes).")

    print("Migration terminée.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
