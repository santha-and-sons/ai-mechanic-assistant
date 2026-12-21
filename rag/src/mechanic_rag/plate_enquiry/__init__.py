"""Vehicle registration lookup client (plate, VIN or chassis number -> vehicle details)."""

from .client import Client, LookupError_, lookup, lookup_many
from .core import IDENTIFIER_TYPES, VEHICLE_TYPES

EnquiryError = LookupError_

__all__ = [
    "Client",
    "EnquiryError",
    "LookupError_",
    "lookup",
    "lookup_many",
    "VEHICLE_TYPES",
    "IDENTIFIER_TYPES",
]
