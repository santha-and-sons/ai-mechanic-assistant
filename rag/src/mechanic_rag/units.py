"""Shared schema for source units and citations (locked decisions 1 and 5).

Every source (split PDFs, single large books, HTML article trees) is normalised
into SourceUnits. Answers cite units through the Citation contract the phone app
depends on.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Literal

UnitKind = Literal["pdf_page", "html_article"]


@dataclass(frozen=True)
class Box:
    """Highlight rectangle on a page image, in PDF points from the top-left."""

    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class SourceUnit:
    edition_id: str          # manual edition / deduplicated content set
    kind: UnitKind
    locator: str             # PDF page number ("12") or article path/anchor
    title: str               # section heading, e.g. "EM-46 Cylinder Head"
    text: str
    market: str | None = None        # e.g. "AU", "US"; recorded for the mismatch policy
    engine_codes: tuple[str, ...] = ()
    source_path: str = ""            # original file or article path within the dataset
    image_key: str | None = None     # S3 key of page render / article diagram
    unit_id: str = field(default="")

    def __post_init__(self) -> None:
        if not self.unit_id:
            digest = hashlib.sha256(f"{self.kind}\0{self.text}".encode()).hexdigest()[:16]
            object.__setattr__(self, "unit_id", digest)


@dataclass(frozen=True)
class Citation:
    edition_id: str
    unit_id: str
    locator: str
    image_url: str | None
    boxes: tuple[Box, ...] = ()
    text_anchors: tuple[str, ...] = ()
