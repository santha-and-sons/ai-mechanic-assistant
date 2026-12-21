"""Parsing and result normalisation for the selector API registration lookup.

The selector site calls a plain JSON API:

    GET /api/v1/getVehicleByRegoPlateD?country=au&state=<state>&rego=<plate>

Its reply is one of:
  * ``<vehicle id>``            e.g. ``52911``          -> resolve via getvehiclesbyid
  * a ``{"VRQResult": [...]}`` list of candidate vehicles (ambiguous plate)
  * an empty body when the plate is not found

The id resolves to a vehicle record:

    GET /api/v1/getvehiclesbyid?vehicleid=<id>

    [{"vehicleid": 52911, "make": "TOYOTA", "model": "HILUX", "submodel": "SR",
      "yearmin": 2015, "yearmax": 2020, "fuel": "DIESEL", "engine": "1GDFTV",
      "cc": "2.8", "drivetype": "4WD", "bodytype": "Ute - DC - Cab Chass", ...}]

A VIN can be looked up too:

    GET /api/v1/getVehicleByVIN?vin=<vin>  -> id (or {"SearchResults": [...]})
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

BASE_URL = os.environ.get("PLATE_SELECTOR_BASE_URL", "https://penriteoil.com.au")
LOOKUP_PATH = "/api/v1/getVehicleByRegoPlateD"
LOOKUP_PATH_ALT = "/api/v1/getVehicleByRego"
VEHICLE_PATH = "/api/v1/getvehiclesbyid"
VIN_PATH = "/api/v1/getVehicleByVIN"

# A reader proxy that fetches the URL from a different egress IP (r.jina.ai).
JINA_READER = "https://r.jina.ai/"

# The selector's <select> maps each state to this "country" query value.
STATE_CODES = {
    "VIC": "au&state=vic",
    "NSW": "au&state=nsw",
    "QLD": "au&state=qld",
    "WA": "au&state=wa",
    "SA": "au&state=sa",
    "TAS": "au&state=tas",
    "NT": "au&state=nt",
    "ACT": "au&state=act",
    "NZ": "nz&state=nz",
}
STATE_ALIASES = {
    "AUS": "VIC",  # not a state; keep the default explicit
    "VICTORIA": "VIC",
    "NEW SOUTH WALES": "NSW",
    "QUEENSLAND": "QLD",
    "WESTERN AUSTRALIA": "WA",
    "SOUTH AUSTRALIA": "SA",
    "TASMANIA": "TAS",
    "NORTHERN TERRITORY": "NT",
    "AUSTRALIAN CAPITAL TERRITORY": "ACT",
    "NEW ZEALAND": "NZ",
}
IDENTIFIER_TYPES = ("registration", "vin")


class LookupError_(Exception):
    """A lookup failed at the transport or response level (not a 'not found')."""


class NotFound(LookupError_):
    """The plate / VIN is not in the selector's database."""


class RateLimited_(LookupError_):
    """The site answered 429 and the credit window is far from resetting."""


def normalize_plate(value: str) -> str:
    """Uppercase a registration and drop spaces/hyphens (the API accepts both forms)."""
    cleaned = re.sub(r"[^0-9A-Za-z]", "", value).upper()
    if not cleaned:
        raise ValueError("plate must contain at least one letter or digit")
    if len(cleaned) > 10:
        raise ValueError("plate cannot be longer than 10 characters")
    return cleaned


def normalize_state(state: str) -> str:
    s = re.sub(r"[^A-Za-z ]", "", state or "").strip().upper()
    if s in STATE_CODES:
        return s
    if s in STATE_ALIASES:
        return STATE_ALIASES[s]
    raise ValueError(f"unknown state {state!r}; expected one of {', '.join(STATE_CODES)}")


def state_query(state: str) -> str:
    """The ``country`` query value for a state (e.g. ``au&state=vic``)."""
    return STATE_CODES[normalize_state(state)]


def parse_lookup_body(text: str) -> int | str | None:
    """Interpret a getVehicleByRegoPlateD reply.

    Returns a vehicle id (as a string), or None when the plate is not found.
    Raises LookupError_ for an unexpected payload.
    """
    body = (text or "").strip()
    if not body:
        return None
    if body.isdigit():
        return body
    try:
        data = json.loads(body)
    except ValueError:
        raise LookupError_(f"unexpected lookup reply: {body[:120]!r}") from None
    if isinstance(data, dict):
        result = data.get("VRQResult")
        if isinstance(result, list) and result:
            return "candidates"
        if data.get("SearchResults"):
            return "candidates"
        raise LookupError_(f"unexpected lookup reply: {body[:120]!r}")
    if isinstance(data, int):
        return str(data)
    raise LookupError_(f"unexpected lookup reply: {body[:120]!r}")


def parse_jina_body(raw: str) -> str:
    """Extract the upstream body from an r.jina.ai reader reply.

    The reader wraps the fetched page as ``Markdown Content:\n<body>``; a
    not-found plate comes back as an empty (or literal ``undefined``) body.
    """
    if not raw:
        return ""
    marker = "Markdown Content:"
    idx = raw.find(marker)
    body = raw[idx + len(marker):] if idx >= 0 else raw
    body = body.strip()
    return "" if body == "undefined" else body


