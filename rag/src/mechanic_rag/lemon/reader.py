"""LEMON manual database: vehicle catalogue, per-vehicle page trees, article HTML.

Layout (from LEMON's `src/database_engines/lemon.rs`):

- `index.json` lists every vehicle: make, years, model, engine (really a trim /
  variant string), `uriPath`, and two root keys into `pages.mtbl`:
  `rootUriTable` (page tree) and `rootLinkTable` (cross-link codes).
- A URI table is JSON `{"final": {path: page_key}, "prefix": {path_prefix: next}}`.
  `next` is a table key, or `{"key": table_key, "otherCars"/"otherVariants": ...}`
  when every page below it belongs to a different car or trim.
- Paths are URL-encoded segments ending in "/", relative to the vehicle, e.g.
  `Repair%20and%20Diagnosis/Brakes/.../`. Each tree appears twice: under
  "Repair and Diagnosis" (one article per page) and "... (Single Page)" (the same
  content concatenated); we read the first only.
- Page values are HTML fragments. Article keys look like `html_s_<doc>_<sha256>`, so
  identical content shared by many vehicles has one key (natural de-duplication).
- Cross-links are written `hyperlink25(<code>)` and resolved through link tables
  (`{"final": {code: last_segment}, "prefix": {code_prefix: {"linkTable", "path"}}}`).
- Images are `/images25/<id>` in the HTML and live in `images.mtbl` under `image_<id>`.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator, Literal
from urllib.parse import unquote

from .mtbl import MtblReader

SPLIT_TREE = "Repair%20and%20Diagnosis/"
SINGLE_PAGE_TREE = "Repair%20and%20Diagnosis%20%28Single%20Page%29/"
EXTERNAL_PAGES = "External%20Pages/"

HYPERLINK_RE = re.compile(r"hyperlink25\(([^)]*)\)")
IMAGE_RE = re.compile(r"""/images25/([^/"'#?\s)]+)""")

PageKind = Literal["article", "bulletin", "labor", "listing", "root", "known_missing", "other"]


@dataclass(frozen=True)
class Vehicle:
    make: str
    years: tuple[str, ...]
    model: str
    engine: str | None          # LEMON calls it "engine"; it is a trim / body / engine string
    uri_path: str               # e.g. "/Ford/2014/F-150%20FX2%2C%202D%20Pickup/"
    root_uri_table: str
    root_link_table: str

    @property
    def vehicle_id(self) -> str:
        # Root table keys are "<kind>_root_<sha256>", unique per vehicle.
        return self.root_uri_table.rsplit("_", 1)[-1][:16]

    @property
    def label(self) -> str:
        return " ".join(x for x in (", ".join(self.years), self.make, self.model, self.engine) if x)


@dataclass(frozen=True)
class PageRef:
    path: str                   # URL-encoded, relative to the vehicle, ends with "/" (root is "")
    key: str                    # key of the HTML in pages.mtbl
    other_cars: tuple[str, ...] = ()   # non-empty: page describes other vehicles
    other_variant: str | None = None   # set: page describes another trim of this vehicle
    other_variant_flag: bool = False   # True even when the variant name is unknown

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(unquote(s) for s in self.path.strip("/").split("/") if s)

    @property
    def title(self) -> str:
        return self.segments[-1] if self.segments else ""

    @property
    def kind(self) -> PageKind:
        k = self.key
        if k.startswith("html_s_"):
            return "article"
        if k.startswith("bulletin"):
            return "bulletin"
        if k.startswith("html_labor"):
            return "labor"
        if "_tree" in k:
            return "listing"
        if k.startswith("html_root"):
            return "root"
        if k == "known_missing":
            return "known_missing"
        return "other"

    @property
    def is_external(self) -> bool:
        """Under "External Pages": only reachable through links from this vehicle's pages."""
        return self.path.startswith(SPLIT_TREE + EXTERNAL_PAGES)

    @property
    def applies_to_vehicle(self) -> bool:
        """False for "External Pages": other cars, or another trim/engine of this model.

        Pages from another *variant* elsewhere in the tree still apply: LEMON stores
        model-level content such as labour times and bulletins once, under one trim, and
        links the other trims to it. Check `from_other_variant` to label those.
        """
        return not self.other_cars and not self.is_external

    @property
    def from_other_variant(self) -> bool:
        return self.other_variant_flag


def load_catalogue(index_json: str | Path) -> list[Vehicle]:
    data = json.loads(Path(index_json).read_text())
    return [
        Vehicle(
            make=v["make"],
            years=tuple(v["years"]),
            model=v["model"],
            engine=v.get("engine"),
            uri_path=v["uriPath"],
            root_uri_table=v["rootUriTable"],
            root_link_table=v["rootLinkTable"],
        )
        for v in data["vehicles"]
    ]


class LemonReader:
    def __init__(self, pages: MtblReader, images: MtblReader | None = None):
        self.pages = pages
        self.images = images
        self._tables: dict[str, dict | None] = {}

    def _table(self, key: str) -> dict | None:
        if key not in self._tables:
            raw = self.pages.get(key)
            self._tables[key] = json.loads(raw) if raw is not None else None
        return self._tables[key]

    # -- page tree -------------------------------------------------------------
    def walk(self, vehicle: Vehicle, *, include_single_page: bool = False) -> Iterator[PageRef]:
        """Every page reachable from the vehicle's root URI table."""
        yield from self._walk(vehicle.root_uri_table, "", (), None, False, include_single_page, 0)

    def _walk(self, table_key, path, other_cars, other_variant, variant_flag, include_single, depth):
        if depth > 12:
            raise RuntimeError(f"URI table recursion too deep at {path!r}")
        table = self._table(table_key)
        if table is None:
            return
        for suffix, page_key in sorted(table.get("final", {}).items()):
            full = path + suffix
            if not include_single and full.startswith(SINGLE_PAGE_TREE) and full != SINGLE_PAGE_TREE:
                continue
            yield PageRef(full, page_key, other_cars, other_variant, variant_flag)
        for prefix, nxt in sorted(table.get("prefix", {}).items()):
            full = path + prefix
            if not include_single and full.startswith(SINGLE_PAGE_TREE):
                continue
            cars, variant, flag = other_cars, other_variant, variant_flag
            if isinstance(nxt, dict):
                next_key = nxt["key"]
                if "otherCars" in nxt:
                    cars = tuple(nxt["otherCars"])
                if "otherVariants" in nxt:
                    flag = True
                    variant = (nxt["otherVariants"] or [None])[0]
            else:
                next_key = nxt
            yield from self._walk(next_key, full, cars, variant, flag, include_single, depth + 1)

    # -- content ---------------------------------------------------------------
    def page_html(self, page: PageRef | str) -> str | None:
        key = page.key if isinstance(page, PageRef) else page
        raw = self.pages.get(key)
        return raw.decode("utf-8", "replace") if raw is not None else None

    def resolve_link(self, vehicle: Vehicle, code: str) -> str | None:
        """Turn a hyperlink25 code into a vehicle-relative page path (URL-encoded)."""
        table_key, remaining, result = vehicle.root_link_table, code, ""
        for _ in range(12):
            table = self._table(table_key)
            if table is None:
                return None
            final = table.get("final", {})
            if remaining in final:
                return result + final[remaining]
            for prefix, nxt in table.get("prefix", {}).items():
                if remaining.startswith(prefix):
                    table_key = nxt["linkTable"]
                    result += nxt["path"]
                    remaining = remaining[len(prefix):]
                    break
            else:
                return None
        raise RuntimeError(f"link table recursion too deep for {code!r}")

    def resolve_links(self, vehicle: Vehicle, html: str) -> str:
        def sub(m: re.Match) -> str:
            target = self.resolve_link(vehicle, m.group(1))
            return target if target is not None else "#missing-link"

        return HYPERLINK_RE.sub(sub, html)

    @staticmethod
    def image_ids(html: str) -> list[str]:
        return list(dict.fromkeys(IMAGE_RE.findall(html)))

    def image(self, image_id: str) -> bytes | None:
        if self.images is None:
            raise RuntimeError("images.mtbl not opened")
        return self.images.get("image_" + image_id)


# A cell copied into the rows/columns it spans is repeated in full up to this length, else
# shortened: the full text is on the cell's first row, the copy keeps the row readable alone.
SPAN_COPY_CHARS = 80


@dataclass
class _Cell:
    text: str
    rowspan: int = 1
    colspan: int = 1
    header: bool = False


class _Table:
    def __init__(self):
        self.rows: list[list[_Cell]] = []
        self.row_open = False
        self.cell: list[str] | None = None   # text parts of the open cell
        self.cell_attrs: tuple[int, int, bool] = (1, 1, False)
        self.thead = 0
        self.caption: list[str] = []
        self.caption_open = False


def _span(value: str | None) -> int:
    try:
        return max(1, min(int(str(value).strip()), 100))
    except (TypeError, ValueError):
        return 1


def _short(text: str) -> str:
    if len(text) <= SPAN_COPY_CHARS:
        return text
    cut = text[:SPAN_COPY_CHARS - 10].rsplit(" ", 1)[0]
    return f"{cut} …"


def _grid(rows: list[list[_Cell]]) -> list[list[tuple[_Cell, bool]]]:
    """Rows with rowspan/colspan expanded: (cell, is_copy) per column."""
    grid: list[list[tuple[_Cell, bool] | None]] = []
    for r, row in enumerate(rows):
        while len(grid) <= r:
            grid.append([])
        c = 0
        for cell in row:
            while c < len(grid[r]) and grid[r][c] is not None:
                c += 1
            for dr in range(cell.rowspan):
                while len(grid) <= r + dr:
                    grid.append([])
                line = grid[r + dr]
                for dc in range(cell.colspan):
                    while len(line) <= c + dc:
                        line.append(None)
                    line[c + dc] = (cell, bool(dr or dc))
            c += cell.colspan
    width = max((len(g) for g in grid), default=0)
    return [[x if x is not None else (_Cell(""), True) for x in g] + [(_Cell(""), True)] * (width - len(g)) for g in grid]


def _render_table(t: _Table) -> list[str]:
    """Markdown-style lines: header row + separator (when the table has one), then a line per
    row. Merged cells are written into every row/column they cover, so each row stands alone;
    a row that is one cell across the whole table (a group heading) stays one cell."""
    grid = [g for g in _grid(t.rows) if any(cell.text for cell, _ in g)]
    if not grid:
        return []
    width = len(grid[0])
    if width == 1:  # layout table, not data: keep the text as paragraphs
        return [g[0][0].text for g in grid if not g[0][1]]

    def esc(text: str) -> str:
        return text.replace("|", "/")

    n_head = 0
    while n_head < len(grid) - 1 and all(cell.header for cell, _ in grid[n_head]):
        n_head += 1
    lines = []
    if n_head:
        labels = []
        for c in range(width):
            parts: list[str] = []
            for g in grid[:n_head]:
                text = g[c][0].text
                if text and (not parts or parts[-1] != text):
                    parts.append(text)
            labels.append(esc(" / ".join(parts)))
        lines += ["| " + " | ".join(labels) + " |", "|" + "---|" * width]
    for g in grid[n_head:]:
        first = g[0][0]
        if first.colspan >= width and all(cell is first for cell, _ in g):
            lines.append(f"| {esc(first.text)} |")  # group heading row
            continue
        lines.append("| " + " | ".join(esc(_short(cell.text) if copy else cell.text) for cell, copy in g) + " |")
    return lines


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ol", "ul", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0
        self._pre = 0
        self._tables: list[_Table] = []

    def _sink(self) -> list[str] | None:
        """Where text goes: the open cell or caption of the innermost table, or the page.
        None: between a table's cells (whitespace in the markup only)."""
        if not self._tables:
            return self.parts
        t = self._tables[-1]
        if t.cell is not None:
            return t.cell
        return t.caption if t.caption_open else None

    def _emit(self, text: str) -> None:
        sink = self._sink()
        if sink is not None:
            sink.append(text)

    def _close_cell(self, t: _Table) -> None:
        if t.cell is None:
            return
        text = re.sub(r"\s+", " ", "".join(t.cell)).strip()
        rowspan, colspan, header = t.cell_attrs
        if not t.row_open:
            t.rows.append([])
            t.row_open = True
        t.rows[-1].append(_Cell(text, rowspan, colspan, header))
        t.cell = None

    def _close_table(self) -> None:
        t = self._tables.pop()
        self._close_cell(t)
        caption = re.sub(r"\s+", " ", "".join(t.caption)).strip()
        lines = _render_table(t)
        if self._tables:  # nested table: flatten into the outer cell
            inner = "; ".join(l.strip("| ").replace(" | ", ": ") for l in lines if not l.startswith("|---"))
            self._emit(f" {caption + ': ' if caption else ''}{inner} ")
        else:
            block = ([caption] if caption else []) + lines
            if block:
                self.parts.append("\n\n" + "\n".join(block) + "\n\n")

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self._pre += 1
        if tag in ("script", "style"):
            self._skip += 1
            return
        t = self._tables[-1] if self._tables else None
        if tag == "table":
            self._tables.append(_Table())
        elif t is not None and tag == "thead":
            t.thead += 1
        elif t is not None and tag == "caption":
            t.caption_open = True
        elif t is not None and tag == "tr":
            self._close_cell(t)
            t.rows.append([])
            t.row_open = True
        elif t is not None and tag in ("td", "th"):
            self._close_cell(t)
            a = dict(attrs)
            t.cell_attrs = (_span(a.get("rowspan")), _span(a.get("colspan")), tag == "th" or t.thead > 0)
            t.cell = []
        elif tag == "img":
            alt = dict(attrs).get("alt")
            self._emit(f" [image{': ' + alt if alt else ''}] ")
        elif tag in self.BLOCK:
            self._emit(" " if self._tables else "\n")

    def handle_endtag(self, tag):
        if tag == "pre" and self._pre:
            self._pre -= 1
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        t = self._tables[-1] if self._tables else None
        if tag == "table" and t is not None:
            self._close_table()
        elif t is not None and tag == "thead":
            self._close_cell(t)
            t.thead = max(0, t.thead - 1)
        elif t is not None and tag == "caption":
            t.caption_open = False
        elif t is not None and tag in ("td", "th"):
            self._close_cell(t)
        elif t is not None and tag == "tr":
            self._close_cell(t)
            t.row_open = False
        elif tag in self.BLOCK:
            self._emit(" " if self._tables else "\n")

    def handle_data(self, data):
        if not self._skip:
            # Source indentation/newlines are not content: collapse like a browser does.
            self._emit(data if self._pre and not self._tables else re.sub(r"\s+", " ", data))

    def close(self):
        super().close()
        while self._tables:  # unclosed tables in a fragment
            self._close_table()


def html_to_text(html: str) -> str:
    """Plain text for search/embedding. Tables become Markdown-style rows ('| a | b |'), with a
    '|---|' line under the header row and merged cells written into every row they cover."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    text = html_lib.unescape("".join(parser.parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
