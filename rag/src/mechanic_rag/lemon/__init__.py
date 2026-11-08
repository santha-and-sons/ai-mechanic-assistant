"""Reader for the LEMON manual database (index.json + pages.mtbl + images.mtbl)."""

from __future__ import annotations

import os
from pathlib import Path

from .mtbl import LocalFile, MtblReader, S3Object
from .reader import LemonReader, PageRef, Vehicle, html_to_text, load_catalogue

DEFAULT_BUCKET = os.environ.get("MECHANIC_DATA_BUCKET", "pradeepsanbuilds-mechanic-dev-715948498594")
DEFAULT_PREFIX = "raw/lemon-manuals/lemon/"


def cache_dir() -> Path:
    return Path(os.environ.get("MECHANIC_RAG_CACHE", Path.home() / ".cache" / "mechanic-rag"))


def open_lemon(
    location: str | None = None, *, images: bool = False
) -> tuple[list[Vehicle], LemonReader]:
    """Open LEMON from a local folder or from S3 (default: the dev bucket).

    `location` is a local directory holding index.json/pages.mtbl, or an
    `s3://bucket/prefix/` URL. From S3, index.json is downloaded once into the cache
    and pages are read by byte range.
    """
    location = location or f"s3://{DEFAULT_BUCKET}/{DEFAULT_PREFIX}"
    if location.startswith("s3://"):
        import boto3

        bucket, _, prefix = location[5:].partition("/")
        prefix = prefix.rstrip("/") + "/"
        s3 = boto3.client("s3")
        index_path = cache_dir() / "lemon" / "index.json"
        if not index_path.exists():
            index_path.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, prefix + "index.json", str(index_path))
        pages = MtblReader(S3Object(bucket, prefix + "pages.mtbl", s3))
        image_reader = MtblReader(S3Object(bucket, prefix + "images.mtbl", s3)) if images else None
    else:
        root = Path(location)
        index_path = root / "index.json"
        pages = MtblReader(LocalFile(root / "pages.mtbl"))
        image_reader = MtblReader(LocalFile(root / "images.mtbl")) if images else None
    return load_catalogue(index_path), LemonReader(pages, image_reader)


__all__ = [
    "LemonReader",
    "MtblReader",
    "PageRef",
    "Vehicle",
    "html_to_text",
    "load_catalogue",
    "open_lemon",
]
