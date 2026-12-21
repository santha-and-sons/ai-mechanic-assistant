"""HTML parsing and result normalisation for the vehicle registration enquiry."""

from __future__ import annotations

import os
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

# The enquiry page to read. Override with PLATE_ENQUIRY_BASE_URL, or set
# PLATE_ENQUIRY_FORM_URL to point straight at a full form URL.
BASE_URL = os.environ.get("PLATE_ENQUIRY_BASE_URL", "https://www.vicroads.vic.gov.au")
FORM_PATH = (
    "/registration/buy-sell-or-transfer-a-vehicle/"
    "check-vehicle-registration/vehicle-registration-enquiry"
)
FORM_URL = os.environ.get("PLATE_ENQUIRY_FORM_URL") or BASE_URL + FORM_PATH
if os.environ.get("PLATE_ENQUIRY_FORM_URL"):
    _parts = urlsplit(FORM_URL)
    BASE_URL = f"{_parts.scheme}://{_parts.netloc}"

VEHICLE_TYPES = ("car", "motorcycle", "caravan", "clubPermit")
IDENTIFIER_TYPES = ("registration", "vin", "chassisNumber")

_INPUT_FIELD = "FormApplicationItem.Forms[0].Sections[0].InputFields[{}].Value"
_TYPE_FIELD = _INPUT_FIELD.format(0)
_IDENTIFIER_FIELD = _INPUT_FIELD.format(1)
_OTHER_INPUT_FIELDS = tuple(_INPUT_FIELD.format(i) for i in range(2, 8))

# Form field that receives the lookup value for each (vehicle type, identifier) pair.
_VALUE_FIELDS = {
    ("car", "registration"): _INPUT_FIELD.format(3),
    ("motorcycle", "registration"): _INPUT_FIELD.format(4),
    ("caravan", "registration"): _INPUT_FIELD.format(5),
    ("clubPermit", "registration"): _INPUT_FIELD.format(2),
    **{(vt, "vin"): _INPUT_FIELD.format(6) for vt in VEHICLE_TYPES},
    **{(vt, "chassisNumber"): _INPUT_FIELD.format(7) for vt in VEHICLE_TYPES},
}

