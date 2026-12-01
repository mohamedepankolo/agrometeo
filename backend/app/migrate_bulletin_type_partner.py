"""Migration ponctuelle (pas d'Alembic dans ce projet, voir CLAUDE.md) pour la fonctionnalité
"type de bulletin + partenaire" : ajoute les colonnes `bulletin_type`/`partner_id` à la table
`bulletins` existante, et crée les nouvelles tables (`partners`, `external_documents`) si absentes.
`Base.metadata.create_all()` (appelé au démarrage de l'API) crée déjà les tables manquantes tout
seul -- seul l'ajout de colonnes sur une table existante est hors de sa portée, d'où ce script.

Idempotent : sans effet si déjà appliquée (vérifie les colonnes avant d'agir), donc sûr à relancer.

    python -m app.migrate_bulletin_type_partner
"""

from __future__ import annotations

import sys

from sqlalchemy import inspect, text

from . import db as dbmod
from . import models, models_content  # noqa: F401 (enregistre les tables sur Base.metadata)


def main() -> int:
    engine = dbmod.get_engine()
    dbmod.Base.metadata.create_all(engine)  # tables manquantes (partners, external_documents) -- sans effet sur les tables déjà là

    existing_columns = {c["name"] for c in inspect(engine).get_columns("bulletins")}
    with engine.begin() as conn:
        if "bulletin_type" in existing_columns:
            print("Colonne bulletins.bulletin_type déjà présente, rien à faire.")
        else:
            conn.execute(text(
                "ALTER TABLE bulletins ADD COLUMN bulletin_type VARCHAR(60) NOT NULL DEFAULT 'bulletin-quotidien'"
            ))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_bulletins_bulletin_type ON bulletins (bulletin_type)"))
            print("Colonne bulletins.bulletin_type ajoutée (valeur par défaut des lignes existantes : "
                  "'bulletin-quotidien').")

        if "partner_id" in existing_columns:
            print("Colonne bulletins.partner_id déjà présente, rien à faire.")
        else:
            conn.execute(text("ALTER TABLE bulletins ADD COLUMN partner_id VARCHAR(36) REFERENCES partners (id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_bulletins_partner_id ON bulletins (partner_id)"))
            print("Colonne bulletins.partner_id ajoutée (NULL pour les lignes existantes -> \"Général\").")

    print("Migration terminée.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
