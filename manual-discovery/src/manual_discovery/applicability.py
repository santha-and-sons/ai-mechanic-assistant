"""Conservative discovery warnings, never a substitute for manual validation."""

import re
from urllib.parse import unquote

from .models import DiscoveryRequest


def _explicit_codes(text: str) -> set[str]:
    # A deliberately narrow conflict clue, not a universal vehicle-code parser.
    # Hyphenated alphanumeric codes are distinguishable from years and model names.
    return {
        code
        for code in re.findall(r"\b[A-Z0-9]{1,8}(?:-[A-Z0-9]{1,8}){1,2}\b", text.upper())
        if any(
            any(c.isdigit() for c in part) and any(c.isalpha() for c in part)
            for part in code.split("-")
        )
    }


def assess_applicability(request: DiscoveryRequest, observed_evidence: str) -> dict:
    warnings = [
        "Vehicle applicability has not been validated; model relevance text is only a suggestion."
    ]
    if not request.engine:
        warnings.append("Engine was not supplied; no engine variant has been confirmed.")
    if request.market:
        warnings.append(f"Applicability to market {request.market!r} has not been verified.")
    status = "unverified"
    requested_codes = _explicit_codes(request.engine)
    observed_codes = _explicit_codes(unquote(observed_evidence))
    if requested_codes and observed_codes and not requested_codes.intersection(observed_codes):
        status = "potential_conflict"
        warnings.append(
            f"Requested engine code(s) {', '.join(sorted(requested_codes))} were not established; "
            "observed source mentions different identifier(s) "
            f"{', '.join(sorted(observed_codes))}. "
            "Review this possible conflict; these identifiers alone do not prove applicability."
        )
    return {"applicability_status": status, "applicability_warnings": warnings}