def parse_vin_body(text: str) -> int | str | None:
    """Interpret a getVehicleByVIN reply (an id, a SearchResults list, or empty)."""
    body = (text or "").strip()
    if not body:
        return None
    if body.isdigit():
        return body
    try:
        data = json.loads(body)
    except ValueError:
        raise LookupError_(f"unexpected VIN reply: {body[:120]!r}") from None
    if isinstance(data, dict):
        if data.get("SearchResults"):
            return "candidates"
        raise LookupError_(f"unexpected VIN reply: {body[:120]!r}")
    if isinstance(data, int):
        return str(data)
    raise LookupError_(f"unexpected VIN reply: {body[:120]!r}")


_YEAR_IN_RANGE = re.compile(r"(\d{4}).*?~.*?(\d{4})")


def _years_from_text(value: str) -> list[str]:
    """Expand a VRQResult year string like ``11/1986 ~ 12/1992`` into a year list."""
    m = _YEAR_IN_RANGE.search(value or "")
    if not m:
        return []
    return _year_range(m.group(1), m.group(2))


def parse_candidates(text: str) -> list[dict[str, Any]]:
    """Turn a ``VRQResult`` / ``SearchResults`` payload into normalised candidates."""
    data = json.loads(text)
    rows = data.get("VRQResult") or data.get("SearchResults") or []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        vid = str(row.get("VehicleId") or row.get("vehicleid") or "")
        if not vid:
            continue
        years = _years_from_text(row.get("Year") or "")
        out.append(
            {
                "vehicle_id": vid,
                "make": (row.get("Make") or "").strip(),
                "model": (row.get("Model") or "").strip(),
                "submodel": "",
                "year": int(years[0]) if years else None,
                "year_max": int(years[-1]) if years else None,
                "years": years,
                "series": (row.get("Series") or "").strip(),
                "chassis": (row.get("Chassis") or "").strip(),
                "engine": (row.get("Engine") or "").strip(),
                "engine_litres": "",
                "body": (row.get("Body") or row.get("BodyStyle") or "").strip(),
                "transmission": (row.get("Transmission") or "").strip(),
                "vehicle_class": (row.get("VehicleClass") or "").strip(),
                "description": html_unescape(row.get("VehicleLongDescription") or ""),
            }
        )
    return out


def html_unescape(value: str) -> str:
    import html

    return html.unescape(value).strip()


def _year_range(yearmin: Any, yearmax: Any) -> list[str]:
    try:
        lo, hi = int(yearmin), int(yearmax)
    except (TypeError, ValueError):
        return []
    if lo <= 0 or hi < lo:
        return []
    return [str(y) for y in range(lo, hi + 1)]


def normalize_vehicle(record: dict[str, Any]) -> dict[str, Any]:
    """Trim a getvehiclesbyid record to the fields the answer needs."""
    return {
        "vehicle_id": str(record.get("vehicleid", "")),
        "make": (record.get("make") or "").strip(),
        "model": (record.get("model") or "").strip(),
        "submodel": (record.get("submodel") or "").strip(),
        "year": record.get("yearmin"),
        "year_max": record.get("yearmax"),
        "years": _year_range(record.get("yearmin"), record.get("yearmax")),
        "fuel": (record.get("fuel") or "").strip(),
        "engine": (record.get("engine") or "").strip(),
        "engine_litres": (record.get("cc") or "").strip(),
        "drivetrain": (record.get("drivetype") or "").strip(),
        "transmission": (record.get("transmission") or "").strip(),
        "body": (record.get("bodytype") or "").strip(),
        "doors": record.get("noofdoors"),
        "series": (record.get("series") or "").strip(),
        "cylinders": record.get("cyls"),
        "aspiration": (record.get("aspiration") or "").strip(),
    }


def found_result(vehicle: dict[str, Any], plate: str, state: str, identifier: str = "registration") -> dict[str, Any]:
    return {
        "found": True,
        "value": plate,
        "state": state,
        "identifier_type": identifier,
        "vehicle": vehicle,
        "candidates": [],
        "error": None,
        "blocked": False,
    }


def candidates_result(candidates: list[dict[str, Any]], plate: str, state: str, identifier: str = "registration") -> dict[str, Any]:
    return {
        "found": False,
        "value": plate,
        "state": state,
        "identifier_type": identifier,
        "vehicle": None,
        "candidates": candidates,
        "error": None,
        "blocked": False,
    }


def not_found_result(plate: str, state: str, identifier: str = "registration", message: str | None = None) -> dict[str, Any]:
    return {
        "found": False,
        "value": plate,
        "state": state,
        "identifier_type": identifier,
        "vehicle": None,
        "candidates": [],
        "error": message or f"No vehicle found for {plate} ({state}).",
        "blocked": False,
    }


def blocked_result(plate: str, state: str, identifier: str = "registration") -> dict[str, Any]:
    return {
        "found": False,
        "value": plate,
        "state": state,
        "identifier_type": identifier,
        "vehicle": None,
        "candidates": [],
        "error": (
            "Plate lookup returned an empty body for a known registration: looks like a "
            "per-IP soft block from the upstream plate provider (HTTP 200, empty body). "
            "Use a different network/proxy (Client(proxy=...)) or Client(jina_fallback=True)."
        ),
        "blocked": True,
    }


def error_result(plate: str, state: str, message: str, identifier: str = "registration") -> dict[str, Any]:
    return {
        "found": False,
        "value": plate,
        "state": state,
        "identifier_type": identifier,
        "vehicle": None,
        "candidates": [],
        "error": message,
        "blocked": False,
    }
