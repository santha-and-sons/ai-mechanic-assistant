"""Client for the selector API vehicle registration lookup (plate or VIN)."""

from .client import Client, lookup, lookup_many
from .core import (
    BASE_URL,
    IDENTIFIER_TYPES,
    STATE_CODES,
    LookupError_,
    NotFound,
    normalize_plate,
    normalize_state,
)
from .ratelimit import RateGate

__all__ = [
    "BASE_URL",
    "IDENTIFIER_TYPES",
    "STATE_CODES",
    "Client",
    "LookupError_",
    "NotFound",
    "RateGate",
    "lookup",
    "lookup_many",
    "normalize_plate",
    "normalize_state",
]