_PAIR_RE = re.compile(
    r'<(dt|dd)\b[^>]*class="[^"]*vhr-panel__list-item[^"]*"[^>]*>(.*?)</\1>',
    re.S | re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_ERROR_RE = re.compile(
    r'<div[^>]*class="[^"]*(?:error|validation|alert)[^"]*"[^>]*>(.*?)</div>',
    re.S | re.I,
)


class FormParser(HTMLParser):
    """Collect the hidden inputs of the first MVC lookup form."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden: dict[str, str] = {}
        self._in_form = False
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            if not self._in_form and "mvc-form--gray" in a.get("class", ""):
                self._in_form = True
                self._depth = 1
            elif self._in_form:
                self._depth += 1
            return
        if self._in_form and tag == "input" and a.get("name"):
            if a.get("type") == "hidden":
                self.hidden[a["name"]] = a.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._in_form:
            self._depth -= 1
            if self._depth == 0:
                self._in_form = False


def normalize_value(value: str) -> str:
    """Strip separators and upper-case a registration, VIN or chassis number."""
    cleaned = re.sub(r"[^0-9A-Za-z]", "", value).upper()
    if not cleaned:
        raise ValueError("value must contain at least one letter or digit")
    return cleaned


def validate_types(vehicle_type: str, identifier_type: str) -> None:
    if vehicle_type not in VEHICLE_TYPES:
        raise ValueError(f"vehicle_type must be one of {VEHICLE_TYPES}")
    if identifier_type not in IDENTIFIER_TYPES:
        raise ValueError(f"identifier_type must be one of {IDENTIFIER_TYPES}")


def build_form_data(
    hidden: dict[str, str],
    value: str,
    vehicle_type: str,
    identifier_type: str,
) -> dict[str, str]:
    """Combine the form's hidden state with the lookup selections and value."""
    data = dict(hidden)
    data[_TYPE_FIELD] = vehicle_type
    data[_IDENTIFIER_FIELD] = identifier_type
    for field in _OTHER_INPUT_FIELDS:
        data.setdefault(field, "")
    data[_VALUE_FIELDS[(vehicle_type, identifier_type)]] = value
    return data


def extract_pairs(html: str) -> list[tuple[str, str]]:
    """Extract the term/description pairs from the results page."""
    pairs: list[tuple[str, str]] = []
    term: str | None = None
    for match in _PAIR_RE.finditer(html):
        tag, body = match.group(1).lower(), match.group(2)
        text = " ".join(unescape(_TAG_RE.sub(" ", body)).split())
        if tag == "dt":
            term = text
        elif term is not None:
            pairs.append((term, text))
            term = None
    return pairs


def extract_error_message(html: str) -> str | None:
    match = _ERROR_RE.search(html)
    if not match:
        return None
    text = re.sub(r"<[^>]+>", " ", match.group(1))
    text = " ".join(unescape(text).split())
    return text or None


def is_not_found(message: str | None) -> bool:
    return bool(message) and "no matches found" in message.lower()


def is_transient_message(message: str | None) -> bool:
    """True for the ASP.NET error page the site serves under load.

    That page says "This field is required." even for valid input, so it is
    retried after refreshing the form state.  Input validation errors such as
    "must be at most 5 characters" are deterministic and must not be retried.
    """
    if not message:
        return False
    lower = message.lower()
    if any(hint in lower for hint in ("must be at most", "must be at least", "must be a number")):
        return False
    return any(hint in lower for hint in ("required", "temporarily", "try again later"))


def normalize_result(
    value: str,
    vehicle_type: str,
    identifier_type: str,
    pairs: list[tuple[str, str]],
    source_url: str,
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for term, desc in pairs:
        key = re.sub(r"[^a-z0-9]+", "_", unescape(term).lower()).strip("_")
        fields[key] = unescape(desc)

    registration = {
        "number": fields.pop("registration_number", None),
        "status": fields.pop("registration_status_expiry_date", None),
        "serial_number": fields.pop("registration_serial_number", None),
    }
    vehicle = {
        "year": fields.pop("year", None),
        "make": fields.pop("make", None),
        "body_type": fields.pop("body_type", None),
        "colour": fields.pop("colour", None),
        "vin_chassis": fields.pop("vin_chassis", None),
        "engine_number": fields.pop("engine_number", None),
        "compliance_plate_rav_entry_date": fields.pop("compliance_plate_rav_entry_date", None),
        "sanctions_applicable": fields.pop("sanctions_applicable", None),
        "goods_carrying_vehicle": fields.pop("goods_carrying_vehicle", None),
        "transfer_in_dispute": fields.pop("transfer_in_dispute", None),
    }
    # Club permits identify the vehicle with one combined description and a
    # permit number instead of a registration number.
    if "vehicle" in fields:
        vehicle["description"] = fields.pop("vehicle")
    if registration["number"] is None and "permit_number" in fields:
        registration["permit_number"] = fields.pop("permit_number")
    registration = {k: v for k, v in registration.items() if v is not None}
    vehicle = {k: v for k, v in vehicle.items() if v is not None}
    extra = {k: v for k, v in fields.items() if v}

    result: dict[str, Any] = {
        "query": value,
        "vehicle_type": vehicle_type,
        "identifier_type": identifier_type,
        "found": True,
        "registration": registration,
        "vehicle": vehicle,
        "source_url": source_url,
    }
    if extra:
        result["other"] = extra
    return result


def not_found_result(
    value: str,
    vehicle_type: str,
    identifier_type: str,
    message: str | None,
    source_url: str,
) -> dict[str, Any]:
    return {
        "query": value,
        "vehicle_type": vehicle_type,
        "identifier_type": identifier_type,
        "found": False,
        "error": message or "No registration information found",
        "source_url": source_url,
    }
