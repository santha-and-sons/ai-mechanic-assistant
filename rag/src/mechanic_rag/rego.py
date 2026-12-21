"""Australian registration (plate + state) -> vehicle details -> manuals in the index.

Four lookup providers, picked by REGO_PROVIDER:
- "plateapi" (default): PlateAPI (plateapi.com.au). Free plan 20 lookups a month, paid from about
  AUD 0.12-0.145 each. Gives make, model, a year range (not the exact year), body, engine size and,
  with detailed=true, a description with engine and chassis codes. No VIN on our plan. Key from
  PLATEAPI_KEY (local dev) or PLATEAPI_KEY_PARAM, the name of a SecureString parameter (Lambda).
  The sandbox plate TEST123 (any state) is free and returns a fixed 2015-2020 HiLux: test with it.
- "regcheck": CarRegistrationAPI / RegCheck (Infinite Loop), AUD 0.30 per call, gives the VIN and
  the registration year. Username from REGCHECK_USERNAME or REGCHECK_USERNAME_PARAM.
- "enquiry": the state registry's public vehicle enquiry page (mechanic_rag.plate_enquiry). No key
  and no per-lookup cost. Gives year, make, body, colour, VIN/chassis and engine number; the model
  and engine size are not recorded, so manuals are offered by make and year only. Covers the one
  state that runs the enquiry page; other states answer "not available". The endpoint can be
  overridden with PLATE_ENQUIRY_BASE_URL.
- "selector": the selector site's JSON API (mechanic_rag.plate_selector). No key and no per-lookup
  cost, covers every Australian state and New Zealand, and gives make, model, a year range, body,
  engine code and engine size (litres). The direct route soft-blocks the IP (HTTP 200 with an empty
  body), so the client falls back to Tor exit lanes (a local SOCKS5 daemon on 127.0.0.1:9150, see
  plate_selector.torpool) when one is available, and otherwise to an egress reader
  (r.jina.ai). The Lambda image has no Tor daemon, so it uses the reader. The endpoint can be
  overridden with PLATE_SELECTOR_BASE_URL.

Switched off unless REGO_LOOKUP=on: every lookup costs money (or free quota), so the server refuses
/api/rego and the page hides the plate form until it is turned on (cdk deploy MechanicApp -c regoLookup=on).

LEMON manuals are US-market. Matching here is whole-vehicle only: same make, same model (or a
known AU->US name, e.g. X-Trail -> Rogue), same year (any year in the range when only a range is
known). Candidates whose engine size differs from the registered vehicle are flagged rather than
hidden, so the user can see what the manual covers.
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
PLATEAPI = "https://api.plateapi.com.au/api/v1/lookup"
USER_AGENT = "mechanic-assistant/1.0"  # PlateAPI blocks the default Python-urllib agent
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


def provider() -> str:
    return os.environ.get("REGO_PROVIDER", "plateapi").lower()


def _secret(env: str, param_env: str) -> str:
    if os.environ.get(env):
        return os.environ[env]
    name = os.environ.get(param_env)
    if not name:
        raise RegoError("Registration lookup is not set up on the server.")
    import boto3

    return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


@lru_cache(maxsize=1)
def username() -> str:
    return _secret("REGCHECK_USERNAME", "REGCHECK_USERNAME_PARAM")


@lru_cache(maxsize=1)
def api_key() -> str:
    return _secret("PLATEAPI_KEY", "PLATEAPI_KEY_PARAM")


def _text(v) -> str:
    if isinstance(v, dict):
        v = v.get("CurrentTextValue") or v.get("CurrentValue") or ""
    return str(v or "").strip()


def parse(raw: dict) -> dict:
    """Provider JSON -> the fields the app uses (missing ones come back empty)."""
    ext = raw.get("extended") if isinstance(raw.get("extended"), dict) else {}
    engine = _text(raw.get("Engine") or raw.get("EngineSize"))
    year = _text(raw.get("RegistrationYear") or raw.get("ManufactureYearFrom") or ext.get("year"))
    m = re.search(r"(\d\.\d)\s*(?:l|litre|liter)", engine, re.IGNORECASE)
    year = year[:4] if re.match(r"\d{4}", year) else ""
    return {
        "make": _text(raw.get("CarMake") or raw.get("MakeDescription") or ext.get("make")),
        "model": _text(raw.get("CarModel") or raw.get("ModelDescription") or ext.get("model")),
        "year": year,
        "years": [year] if year else [],
        "description": _text(raw.get("Description")),
        "body": _text(raw.get("BodyStyle") or ext.get("bodyType")),
        "engine": engine,
        "engine_litres": m.group(1) if m else "",
        "vin": _text(raw.get("VechileIdentificationNumber") or raw.get("VIN") or raw.get("Vin")),
        "nvic": _text(ext.get("nvic") or raw.get("NVIC")),
        "colour": _text(raw.get("Colour")),
    }


def _litres(engine: str) -> str:
    m = re.search(r"(\d\.\d)\s*(?:l\b|litre|liter)", engine or "", re.IGNORECASE)
    return m.group(1) if m else ""


def parse_plateapi(v: dict) -> dict:
    """One PlateAPI vehicle (the answer's "vehicle" or one of its "alternatives") -> app fields."""
    lo, hi = v.get("lowest_year"), v.get("highest_year")
    years: list[str] = []
    if isinstance(lo, int):
        hi = hi if isinstance(hi, int) else time.gmtime().tm_year  # null: still on sale
        years = [str(y) for y in range(lo, max(lo, hi) + 1)][:40]
    engine = _text(v.get("engine"))
    return {
        "make": _text(v.get("make")),
        "model": _text(v.get("model")),
        "year": years[0] if len(years) == 1 else "",
        "years": years,
        "year_range": _text(v.get("year_range")),
        "description": _text(v.get("detailed_description") or v.get("description")),
        "body": _text(v.get("body")),
        "engine": engine,
        "engine_litres": _litres(engine),
        "vin": "",
        "nvic": "",
        "colour": "",
    }


def _plateapi(plate: str, state: str, timeout: int) -> dict:
    url = PLATEAPI + "?" + urlencode({"plate": plate, "state": state, "detailed": "true"})
    req = Request(url, headers={"X-API-Key": api_key(), "Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read() or b"{}")
    except HTTPError as e:
        try:
            code = str(json.loads(e.read() or b"{}").get("code") or "")
        except (json.JSONDecodeError, AttributeError):
            code = ""
        if e.code == 400:
            raise RegoError("Enter a valid Australian registration.") from e
        if e.code in (401, 403):
            raise RegoError("Registration lookup is not set up correctly on the server.") from e
        if code == "quota_exceeded":
            raise RegoError("This month's registration lookups are used up. Pick the vehicle from the catalogue instead.") from e
        if e.code == 429:
            raise RegoError("Too many registration lookups in the last minute. Try again shortly.") from e
        raise RegoError("Registration lookup is unavailable right now. Try again shortly.") from e
    except (URLError, TimeoutError, json.JSONDecodeError) as e:
        raise RegoError("Registration lookup service is unreachable right now.") from e
    if not body.get("success") or not isinstance(body.get("vehicle"), dict):
        if body.get("code") == "not_found":
            raise _NotFound(f"No vehicle found for {plate} in {state}.")
        raise RegoError("Registration lookup failed. Try again shortly.")
    vehicle = parse_plateapi(body["vehicle"])
    vehicle["match"] = str(body.get("match") or "exact")
    # "ambiguous": different makes, models or generations could carry this plate. Keep them all so
    # the manuals for each can be offered. ("multiple" is trims of one model: the main one covers it.)
    alts = body.get("alternatives") if vehicle["match"] == "ambiguous" else []
    vehicle["alternatives"] = [parse_plateapi(a) for a in (alts or []) if isinstance(a, dict)][:10]
    return vehicle


class _NotFound(RegoError):
    """No vehicle for this plate (PlateAPI still counts it against the month's lookups)."""


# Lookups cost money: remember them per container (keyed by a hash, so plates aren't kept in clear).
_CACHE: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_CACHE_TTL = 24 * 3600


def lookup(plate: str, state: str, *, timeout: int = 20) -> dict:
    plate, state = normalize_plate(plate), normalize_state(state)
    key = hashlib.sha256(f"{provider()}:{state}:{plate}".encode()).hexdigest()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        if isinstance(hit[1], RegoError):  # a plate already found not to exist: don't pay again
            raise hit[1]
        return hit[1]
    try:
        if provider() == "plateapi":
            vehicle = _plateapi(plate, state, timeout)
        elif provider() == "enquiry":
            vehicle = _enquiry(plate, state, timeout)
        elif provider() == "selector":
            vehicle = _selector(plate, state, timeout)
        else:
            vehicle = _regcheck(plate, state, timeout)
    except _NotFound as e:
        _remember(key, RegoError(str(e)))
        raise
    vehicle |= {"plate": plate, "state": state}
    _remember(key, vehicle)
    return vehicle


def _remember(key: str, value) -> None:
    _CACHE[key] = (time.time(), value)
    while len(_CACHE) > 500:
        _CACHE.popitem(last=False)


def _regcheck(plate: str, state: str, timeout: int) -> dict:
    url = ENDPOINT + "?" + urlencode({"RegistrationNumber": plate, "State": state, "username": username()})
    try:
        with urlopen(Request(url, headers={"Accept": "text/xml"}), timeout=timeout) as r:
            payload = r.read()
    except HTTPError as e:  # the service answers errors as HTTP 500 with a plain-text reason
        reason = e.read().decode("utf-8", "replace").strip()[:200]
        if "credit" in reason.lower():
            raise RegoError("Registration lookup is out of credit. Add credits to the CarRegistrationAPI account.") from e
        if "not found" in reason.lower() or "no vehicle" in reason.lower():
            raise _NotFound(f"No vehicle found for {plate} in {state}.") from e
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
    return parse(raw) | {"match": "exact", "alternatives": []}


def _enquiry_client():
    """Lazy, process-wide enquiry client (its rate gate and cache are shared)."""
    global _ENQUIRY_CLIENT
    if _ENQUIRY_CLIENT is None:
        from .plate_enquiry import Client

        _ENQUIRY_CLIENT = Client()
    return _ENQUIRY_CLIENT


_ENQUIRY_CLIENT = None
_ENQUIRY_STATE = "VIC"  # the enquiry page covers one state only


def _enquiry(plate: str, state: str, timeout: int) -> dict:
    """One lookup through the state registry's public vehicle enquiry page."""
    if state != _ENQUIRY_STATE:
        raise _NotFound(f"No vehicle found for {plate} in {state}.")
    try:
        result = _enquiry_client().lookup(
            plate, "car", "registration", deadline=time.monotonic() + max(1, timeout)
        )
    except Exception as e:  # noqa: BLE001 - client errors are made user-facing
        raise RegoError("Registration lookup is unavailable right now. Try again shortly.") from e
    if not result.get("found"):
        raise _NotFound(result.get("error") or f"No vehicle found for {plate} in {state}.")
    v = result.get("vehicle") or {}
    reg = result.get("registration") or {}
    vin = (v.get("vin_chassis") or "").strip().upper()
    year = (v.get("year") or "").strip()[:4]
    return {
        "make": (v.get("make") or "").strip().upper(),
        "model": "",
        "year": year if re.fullmatch(r"\d{4}", year) else "",
        "years": [year] if re.fullmatch(r"\d{4}", year) else [],
        "description": " ".join(x for x in (v.get("year"), v.get("make"), v.get("body_type")) if x),
        "body": (v.get("body_type") or "").strip(),
        "engine": (v.get("engine_number") or "").strip(),
        "engine_litres": "",
        "vin": vin if re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin) else "",
        "nvic": "",
        "colour": (v.get("colour") or "").strip(),
        "status": (reg.get("status") or "").strip(),
        "match": "exact",
        "alternatives": [],
    }


def _selector_client():
    """Lazy, process-wide selector client (its rate gate, lane pool and cache are shared)."""
    global _SELECTOR_CLIENT
    if _SELECTOR_CLIENT is None:
        from .plate_selector import Client

        # The direct route can be soft-blocked (HTTP 200, empty body). There is no
        # Tor daemon in the Lambda image, so fall back to an egress reader when blocked.
        _SELECTOR_CLIENT = Client(jina_fallback=True)
    return _SELECTOR_CLIENT


_SELECTOR_CLIENT = None


def _selector_lookup(plate: str, state: str, timeout: int) -> dict:
    """Use the warm daemon when one is running (sub-second), else the in-process client."""
    from .plate_selector import warm

    if warm.daemon_running():
        try:
            return warm.request_lookup(plate, state, "registration", timeout=max(1, timeout))
        except Exception:  # noqa: BLE001 - a dead daemon falls back to the direct client
            pass
    return _selector_client().lookup(plate, state, "registration", timeout=max(1, timeout))


def _selector_vehicle(v: dict) -> dict:
    """One selector vehicle record -> the fields the app uses."""
    years = [str(y) for y in (v.get("years") or [])]
    engine = (v.get("engine") or "").strip()
    lo, hi = v.get("year"), v.get("year_max")
    return {
        "make": (v.get("make") or "").strip().upper(),
        "model": (v.get("model") or "").strip(),
        "year": years[0] if len(years) == 1 else "",
        "years": years,
        "year_range": f"{lo}-{hi}" if lo and hi else (str(lo) if lo else ""),
        "description": " ".join(x for x in (
            str(lo or ""), (v.get("make") or ""), (v.get("model") or ""), (v.get("submodel") or ""),
            (v.get("series") or ""), engine, (v.get("fuel") or "")) if x),
        "body": (v.get("body") or "").strip(),
        "engine": engine,
        "engine_litres": (v.get("engine_litres") or "").strip(),
        "vin": "",
        "nvic": "",
        "colour": "",
    }


def _selector(plate: str, state: str, timeout: int) -> dict:
    """One lookup through the selector site's JSON API (keyless; Tor fallback under a soft block)."""
    try:
        result = _selector_lookup(plate, state, timeout)
    except ValueError as e:
        raise RegoError("Enter a valid Australian registration.") from e
    except Exception as e:  # noqa: BLE001 - client errors are made user-facing
        print(f"rego selector failed: {type(e).__name__}: {e}", flush=True)
        raise RegoError("Registration lookup is unavailable right now. Try again shortly.") from e
    if result.get("blocked"):
        print(f"rego selector blocked: {result.get('error') or ''}", flush=True)
        raise RegoError("Registration lookup is unavailable right now. Try again shortly.")
    if result.get("found"):
        return _selector_vehicle(result.get("vehicle") or {}) | {"match": "exact", "alternatives": []}
    candidates = result.get("candidates") or []
    if candidates:
        mapped = [_selector_vehicle(c) for c in candidates]
        return mapped[0] | {"match": "ambiguous", "alternatives": mapped[1:]}
    raise _NotFound(result.get("error") or f"No vehicle found for {plate} in {state}.")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", (s or "").lower())


def _candidates(vehicle: dict) -> list[dict]:
    return [vehicle, *(vehicle.get("alternatives") or [])]


def candidate_makes(vehicle: dict) -> list[str]:
    """Lower-case catalogue makes worth fetching for this vehicle (its own plus US names)."""
    makes: set[str] = set()
    for v in _candidates(vehicle):
        make = _norm(v.get("make"))
        if make:
            makes |= set(MAKE_ALIASES.get(make, [])) | {make}
    return sorted(makes)


def candidate_years(vehicle: dict) -> list[str]:
    """Every build year the registered vehicle could be (one when the provider gives the year)."""
    years: set[str] = set()
    for v in _candidates(vehicle):
        years |= set(v.get("years") or ([v["year"]] if v.get("year") else []))
    return sorted(y for y in years if re.fullmatch(r"\d{4}", y))


def match(vehicle: dict, catalogue: list[dict]) -> list[dict]:
    """Manuals in the index for this registered vehicle (or any of its candidates), best first.

    Each result: {vehicle_id, label, engine, years, fit, note}; fit is "same" (make, model, a year
    and engine size agree), "engine-differs", or "engine-unknown".
    """
    found: dict[str, dict] = {}
    for v in _candidates(vehicle):
        for r in _match_one(v, catalogue):
            if r["vehicle_id"] not in found:
                found[r["vehicle_id"]] = r
    rank = {"same": 0, "engine-unknown": 1, "engine-differs": 2}
    return sorted(found.values(), key=lambda r: (rank[r["fit"]], r["label"]))


def _match_one(vehicle: dict, catalogue: list[dict]) -> list[dict]:
    make, model = _norm(vehicle.get("make")), _norm(vehicle.get("model"))
    years = set(vehicle.get("years") or ([vehicle["year"]] if vehicle.get("year") else []))
    # A source without a model (the enquiry page records only the make) still matches on make and year.
    if not (make and years):
        return []
    makes = set(MAKE_ALIASES.get(make, [make])) | {make}
    models = (set(MODEL_ALIASES.get((make, model), [])) | {model}) if model else set()
    litres = vehicle.get("engine_litres") or ""
    out = []
    for row in catalogue:
        if _norm(row.get("make")) not in makes:
            continue
        row_model = _norm(row.get("model"))
        if models and row_model not in models and not any(row_model.startswith(m) for m in models):
            continue
        if not years & {str(y) for y in (row.get("years") or [])}:
            continue
        m = re.search(r"(\d\.\d)\s*L\b", str(row.get("label") or ""))
        row_litres = m.group(1) if m else ""
        if not model:
            fit = "engine-unknown"
            note = ("Same make and year. The registration record doesn't give the model, so check the "
                    "manual covers your model" + (f" (engine {litres}L)." if litres else "."))
        elif not (litres and row_litres):
            fit, note = "engine-unknown", ("Same make, model and year. The engine size couldn't be compared; "
                                           "check the manual's engine matches yours.")
        elif litres == row_litres:
            fit, note = "same", "Same make, model, year and engine size."
        else:
            fit, note = "engine-differs", (f"Your vehicle has a {litres}L engine; this US manual is for a different "
                                           "engine. Brakes, body and chassis usually apply; engine specs won't.")
        if len(years) > 1 and fit != "engine-differs":
            note += " The registration gives a range of years, so check the manual's year matches yours."
        out.append({"vehicle_id": row["vehicle_id"], "label": row["label"], "engine": row.get("engine"),
                    "years": row.get("years"), "fit": fit, "note": note})
    return out
