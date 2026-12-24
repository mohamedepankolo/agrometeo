"""Migration ponctuelle (pas d'Alembic dans ce projet, voir CLAUDE.md) pour la détection de commune
par géolocalisation : ajoute la colonne `last_suggested_commune` à la table `users` existante.
`Base.metadata.create_all()` (appelé au démarrage de l'API) ne gère que les tables manquantes, pas
l'ajout de colonnes sur une table déjà là, d'où ce script.

Idempotent : sans effet si déjà appliquée (vérifie la colonne avant d'agir), donc sûr à relancer.

    python -m app.migrate_user_last_suggested_commune
"""

from __future__ import annotations

import sys

from sqlalchemy import inspect, text

from . import db as dbmod
from . import models, models_content  # noqa: F401 (enregistre les tables sur Base.metadata)


def main() -> int:
    engine = dbmod.get_engine()
    dbmod.Base.metadata.create_all(engine)

    existing_columns = {c["name"] for c in inspect(engine).get_columns("users")}
    with engine.begin() as conn:
        if "last_suggested_commune" in existing_columns:
            print("Colonne users.last_suggested_commune déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE users ADD COLUMN last_suggested_commune VARCHAR(40)"))
            print("Colonne users.last_suggested_commune ajoutée (NULL pour les comptes existants).")

    print("Migration terminée.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
