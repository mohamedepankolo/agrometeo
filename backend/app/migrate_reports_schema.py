"""Migration ponctuelle (pas d'Alembic dans ce projet, voir CLAUDE.md) : la table `reports` passe du
schéma d'origine (event_type_id/event_label/zone_id/location_text/observed_at/photo_path) au format
réellement envoyé par l'app mobile (type/severity/commune/photos/voice_note_path), voir
`routers/reports.py` et `models_content.Report`. Les colonnes changent trop (ajouts, suppressions,
renommages) pour un simple `ALTER TABLE ADD COLUMN` comme les autres migrations de ce fichier --
et aucun signalement réel n'existe encore en base (fonctionnalité pas encore utilisée), donc on
recrée la table plutôt que de migrer des lignes.

Idempotent et sûr : si la table a déjà le nouveau schéma, ne fait rien. Si elle contient des lignes
(ne devrait pas arriver en pratique), refuse d'agir plutôt que de les perdre silencieusement.

    python -m app.migrate_reports_schema
"""

from __future__ import annotations

import sys

from sqlalchemy import inspect, text

from . import db as dbmod
from . import models, models_content  # noqa: F401 (enregistre les tables sur Base.metadata)


def main() -> int:
    engine = dbmod.get_engine()
    inspector = inspect(engine)
    if "reports" not in inspector.get_table_names():
        dbmod.Base.metadata.create_all(engine)
        print("Table reports créée (nouveau schéma).")
        return 0

    existing_columns = {c["name"] for c in inspector.get_columns("reports")}
    if "commune" in existing_columns and "type" in existing_columns:
        print("Table reports déjà au nouveau schéma, rien à faire.")
        return 0

    with engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM reports")).scalar()
    if count:
        print(f"ABANDON : la table reports contient {count} ligne(s) avec l'ancien schéma -- "
             "migration manuelle requise, rien n'a été modifié.")
        return 1

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE reports"))
    dbmod.Base.metadata.create_all(engine)
    print("Table reports recréée avec le nouveau schéma (type/severity/commune/photos/voice_note_path).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
