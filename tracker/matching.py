"""Decides whether a newly seen advert is a car we already know (relisted, or on another site)."""
from __future__ import annotations

import sqlite3

from .db import now
from .sites.base import CarRecord, normalise_reg

# A car's mileage can only go up between adverts, by a little.
MILEAGE_TOLERANCE = 500


def find_or_create_vehicle(conn: sqlite3.Connection, rec: CarRecord) -> tuple[int, str]:
    """Return (vehicle_id, match_kind). match_kind is 'exact', 'likely' or 'new'."""
    reg, vin = normalise_reg(rec.reg), normalise_reg(rec.vin)
    for col, value in (("vin", vin), ("reg", reg)):
        if value:
            row = conn.execute(f"SELECT id FROM vehicles WHERE {col} = ?", (value,)).fetchone()
            if row:
                _fill_vehicle(conn, row["id"], reg, vin)
                return row["id"], "exact"

    if not (reg or vin):
        vid = likely_match(conn, rec)
        if vid is not None:
            return vid, "likely"

    cur = conn.execute(
        "INSERT INTO vehicles (reg, vin, make, model, year, fuel, colour, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (reg, vin, rec.make, rec.model, rec.year, rec.fuel, rec.colour, now()),
    )
    return cur.lastrowid, "new"


def likely_match(conn: sqlite3.Connection, rec: CarRecord) -> int | None:
    """Fingerprint match: same make, model, year and fuel, similar mileage, and the same seller town.

    Only adverts that have gone (missing or delisted) on the same site, or adverts on another site,
    are candidates: two live adverts on one site are two different cars. If more than one vehicle
    fits, nothing is matched, because a wrong link is worse than a missed one.
    """
    if not all((rec.make, rec.model, rec.year, rec.fuel, rec.mileage is not None, rec.seller_location)):
        return None
    rows = conn.execute(
        """
        SELECT DISTINCT vehicle_id FROM listings
        WHERE lower(make) = lower(?) AND lower(model) = lower(?) AND year = ? AND lower(fuel) = lower(?)
          AND lower(seller_location) = lower(?)
          AND last_mileage IS NOT NULL AND ? BETWEEN last_mileage - 50 AND last_mileage + ?
          AND (site != ? OR status IN ('missing', 'delisted'))
          AND vehicle_id IS NOT NULL
        """,
        (rec.make, rec.model, rec.year, rec.fuel, rec.seller_location, rec.mileage, MILEAGE_TOLERANCE, rec.site),
    ).fetchall()
    return rows[0]["vehicle_id"] if len(rows) == 1 else None


def _fill_vehicle(conn, vehicle_id: int, reg: str | None, vin: str | None) -> None:
    if reg:
        conn.execute("UPDATE OR IGNORE vehicles SET reg = COALESCE(reg, ?) WHERE id = ?", (reg, vehicle_id))
    if vin:
        conn.execute("UPDATE OR IGNORE vehicles SET vin = COALESCE(vin, ?) WHERE id = ?", (vin, vehicle_id))
