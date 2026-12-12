"""Command-line browser for LEMON.

    uv run python -m mechanic_rag.lemon find Mazda 2010 "MX-5"
    uv run python -m mechanic_rag.lemon tree <vehicle_id> [--section Brakes]
    uv run python -m mechanic_rag.lemon show <vehicle_id> <page path or number from tree>
"""

from __future__ import annotations

import argparse
import collections
import sys
from urllib.parse import unquote

from . import html_to_text, open_lemon
from .reader import Vehicle


def _find_vehicle(vehicles: list[Vehicle], vehicle_id: str) -> Vehicle:
    for v in vehicles:
        if v.vehicle_id == vehicle_id:
            return v
    sys.exit(f"no vehicle with id {vehicle_id}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.lemon")
    ap.add_argument("--location", help="local folder or s3:// prefix (default: dev bucket)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="search the vehicle catalogue")
    f.add_argument("make")
    f.add_argument("year", nargs="?")
    f.add_argument("model", nargs="?")

    t = sub.add_parser("tree", help="list a vehicle's pages")
    t.add_argument("vehicle_id")
    t.add_argument("--section", help="only paths containing this text")
    t.add_argument("--all", action="store_true", help="include pages that describe other cars")

    s = sub.add_parser("show", help="print one page as text")
    s.add_argument("vehicle_id")
    s.add_argument("page", help="page number from `tree`, or its path")
    s.add_argument("--html", action="store_true")

    args = ap.parse_args(argv)
    vehicles, lemon = open_lemon(args.location)

    if args.cmd == "find":
        hits = [
            v for v in vehicles
            if v.make.lower() == args.make.lower()
            and (not args.year or args.year in v.years)
            and (not args.model or args.model.lower() in v.model.lower())
        ]
        for v in hits[:200]:
            print(f"{v.vehicle_id}  {v.label}")
        print(f"{len(hits)} vehicles", file=sys.stderr)
        return

    vehicle = _find_vehicle(vehicles, args.vehicle_id)
    pages = [p for p in lemon.walk(vehicle) if args.cmd != "tree" or args.all or p.applies_to_vehicle]

    if args.cmd == "tree":
        kinds = collections.Counter(p.kind for p in pages)
        for i, p in enumerate(pages):
            if args.section and args.section.lower() not in unquote(p.path).lower():
                continue
            print(f"{i:6d}  {p.kind:9s} {' / '.join(p.segments)}")
        print(f"{vehicle.label}: {len(pages)} pages {dict(kinds)}", file=sys.stderr)
        return

    page = pages[int(args.page)] if args.page.isdigit() else next((p for p in pages if p.path == args.page), None)
    if page is None:
        sys.exit("page not found")
    html = lemon.page_html(page) or ""
    html = lemon.resolve_links(vehicle, html)
    print(" / ".join(page.segments))
    print(f"[{page.kind}] key={page.key} images={lemon.image_ids(html)}")
    if not page.applies_to_vehicle:
        print(f"NOTE: page describes other cars: {', '.join(page.other_cars)}")
    elif page.from_other_variant:
        print(f"NOTE: page is from another trim: {page.other_variant}")
    print()
    print(html if args.html else html_to_text(html))


if __name__ == "__main__":
    main()
