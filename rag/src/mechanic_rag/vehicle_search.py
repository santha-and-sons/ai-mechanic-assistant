"""Finding a vehicle from what someone types: used for LEMON's whole catalogue (catalogue.py,
280k vehicles) and for the vehicles already in the app (ask.Engine.find_vehicles).

Each word must match the start of a word of the make, model or trim, ignoring case and
punctuation. A 4-digit year ("2014"), a range ("2012-2015") or a short year ("'17") filters by
model year. On top of that, what people actually type is understood:

- words split or run together: "cr v", "f 150", "rav 4", "mazda3", "2500hd", "landrover" and
  "2017civic" all find what they mean (but "ranger" still does not find "Range Rover");
- nicknames: chevy, vw, merc/benz, caddy, olds, subie, 4x4 (4WD), manual/stick (standard), auto;
- when nothing matches, in this order: a bare 2-digit number is read as a year ("17 civic"); a
  word found nowhere is corrected to the nearest one ("camery" -> camry); a word that rules
  everything out ("corolla 2012 1.8", where LEMON lists no engine) is left out. Each of these
  says what it did in `note`, so the list never silently shows something else.

Results come model first: vehicles whose model is what was typed ("ford f150" -> F-150, before
"Cab & Chassis F150"), then models with newer years, newest first within a model.
"""

from __future__ import annotations

import bisect
import difflib
import re
from collections import defaultdict

import numpy as np

YEAR = re.compile(r"(19[5-9]\d|20[0-4]\d)")
ALIASES = {
    "chevy": ["chevrolet"], "chev": ["chevrolet"], "vw": ["volkswagen"], "merc": ["mercedes"], "benz": ["mercedes"],
    "mercedesbenz": ["mercedes"], "caddy": ["cadillac"], "olds": ["oldsmobile"], "subie": ["subaru"],
    "4x4": ["4wd"], "manual": ["standard"], "stick": ["standard"], "auto": ["automatic"], "petrol": ["gas"],
}
MODEL = "§"  # marks a model word: "c class" is a model starting with C
FILLER = {"and", "the", "series", "class", "with", "a", "of", "to", "from"}
SPEC = re.compile(r"\d+(\.\d+)?l?|[24]wd|awd|fwd|rwd|4x4|automatic|auto|standard|manual|stick|cvt|dct|gas|petrol|"
                  r"diesel|hybrid|electric|sedan|coupe|hatch(back)?|wagon|convertible|van|pickup|cab|crew|extra|"
                  r"regular|base|turbo|v6|v8|v10|i4|4cyl|6cyl|8cyl|hemi|ecoboost|coyote|duramax|cummins|powerstroke|"
                  r"vortec|tdi|ls|lt|hd|sport|lx|ex|se|le|xle|sr5|limited|touring")


def typo_distance(a: str, b: str) -> int:
    """Letters added, dropped, changed or swapped to turn a into b ("camery" -> "camry" is 1)."""
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


def digits_for_letters(w: str) -> str:
    """o, i and l typed for 0 and 1 beside a digit in a model code: "f-15o" -> "f-150", "fi50" -> "f150".
    Digits are never changed, so "f-250" can't turn into "f-150"."""
    chars, changed = list(w), True
    while changed:
        changed = False
        for k, ch in enumerate(chars):
            if ch in "oil" and any(0 <= j < len(chars) and chars[j].isdigit() for j in (k - 1, k + 1)):
                chars[k], changed = "0" if ch == "o" else "1", True
    return "".join(chars)


def squash(s: str) -> str:
    """Lower case, punctuation removed except decimal points ("CR-V" -> "crv", "2.5L" -> "2.5l")."""
    return re.sub(r"[^a-z0-9.]", "", s.lower()).strip(".")


def words_of(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,;()]+", text.lower().replace("&", " and ")) if w.strip(".")]


def tokens_of(words: list[str]) -> set[str]:
    """Each word as written, without punctuation, and its hyphen / slash parts ("nissan-datsun")."""
    out = set()
    for w in words:
        out |= {w, squash(w)}
        if "-" in w or "/" in w:
            out |= {squash(p) for p in re.split(r"[-/]", w)}
    return out - {""}


