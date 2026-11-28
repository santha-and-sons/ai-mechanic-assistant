"""Australian registration (plate + state) -> vehicle details -> manuals in the index.

The lookup is CarRegistrationAPI / RegCheck (Infinite Loop), AUD 0.30 per call. Its username
is the only credential: set REGCHECK_USERNAME (local dev) or REGCHECK_USERNAME_PARAM, the name of
a SecureString parameter (Lambda).

Switched off unless REGO_LOOKUP=on: every lookup costs money, so the server refuses /api/rego
and the page hides the plate form until it is turned on (cdk deploy MechanicApp -c regoLookup=on).

LEMON manuals are US-market. Matching here is whole-vehicle only: same make, same model (or a
known AU->US name, e.g. X-Trail -> Rogue), same year. Candidates whose engine size differs from
the registered vehicle are flagged rather than hidden, so the user can see what the manual covers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import OrderedDict
from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

ENDPOINT = "https://www.regcheck.org.uk/api/reg.asmx/CheckAustralia"
STATES = ("NSW", "VIC", "QLD", "SA", "WA", "TAS", "ACT", "NT")

# Australian badge -> the name the same vehicle has in the US manuals (LEMON).
MAKE_ALIASES = {"holden": ["chevrolet"], "nissan": ["nissan", "nissan-datsun"]}
MODEL_ALIASES = {  # (make, AU model) -> US model names
    ("nissan", "x-trail"): ["rogue"],    # T32 X-Trail is the US Rogue (2014+)
    ("holden", "cruze"): ["cruze"],
    ("holden", "captiva"): ["captiva"],
    ("mazda", "mazda3"): ["3", "mazda3"],
    ("mazda", "mazda6"): ["6", "mazda6"],
    ("mazda", "mazda2"): ["2", "mazda2"],
}


class RegoError(RuntimeError):
    """A user-facing lookup failure (message is safe to show)."""


def normalize_plate(plate: str) -> str:
    p = re.sub(r"[^A-Z0-9]", "", (plate or "").upper())
    if not 2 <= len(p) <= 9:
        raise RegoError("Enter a valid Australian registration.")
    return p


def normalize_state(state: str) -> str:
    s = (state or "").strip().upper()
    if s not in STATES:
        raise RegoError("Pick the state or territory the vehicle is registered in.")
    return s


def enabled() -> bool:
    return os.environ.get("REGO_LOOKUP", "").lower() == "on"


@lru_cache(maxsize=1)
def username() -> str:
    if os.environ.get("REGCHECK_USERNAME"):
        return os.environ["REGCHECK_USERNAME"]
    name = os.environ.get("REGCHECK_USERNAME_PARAM")
    if not name:
        raise RegoError("Registration lookup is not set up on the server.")
    import boto3

    return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def _text(v) -> str:
    if isinstance(v, dict):
        v = v.get("CurrentTextValue") or v.get("CurrentValue") or ""
    return str(v or "").strip()


def parse(raw: dict) -> dict:
    """Provider JSON -> the fields the app uses (missing ones come back empty)."""
    ext = raw.get("extended") if isinstance(raw.get("extended"), dict) else {}
    engine = _text(raw.get("Engine") or raw.get("EngineSize"))
    year = _text(raw.get("RegistrationYear") or raw.get("ManufactureYearFrom") or ext.get("year"))
    m = re.search(r"(\d\.\d)\s*(?:l|litre|liter)", engine, re.I)
    return {
        "make": _text(raw.get("CarMake") or raw.get("MakeDescription") or ext.get("make")),
        "model": _text(raw.get("CarModel") or raw.get("ModelDescription") or ext.get("model")),
        "year": year[:4] if re.match(r"\d{4}", year) else "",
        "description": _text(raw.get("Description")),
        "body": _text(raw.get("BodyStyle") or ext.get("bodyType")),
        "engine": engine,
        "engine_litres": m.group(1) if m else "",
        "vin": _text(raw.get("VechileIdentificationNumber") or raw.get("VIN") or raw.get("Vin")),
        "nvic": _text(ext.get("nvic") or raw.get("NVIC")),
        "colour": _text(raw.get("Colour")),
    }


# Lookups cost money: remember them per container (keyed by a hash, so plates aren't kept in clear).
_CACHE: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_CACHE_TTL = 24 * 3600


def lookup(plate: str, state: str, *, timeout: int = 20) -> dict:
    plate, state = normalize_plate(plate), normalize_state(state)
    key = hashlib.sha256(f"{state}:{plate}".encode()).hexdigest()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    url = ENDPOINT + "?" + urlencode({"RegistrationNumber": plate, "State": state, "username": username()})
    try:
        with urlopen(Request(url, headers={"Accept": "text/xml"}), timeout=timeout) as r:
            payload = r.read()
    except HTTPError as e:  # the service answers errors as HTTP 500 with a plain-text reason
        reason = e.read().decode("utf-8", "replace").strip()[:200]
        if "credit" in reason.lower():
            raise RegoError("Registration lookup is out of credit. Add credits to the CarRegistrationAPI account.") from e
        if "not found" in reason.lower() or "no vehicle" in reason.lower():
            raise RegoError(f"No vehicle found for {plate} in {state}.") from e
        raise RegoError(f"Registration lookup failed ({reason or e.code}).") from e
    except (URLError, TimeoutError) as e:
        raise RegoError("Registration lookup service is unreachable right now.") from e
    try:
        node = ElementTree.fromstring(payload).find("{http://regcheck.org.uk}vehicleJson")
        raw = json.loads(node.text) if node is not None and node.text else None
    except (ElementTree.ParseError, json.JSONDecodeError) as e:
        raise RegoError("Registration lookup returned an unreadable answer.") from e
    if not isinstance(raw, dict) or raw.get("Error"):
        raise RegoError(str((raw or {}).get("Error") or f"No vehicle found for {plate} in {state}."))
    vehicle = parse(raw) | {"plate": plate, "state": state}
    _CACHE[key] = (time.time(), vehicle)
    while len(_CACHE) > 500:
        _CACHE.popitem(last=False)
    return vehicle


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", (s or "").lower())


def candidate_makes(vehicle: dict) -> list[str]:
    """Lower-case catalogue makes worth fetching for this vehicle (its own plus US names)."""
    make = _norm(vehicle.get("make"))
    return sorted(set(MAKE_ALIASES.get(make, [])) | {make}) if make else []


def match(vehicle: dict, catalogue: list[dict]) -> list[dict]:
    """Manuals in the index for this registered vehicle, best first.

    Each result: {vehicle_id, label, engine, years, fit, note}; fit is "same" (make, model, year
    and engine size agree), "engine-differs", or "engine-unknown".
    """
    make, model, year = _norm(vehicle.get("make")), _norm(vehicle.get("model")), vehicle.get("year") or ""
    if not (make and model and year):
        return []
    makes = set(MAKE_ALIASES.get(make, [make])) | {make}
    models = set(MODEL_ALIASES.get((make, model), [])) | {model}
    litres = vehicle.get("engine_litres") or ""
    out = []
    for row in catalogue:
        if _norm(row.get("make")) not in makes:
            continue
        row_model = _norm(row.get("model"))
        if row_model not in models and not any(row_model.startswith(m) for m in models):
            continue
        if year not in [str(y) for y in (row.get("years") or [])]:
            continue
        m = re.search(r"(\d\.\d)\s*L\b", str(row.get("label") or ""))
        row_litres = m.group(1) if m else ""
        if not (litres and row_litres):
            fit, note = "engine-unknown", ("Same make, model and year. The engine size couldn't be compared; "
                                           "check the manual's engine matches yours.")
        elif litres == row_litres:
            fit, note = "same", "Same make, model, year and engine size."
        else:
            fit, note = "engine-differs", (f"Your vehicle has a {litres}L engine; this US manual is for a different "
                                           "engine. Brakes, body and chassis usually apply; engine specs won't.")
        out.append({"vehicle_id": row["vehicle_id"], "label": row["label"], "engine": row.get("engine"),
                    "years": row.get("years"), "fit": fit, "note": note})
    rank = {"same": 0, "engine-unknown": 1, "engine-differs": 2}
    return sorted(out, key=lambda r: (rank[r["fit"]], r["label"]))
