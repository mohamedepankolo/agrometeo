"""Détection de la commune correspondant à une position GPS (voir POST /me/location), pour
proposer à l'utilisateur de mettre à jour son profil quand il s'est déplacé.

Réutilise les zones `commune` déjà en base (contours GeoJSON + centre, voir app/seed.py) --
aucune dépendance sur module3 (sa logique de grille WRF est trop spécifique pour être réutilisée
ici, voir le plan de cette fonctionnalité)."""

from __future__ import annotations

import math

from shapely.geometry import Point, shape
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models_content import Zone, ZoneKind

_EARTH_RADIUS_KM = 6371.0


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def find_commune_for_point(db: Session, lat: float, lon: float) -> Zone | None:
    """Commune (Zone) dont le contour contient (lat, lon) ; à défaut (trou entre deux contours,
    imprécision GPS en bordure), la commune dont le centre est le plus proche. None si aucune
    commune n'est en base (déploiement sans données de référence)."""
    point = Point(lon, lat)
    nearest: Zone | None = None
    nearest_km = float("inf")
    for zone in db.scalars(select(Zone).where(Zone.kind == ZoneKind.commune)):
        if zone.geometry and shape(zone.geometry).contains(point):
            return zone
        if zone.latitude is not None and zone.longitude is not None:
            d = _haversine_km(lat, lon, zone.latitude, zone.longitude)
            if d < nearest_km:
                nearest, nearest_km = zone, d
    return nearest