def pairs_of(words: list[str]) -> set[tuple[str, str]]:
    """Neighbouring words, for matching words typed together ("2500 HD" <- "2500hd"); after a short
    word, the next two as well, for model codes in three parts ("S 1000 RR" <- "s1000rr")."""
    seq = [s for s in (squash(w) for w in words if w != "and") if s]
    out = set(zip(seq, seq[1:]))
    out |= {(a, b + c) for a, b, c in zip(seq, seq[1:], seq[2:]) if len(a) <= 2 and any(ch.isdigit() for ch in b)}
    return out


class VehicleSearch:
    """entries: (years, make, model, trim) per vehicle; search() returns indexes into them."""

    def __init__(self, entries: list[tuple[tuple[str, ...], str, str, str]]):
        self.n = len(entries)
        self.entries = entries
        tok_rows: dict[str, list[int]] = defaultdict(list)
        pair_rows: dict[tuple[str, str], list[int]] = defaultdict(list)
        year_rows: dict[str, list[int]] = defaultdict(list)
        cache: dict[tuple[str, str], tuple[list[str], set[str]]] = {}  # trims repeat a lot
        seen: set[tuple[str, str]] = set()

        def split(text, model=""):
            if (text, model) not in cache:
                w = words_of(text)
                cache[(text, model)] = (w, tokens_of(w) | {MODEL + squash(x) for x in words_of(model)} - {MODEL})
            return cache[(text, model)]

        self.model_key = []
        self.names: set[str] = set()  # every word of a make or model name
        for i, (years, make, model, trim) in enumerate(entries):
            head, head_t = split(f"{make} {model}", model)
            tail, tail_t = split(trim)
            for t in head_t | tail_t:
                tok_rows[t].append(i)
            for p in pairs_of(head + tail):
                pair_rows[p].append(i)
            for y in years:
                year_rows[y].append(i)
            self.model_key.append((make, model))
            if (make, model) not in seen:
                seen.add((make, model))
                self.names |= {squash(w) for w in words_of(f"{make} {model}")}
        self.vocab = sorted(tok_rows)
        self.tok_rows = [np.array(tok_rows[t], dtype=np.int32) for t in self.vocab]
        by_first: dict[str, list[tuple[str, np.ndarray]]] = defaultdict(list)
        for (a, b), rows in pair_rows.items():
            by_first[a].append((b, np.array(rows, dtype=np.int32)))
        self.pairs = {a: (sorted(v, key=lambda x: x[0])) for a, v in by_first.items()}
        self.pair_keys = {a: [b for b, _ in v] for a, v in self.pairs.items()}
        self.year_rows = {y: np.array(r, dtype=np.int32) for y, r in year_rows.items()}
        self.newest = np.array([max((int(y) for y in e[0] if y.isdigit()), default=0) for e in entries], dtype=np.int32)
        self._words = [t for t in self.vocab if t.isalpha() and len(t) >= 3]

    # -- matching ----------------------------------------------------------------------------
    def _mask(self, rows: np.ndarray) -> np.ndarray:
        m = np.zeros(self.n, dtype=bool)
        m[rows] = True
        return m

    def _matching(self, g: str, joined: bool) -> np.ndarray | None:
        """Vehicles with a word starting with g (or, for words typed together, a pair of neighbouring
        words spelling it: "2500hd", "bmw3"); None when nothing matches."""
        m = None
        lo = bisect.bisect_left(self.vocab, g)
        hi = bisect.bisect_left(self.vocab, g + "￿")
        if hi > lo:
            m = self._mask(np.concatenate(self.tok_rows[lo:hi]))
        if joined or len(g) >= 3:
            for k in range(1, len(g)):
                a, rest = g[:k], g[k:]
                if a not in self.pairs or not (len(rest) >= 2 or rest[0].isdigit()):
                    continue  # "ranger" is not "range" + "r(over)"
                keys = self.pair_keys[a]
                plo = bisect.bisect_left(keys, rest)
                phi = bisect.bisect_left(keys, rest + "￿")
                if phi > plo:
                    pm = self._mask(np.concatenate([r for _, r in self.pairs[a][plo:phi]]))
                    m = pm if m is None else (m | pm)
        return m

    def _alts(self, w: str) -> set[str]:
        if w.startswith(MODEL):
            return {w}
        s = squash(w)
        return ({w, s} | set(ALIASES.get(s, []))) - {""}

    def _run(self, words: list[str], years: set[str]) -> tuple[np.ndarray, set[str]]:
        """Vehicles matching every word, words typed apart allowed to stand for one word ("cr v");
        the reading with the fewest words that finds anything wins. Returns (mask, spellings)."""
        start = np.zeros(self.n, dtype=bool)
        if years:
            for y in years:
                if y in self.year_rows:
                    start[self.year_rows[y]] = True
        else:
            start[:] = True
        n = len(words)
        if not n:
            return start, set()
        alts = [self._alts(w) for w in words]
        span: dict[tuple[int, int], np.ndarray | None] = {}
        spelt: set[str] = set()
        for i in range(n):
            for j in range(i + 1, min(n, i + 3) + 1):
                if j - i == 1:
                    forms = alts[i]
                else:  # typed apart: join them
                    forms = {""}
                    for a in alts[i:j]:
                        forms = {f + squash(x) for f in forms for x in a}
                m = None
                for f in forms:
                    fm = self._matching(f, joined=j - i > 1)
                    if fm is not None:
                        m = fm if m is None else (m | fm)
                        spelt.add(f if f.startswith(MODEL) else squash(f))
                span[(i, j)] = m
        if all(len(squash(w)) >= 3 or w.startswith(MODEL) for w in words):
            r = start.copy()
            for i in range(n):
                m = span[(i, i + 1)]
                r = r & m if m is not None else np.zeros(self.n, dtype=bool)
            if r.any():
                return r, spelt
        # reach[k][j]: vehicles matching words[:j] read as k words
        reach: list[dict[int, np.ndarray]] = [{0: start}]
        for k in range(1, n + 1):
            row: dict[int, np.ndarray] = {}
            for i, m0 in reach[k - 1].items():
                for j in range(i + 1, min(n, i + 3) + 1):
                    m = span[(i, j)]
                    if m is None:
                        continue
                    r = m0 & m
                    if r.any():
                        row[j] = row[j] | r if j in row else r
            reach.append(row)
            if n in row:
                return row[n], spelt
            if not row:
                break
        return np.zeros(self.n, dtype=bool), spelt

    def _known(self, w: str) -> bool:
        return any(self._matching(f, joined=False) is not None for f in self._alts(w))

    # -- the search ----------------------------------------------------------------------------
    @staticmethod
    def parse(query: str) -> tuple[list[str], set[str], list[str]]:
        """(words, years, bare 2-digit numbers that might be years)."""
        years: set[str] = set()
        words: list[str] = []
        q = query.lower().replace("–", "-").replace("’", "'")
        q = re.sub(r"\b((?:19|20)\d\d)(?=[a-z])", r"\1 ", q)  # "2017civic"
        q = re.sub(r"\b(\d{4})\s*(?:to|-)\s*(\d{4})\b", r"\1-\2", q)  # "2010 to 2015"
        q = re.sub(r"\b([a-z0-9]{1,3})[- ]?(class|series)\b", lambda m: MODEL + m[1], q)  # "c class", "3 series"
        for w in q.split()[:12]:
            w = w.strip(",.;")
            span = re.fullmatch(r"(\d{4})-(\d{4})", w)
            short = re.fullmatch(r"'(\d\d)", w)
            if span and YEAR.fullmatch(span[1]) and YEAR.fullmatch(span[2]):
                years |= {str(y) for y in range(int(span[1]), int(span[2]) + 1)}
            elif YEAR.fullmatch(w):
                years.add(w)
            elif re.search(r"\d", w) and YEAR.fullmatch(digits_for_letters(w)):  # "2o16", "2oo8"
                years.add(digits_for_letters(w))
            elif short:
                years.add(("20" if int(short[1]) < 30 else "19") + short[1])
            elif w and w != "&":
                words.append(w)
        maybe = [w for w in words if re.fullmatch(r"\d\d", w)]
        return words, years, maybe

    def search(self, query: str) -> tuple[list[int], str]:
        """(matching entries, best first; a note when the words were read loosely, else "")."""
        words, years, maybe = self.parse(query)
        if not words and not years:
            return [], ""
        mask, spelt = self._run(words, years)
        note = ""
        if not mask.any() and maybe:  # "17 civic"
            w2 = [w for w in words if w not in maybe]
            y2 = years | {("20" if int(w) < 30 else "19") + w for w in maybe}
            m2, s2 = self._run(w2, y2)
            if m2.any():
                mask, spelt, words, years = m2, s2, w2, y2
                note = "Read " + ", ".join(f"“{w}” as {('20' if int(w) < 30 else '19') + w}" for w in maybe) + "."
        if not mask.any():  # a word found nowhere: the nearest real word ("camery" -> camry)
            fixed = list(words)
            for k, w in enumerate(words):
                if w.isalpha() and len(w) >= 3 and not self._known(w):
                    # A slip of one letter (two in a long word), so a model LEMON lacks isn't turned
                    # into a different word: "prado" is not "pro", "navara" is not "navajo".
                    limit = 1 if len(w) <= 6 else 2
                    near = difflib.get_close_matches(w, [x for x in self._words if x[0] == w[0]], n=5, cutoff=0.75)
                    near = [x for x in near if typo_distance(w, x) <= limit]
                    if near:
                        fixed[k] = min(near, key=lambda x: typo_distance(w, x))
                elif any(ch.isdigit() for ch in w) and not self._known(w):
                    alt = digits_for_letters(w)
                    if alt != w and self._known(alt):
                        fixed[k] = alt
            if fixed != words:
                m2, s2 = self._run(fixed, years)
                if m2.any():
                    mask, spelt = m2, s2
                    note = "Showing results for “" + " ".join(fixed) + "”."
                    words = fixed
        if not mask.any() and len(words) > 1:
            # A detail that rules everything out ("corolla 2012 1.8": LEMON lists no engine for it) is
            # left out. Never a make or model name, or a word found nowhere: "nissan navara" stays
            # empty rather than listing every Nissan, because LEMON has no Navara.
            def droppable(w):
                if w in FILLER or SPEC.fullmatch(w):
                    return True
                return self._known(w) and not ({w, squash(w)} & self.names)

            order = [w for w in words if w in FILLER] + [w for w in reversed(words) if w not in FILLER and droppable(w)]
            for w in dict.fromkeys(order):
                rest = [x for x in words if x != w]
                if not [x for x in rest if x not in FILLER]:
                    continue
                m2, s2 = self._run(rest, years)
                if m2.any():
                    mask, spelt = m2, s2
                    note = f"Nothing listed matches “{w}”, so it was left out."
                    break
        hits = np.flatnonzero(mask)
        return self._rank(hits, spelt), note

    def _rank(self, hits: np.ndarray, spelt: set[str]) -> list[int]:
        """Model typed first, then models with the newest years, then newest first."""
        newest_model: dict[tuple[str, str], int] = {}
        for i in hits:
            k = self.model_key[i]
            newest_model[k] = max(newest_model.get(k, 0), int(self.newest[i]))

        firsts = {w[len(MODEL):] for w in spelt if w.startswith(MODEL)}

        def tier(make: str, model: str) -> int:
            if squash(model.replace(" ", "")) in spelt:
                return 0
            mw = [squash(w) for w in words_of(model)]
            if any(w in spelt for w in mw) or (mw and any(mw[0].startswith(f) for f in firsts)):
                return 1
            return 2

        tiers = {k: tier(*k) for k in newest_model}

        def key(i):
            make, model = self.model_key[i]
            return (tiers[(make, model)], -newest_model[(make, model)], make, model, -int(self.newest[i]),
                    self.entries[i][3])

        return sorted((int(i) for i in hits), key=key)
