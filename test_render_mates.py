import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from render_mates import render


class WorksheetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "worksheet.pdf"
        self.row = json.dumps({
            "fen": "2r2rk1/4ppbp/1R6/p4Q2/P1P5/4P1P1/3q1PBP/7K b - - 0 26",
            "mate": 2, "url": "https://lichess.org/Ab12Cd34#51",
        }) + "\n"

    def test_position_link(self):
        render(io.StringIO(self.row), self.output)
        self.assertIn(b"https://lichess.org/Ab12Cd34#51", self.output.read_bytes())

    def test_pagination(self):
        for count, per_page, pages in [
            (6, 6, 1), (7, 6, 2), (30, 6, 5), (8, 8, 1), (9, 8, 2),
        ]:
            with self.subTest(count=count):
                render(io.StringIO(self.row * count), self.output, per_page)
                data = self.output.read_bytes()
                self.assertTrue(data.startswith(b"%PDF-"))
                self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", data)), pages)

    def test_bad_input(self):
        for data, message in [("", "no positions"), (self.row + "{}", "line 2")]:
            with self.assertRaisesRegex(ValueError, message):
                render(io.StringIO(data), self.output)
            self.assertFalse(self.output.exists())
