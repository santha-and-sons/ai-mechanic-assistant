"""Tables: merged cells expanded into every row, and chunks that start inside a table repeat
its title, header row and group heading, so no row loses its column names."""

import re
import unittest

from mechanic_rag.ingest import split_text
from mechanic_rag.lemon.reader import html_to_text

TORQUE = ("<p>TIGHTENING TORQUE</p><table><thead><tr><th rowspan='2'>Item</th><th colspan='2'>Torque</th></tr>"
          "<tr><th>N·m</th><th>ft·lb</th></tr></thead><tbody>"
          "<tr><td>Caliper bolt</td><td>107</td><td>79</td></tr>"
          "<tr><td colspan='3'><b>Rear</b></td></tr>"
          "<tr><td rowspan='2'>Hub nut</td><td>2WD: 200</td><td>148</td></tr>"
          "<tr><td>4WD: 250</td><td>184</td></tr></tbody></table><p>After the table.</p>")


def labour_html(n_groups: int, rows_per_group: int) -> str:
    rows = []
    for g in range(n_groups):
        rows.append(f"<tr><td colspan='3'><b>Combination Procedure:</b> OPERATION {g}: Replace:</td></tr>")
        rows += [f"<tr><td>Variant {g}.{r} with a fairly long description of where it applies</td>"
                 f"<td>{g}.{r}</td><td>B</td></tr>" for r in range(rows_per_group)]
    return ("<p>LABOR TIMES</p><table><thead><tr><th>Applies To</th><th>Standard Hours</th><th>Skill Level</th></tr>"
            "</thead><tbody>" + "".join(rows) + "</tbody></table>")


class RenderTest(unittest.TestCase):
    def test_header_rows_and_merged_cells(self):
        lines = html_to_text(TORQUE).splitlines()
        self.assertEqual(lines[0], "TIGHTENING TORQUE")
        table = lines[2:8]
        self.assertEqual(table, [
            "| Item | Torque / N·m | Torque / ft·lb |",
            "|---|---|---|",
            "| Caliper bolt | 107 | 79 |",
            "| Rear |",
            "| Hub nut | 2WD: 200 | 148 |",
            "| Hub nut | 4WD: 250 | 184 |",   # row-spanning cell written on both rows
        ])
        self.assertIn("After the table.", lines)

    def test_long_spanned_cell_is_shortened_in_copies(self):
        long = "VERIFY IF MALFUNCTION INCLUDES HARD ENGINE STARTING and a lot more text after that point"
        html = (f"<table><tr><th>Step</th><th>Check</th><th>Result</th></tr>"
                f"<tr><td rowspan='2'>1</td><td rowspan='2'>{long}</td><td>Yes</td></tr><tr><td>No</td></tr></table>")
        rows = html_to_text(html).splitlines()[2:]
        self.assertEqual(rows[0], f"| 1 | {long} | Yes |")
        self.assertTrue(rows[1].startswith("| 1 | VERIFY IF MALFUNCTION") and rows[1].endswith(" … | No |"), rows[1])

    def test_layout_and_nested_tables(self):
        self.assertEqual(html_to_text("<table><tr><td><p>Only text</p></td></tr></table>"), "Only text")
        text = html_to_text("<table><tr><td>HONDA:</td><td>All <table><tr><td>a</td><td>b</td></tr></table></td></tr></table>")
        self.assertEqual(text, "| HONDA: | All a: b |")

    def test_pipes_in_cells_do_not_break_rows(self):
        self.assertEqual(html_to_text("<table><tr><td>A|B</td><td>1</td></tr></table>"), "| A/B | 1 |")


class SplitTest(unittest.TestCase):
    def test_every_piece_of_a_long_table_has_title_header_and_group(self):
        pieces = split_text(html_to_text(labour_html(6, 8)), size=700, overlap=100)
        self.assertGreater(len(pieces), 3)
        for p in pieces:
            lines = p.splitlines()
            self.assertIn("| Applies To | Standard Hours | Skill Level |", lines, p)
            rows = [l for l in lines if l.startswith("| Variant")]
            for row in rows:  # each row sits under its own operation's group heading
                g = re.match(r"\| Variant (\d+)", row).group(1)
                heading = [l for l in lines[:lines.index(row)] if l.startswith("| Combination Procedure")][-1]
                self.assertIn(f"OPERATION {g}:", heading)
            self.assertLessEqual(len(p), 700)
        self.assertTrue(pieces[1].startswith("LABOR TIMES (continued)\n| Applies To"))

    def test_rows_are_never_cut(self):
        text = html_to_text(labour_html(4, 10))
        rows = {l for l in text.splitlines() if l.startswith("| Variant")}
        seen = set()
        for p in split_text(text, size=600, overlap=100):
            for l in p.splitlines():
                if l.startswith("| Variant"):
                    self.assertIn(l, rows)
                    seen.add(l)
        self.assertEqual(seen, rows)

    def test_prose_still_overlaps_and_short_text_is_one_piece(self):
        self.assertEqual(split_text("short"), ["short"])
        paras = "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(6))
        pieces = split_text(paras, size=700, overlap=100)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= 700 for p in pieces))
        self.assertIn("word", pieces[1].split("\n\n")[0])  # carried tail of the previous piece

    def test_table_title_moves_with_its_table(self):
        text = ("Intro " + "x " * 300 + "\n\nTIGHTENING TORQUE\n\n"
                + html_to_text(TORQUE).split("\n\n", 1)[1])
        pieces = split_text(text, size=650, overlap=0)
        torque = [p for p in pieces if "| Item |" in p][0]
        self.assertTrue(torque.startswith("TIGHTENING TORQUE\n\n| Item"), torque)

    def test_huge_row_is_split_with_its_header(self):
        html = ("<table><tr><th>Step</th><th>Action</th></tr><tr><td>1</td><td>a</td></tr>"
                f"<tr><td>2</td><td>{'check the connector ' * 80}</td></tr></table>")
        pieces = split_text(html_to_text(html), size=500, overlap=50)
        self.assertGreater(len(pieces), 2)
        for p in pieces[1:]:
            self.assertTrue(p.startswith("| Step | Action |\n|---|---|\n"), p[:80])
            self.assertLessEqual(len(p), 500)


if __name__ == "__main__":
    unittest.main()
