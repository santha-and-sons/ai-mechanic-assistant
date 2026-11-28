"""Tests for the MTBL and LEMON readers against a small synthetic MTBL file."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from mechanic_rag.lemon.mtbl import COMPRESSION_NONE, COMPRESSION_ZLIB, MAGIC_V2, LocalFile, MtblReader
from mechanic_rag.lemon.reader import LemonReader, Vehicle, html_to_text


def varint(n: int) -> bytes:
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def encode_block(entries: list[tuple[bytes, bytes]], restart_interval: int = 2) -> bytes:
    """LevelDB-style block with prefix compression and restart points."""
    body, restarts, prev = bytearray(), [], b""
    for i, (key, value) in enumerate(entries):
        if i % restart_interval == 0:
            restarts.append(len(body))
            shared = 0
        else:
            shared = 0
            while shared < min(len(prev), len(key)) and prev[shared] == key[shared]:
                shared += 1
        body += varint(shared) + varint(len(key) - shared) + varint(len(value)) + key[shared:] + value
        prev = key
    for r in restarts:
        body += struct.pack("<I", r)
    return bytes(body + struct.pack("<I", len(restarts)))


def write_mtbl(path: Path, items: dict[bytes, bytes], *, per_block: int = 3, compression: int = COMPRESSION_ZLIB) -> None:
    keys = sorted(items)
    out, index = bytearray(), []
    for start in range(0, len(keys), per_block):
        chunk = [(k, items[k]) for k in keys[start : start + per_block]]
        block = encode_block(chunk)
        stored = zlib.compress(block) if compression == COMPRESSION_ZLIB else block
        index.append((chunk[-1][0], len(out)))
        out += varint(len(stored)) + b"\0\0\0\0" + stored
    index_offset = len(out)
    index_block = encode_block([(k, varint(off)) for k, off in index])
    out += varint(len(index_block)) + b"\0\0\0\0" + index_block
    trailer = struct.pack("<9Q", index_offset, 8192, compression, len(keys), len(index), index_offset, 0, 0, 0)
    trailer = trailer.ljust(508, b"\0") + struct.pack("<I", MAGIC_V2)
    path.write_bytes(bytes(out) + trailer)


class MtblReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.items = {f"key_{i:03d}".encode(): f"value-{i}".encode() * (i % 5 + 1) for i in range(50)}
        self.path = Path(self.tmp.name) / "t.mtbl"

    def tearDown(self):
        self.tmp.cleanup()

    def _reader(self, **kw):
        write_mtbl(self.path, self.items, **kw)
        return MtblReader(LocalFile(self.path), use_disk_cache=False)

    def test_get_every_key_and_misses(self):
        for compression in (COMPRESSION_ZLIB, COMPRESSION_NONE):
            r = self._reader(compression=compression)
            self.assertEqual(r.meta.count_entries, 50)
            for k, v in self.items.items():
                self.assertEqual(r.get(k), v)
            self.assertIsNone(r.get(b"key_0005"))  # between two keys
            self.assertIsNone(r.get(b"aaa"))       # before first
            self.assertIsNone(r.get(b"zzz"))       # after last

    def test_iteration(self):
        r = self._reader()
        self.assertEqual([k for k, _ in r.iter_from(b"")], sorted(self.items))
        self.assertEqual([k for k, _ in r.iter_prefix("key_04")], [f"key_04{i}".encode() for i in range(10)])
        self.assertEqual(next(r.iter_from(b"key_0105"))[0], b"key_011")


class LemonReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tables = {
            "uri_table_root_v1": {
                "final": {"": "html_root_v1", "Repair%20and%20Diagnosis/": "html_act_split_tree_x"},
                "prefix": {
                    "Repair%20and%20Diagnosis/": "uri_table_act_v1",
                    "Repair%20and%20Diagnosis%20%28Single%20Page%29/": "uri_table_single_v1",
                },
            },
            "uri_table_act_v1": {
                "final": {"Brakes/Front%20Pad/": "html_s_A1_aaa"},
                "prefix": {
                    "Labor%20Times/Other%20Variant/": {"key": "uri_table_labor", "otherVariants": ["Base"]},
                    "External%20Pages/": "uri_table_ext_root",
                },
            },
            "uri_table_ext_root": {
                "final": {},
                "prefix": {
                    "Other/": {"key": "uri_table_ext", "otherCars": ["2010 Other Car"], "numOtherCars": 1},
                    "Different%20variant/": {"key": "uri_table_ext_variant", "otherVariants": ["4.3L"]},
                },
            },
            "uri_table_single_v1": {"final": {"Brakes/": "html_conglomerate"}, "prefix": {}},
            "uri_table_labor": {"final": {"Brakes/": "html_labor_detail_1"}, "prefix": {}},
            "uri_table_ext": {"final": {"Engine/": "html_s_A2_bbb"}, "prefix": {}},
            "uri_table_ext_variant": {"final": {"Ignition/": "html_s_A3_ccc"}, "prefix": {}},
            "link_table_root_v1": {
                "final": {"X1": "Brakes/Front%20Pad/"},
                "prefix": {"Y": {"linkTable": "link_table_y", "path": "Repair%20and%20Diagnosis/"}},
            },
            "link_table_y": {"final": {"2": "Brakes/Front%20Pad/"}, "prefix": {}},
        }
        items = {k.encode(): json.dumps(v).encode() for k, v in tables.items()}
        items[b"html_s_A1_aaa"] = (
            b'<div><p>Check pad thickness.</p><img src="/images25/G1"><table><tr><td>Limit</td>'
            b'<td>1.5 mm</td></tr></table><a href="hyperlink25(Y2)">see</a></div>'
        )
        path = Path(self.tmp.name) / "pages.mtbl"
        write_mtbl(path, items)
        self.lemon = LemonReader(MtblReader(LocalFile(path), use_disk_cache=False))
        self.vehicle = Vehicle("Make", ("2010",), "Model", "Trim", "/Make/2010/Model%20Trim/", "uri_table_root_v1", "link_table_root_v1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_walk_skips_single_page_tree_and_marks_other_pages(self):
        pages = {p.path: p for p in self.lemon.walk(self.vehicle)}
        self.assertNotIn("Repair%20and%20Diagnosis%20%28Single%20Page%29/Brakes/", pages)
        pad = pages["Repair%20and%20Diagnosis/Brakes/Front%20Pad/"]
        self.assertEqual((pad.kind, pad.title, pad.applies_to_vehicle), ("article", "Front Pad", True))
        labor = pages["Repair%20and%20Diagnosis/Labor%20Times/Other%20Variant/Brakes/"]
        self.assertTrue(labor.applies_to_vehicle and labor.from_other_variant)
        self.assertEqual(labor.other_variant, "Base")
        ext = pages["Repair%20and%20Diagnosis/External%20Pages/Other/Engine/"]
        self.assertFalse(ext.applies_to_vehicle)
        self.assertEqual(ext.other_cars, ("2010 Other Car",))
        # another engine/trim reached only through links: not this vehicle's page
        ext_variant = pages["Repair%20and%20Diagnosis/External%20Pages/Different%20variant/Ignition/"]
        self.assertTrue(ext_variant.from_other_variant)
        self.assertFalse(ext_variant.applies_to_vehicle)

    def test_links_images_and_text(self):
        self.assertEqual(self.lemon.resolve_link(self.vehicle, "X1"), "Brakes/Front%20Pad/")
        self.assertEqual(self.lemon.resolve_link(self.vehicle, "Y2"), "Repair%20and%20Diagnosis/Brakes/Front%20Pad/")
        self.assertIsNone(self.lemon.resolve_link(self.vehicle, "nope"))
        html = self.lemon.page_html("html_s_A1_aaa")
        self.assertIn('href="Repair%20and%20Diagnosis/Brakes/Front%20Pad/"', self.lemon.resolve_links(self.vehicle, html))
        self.assertEqual(self.lemon.image_ids(html), ["G1"])
        text = html_to_text(html)
        self.assertIn("Check pad thickness.", text)
        self.assertIn("| Limit | 1.5 mm |", text.splitlines())

    def test_table_rows_stay_on_one_line(self):
        html = ("<table><tr><th><p>Item</p></th><th><p>Front</p></th></tr>"
                "<tr><td><p>Camber</p></td><td><div>-0.5°</div><div>±0.6°</div></td></tr></table><p>After</p>")
        lines = html_to_text(html).splitlines()
        self.assertEqual(lines[:3], ["| Item | Front |", "|---|---|", "| Camber | -0.5° ±0.6° |"])
        self.assertIn("After", lines)


if __name__ == "__main__":
    unittest.main()
