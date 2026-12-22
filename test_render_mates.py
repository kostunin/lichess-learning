import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mates import arguments, caption, collection_path, main, puzzle, render


class WorksheetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "worksheet.pdf"
        self.row = json.dumps({
            "fen": "2r2rk1/4ppbp/1R6/p4Q2/P1P5/4P1P1/3q1PBP/7K b - - 0 26",
            "mate": 2, "url": "https://lichess.org/Ab12Cd34#51",
        }) + "\n"

    def test_captions(self):
        self.assertEqual(caption(False, 2, "EN", False), "Black to move and mate in 2")
        self.assertEqual(caption(True, 1, "EN", True), "WHITE TO MOVE. MATE IN 1")
        self.assertEqual(caption(True, 3, "RU", False), "Ход белых. Мат в 3")
        self.assertEqual(caption(False, 2, "RU", True), "ХОД ЧЁРНЫХ. МАТ В 2")

    def test_language_and_kids_reuse_collection(self):
        base = ["mates", "--month", "2013-01", "--mate", "2", "-o", str(self.output)]
        options = arguments([*base, "--lang", "ru", "--kids"])
        self.assertEqual(options.lang, "RU")
        self.assertTrue(options.kids)
        self.assertEqual(collection_path(arguments(base)), collection_path(options))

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

    def test_render_history(self):
        src = self.output.with_suffix(".jsonl")
        duplicate = self.row.replace("0 26", "1 35").replace("Ab12Cd34", "abcdefgh")
        other = self.row.replace("4ppbp", "5pbp").replace("Ab12Cd34", "12345678")
        src.write_text(self.row + duplicate + other)
        args = ["mates", "--jsonl", str(src), "--cache-dir", str(src.parent),
                "-o", str(self.output), "--cache-render", "-q"]
        with patch("mates.Canvas.save", side_effect=OSError):
            with self.assertRaises(OSError):
                main(args)
        with patch("mates.puzzle", wraps=puzzle) as draw:
            main([*args, "--limit", "1"])
            main([*args, "--per-page", "8", "--kids"])
            saved = self.output.read_bytes()
            main(args)
            self.assertEqual(self.output.read_bytes(), saved)
            self.assertEqual([(call.args[1], call.args[5]) for call in draw.call_args_list],
                             [(0, "01   Black to move and mate in 2"),
                              (0, "02   BLACK TO MOVE. MATE IN 2")])
        self.assertIn(b"12345678", saved)
        self.assertNotIn(b"abcdefgh", saved)

    def test_shared_render_cache_file(self):
        root = self.output.parent
        src = root / "positions.jsonl"
        src.write_text(self.row + self.row.replace("4ppbp", "5pbp"))
        history = root / "synced" / "series.sqlite3"
        args = ["mates", "--jsonl", str(src), "--limit", "1", "-q",
                "--render-cache-file", str(history)]
        with patch("mates.puzzle", wraps=puzzle) as draw:
            for device in ("one", "two"):
                main([*args, "--cache-dir", str(root / device), "-o", str(root / f"{device}.pdf")])
                self.assertFalse((root / device / "render.sqlite3").exists())
            self.assertEqual([call.args[5][:2] for call in draw.call_args_list], ["01", "02"])
        self.assertTrue(history.is_file())

    def test_bad_input(self):
        for data, message in [("", "no positions"), (self.row + "{}", "line 2")]:
            with self.assertRaisesRegex(ValueError, message):
                render(io.StringIO(data), self.output)
            self.assertFalse(self.output.exists())
