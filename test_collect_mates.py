import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import chess
import zstandard

from mates import SearchLimit, analyse, arguments, games, main, solve


PGN = """[Event "Rated Blitz game"]
[Site "https://lichess.org/example1"]
[WhiteElo "1700"]
[BlackElo "1800"]
[Result "0-1"]

1. f3 { [%eval -0.30] } e5 { [%eval -0.10] } 2. g4?? { [%eval #-1] } Qh4# 0-1
"""


def collect(extra="", data=PGN):
    args = arguments(["mates", "--month", "2013-01", "--mate", "1", *extra.split()])
    return [row for game in games(io.StringIO(data), args) for row in analyse(game, args)]


class CollectorTests(unittest.TestCase):
    def test_blunder(self):
        row, = collect("--min-pieces 32 --max-pieces 32 --piece queen --min-rating 1700 --speed blitz "
                       "--blunders 1 --origin blunder --max-acpl 30")
        self.assertEqual(row["uci"], ["d8h4"])
        self.assertEqual(row["adjusted_acpl"], {"white": 30, "black": 10})
        self.assertEqual(row["loss_cp"], 990)

    def test_rejections(self):
        for option in ("--max-pieces 31", "--piece rook", "--min-rating 1701", "--speed bullet",
                       "--blunders 0", "--max-acpl 29", "--origin performance"):
            with self.subTest(option=option):
                self.assertEqual(collect(option), [])
        self.assertEqual(collect(data=PGN.replace("[%eval -0.30]", "")), [])

    def test_piece_range(self):
        row, = collect("--min-pieces 31")
        self.assertEqual(row["pieces"], 32)
        for option in ("--min-pieces 2", "--max-pieces 33", "--min-pieces 18 --max-pieces 17"):
            with self.subTest(option=option), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                collect(option)

    def test_performance(self):
        data = PGN.replace("-0.30", "0").replace("-0.10", "-9.90")
        row, = collect("--origin performance --blunders 0", data)
        self.assertFalse(row["trigger_blunder"])

    def test_exact_distance(self):
        board = chess.Board("2r2rk1/4ppbp/1R6/p4Q2/P1P5/4P1P1/3q1PBP/7K b - - 0 26")
        line = solve(board, 2, 10000)
        self.assertEqual(len(line), 3)
        self.assertIsNone(solve(board, 3, 10000))
        for move in line:
            board.push(move)
        self.assertTrue(board.is_checkmate())

    def test_escape_and_budget(self):
        board = chess.Board()
        self.assertIsNone(solve(board, 2, 10000))
        with self.assertRaises(SearchLimit):
            solve(board, 2, 5)
        self.assertEqual(board, chess.Board())


class CacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.messages = io.StringIO()
        self.enterContext(redirect_stderr(self.messages))
        self.options = ["--cache-dir", folder.name, "--mate", "1"]
        self.month = ["--month", "2013-01"]

    def run_cli(self, *options):
        with redirect_stdout(io.StringIO()) as output:
            main(["mates", *self.options, *options])
        return output.getvalue()

    def response(self, data=PGN):
        raw = io.BytesIO(zstandard.ZstdCompressor().compress(data.encode()))
        raw.headers = {"Content-Length": str(len(raw.getvalue()))}
        return raw

    @patch("mates.urlopen")
    def test_reuse_and_refresh(self, download):
        download.return_value = self.response()
        first = self.run_cli(*self.month)
        self.assertEqual(json.loads(first)["uci"], ["d8h4"])
        self.assertEqual(self.run_cli(*self.month, "--piece", "rook"), "")
        download.assert_called_once()
        pdf = self.root / "mates.pdf"
        with patch("mates.source", side_effect=AssertionError):
            self.run_cli(*self.month, "--pdf", str(pdf), "--per-page", "8")
            self.assertEqual(self.run_cli(*self.month, "--piece", "rook"), "")
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        download.return_value = self.response(PGN.replace("example1", "example2"))
        refreshed = self.run_cli(*self.month, "--refresh")
        self.assertIn("example2", refreshed)
        self.assertEqual(self.run_cli(*self.month), refreshed)
        self.assertEqual(download.call_count, 2)

    @patch("mates.urlopen")
    def test_incomplete_download(self, download):
        download.return_value = self.response()
        download.return_value.headers["Content-Length"] = "9999"
        with self.assertRaisesRegex(OSError, "Incomplete download"):
            self.run_cli(*self.month)
        self.assertFalse(any(p.is_file() for p in self.root.rglob("*")))

    @patch("mates.urlopen")
    def test_bypass(self, download):
        download.return_value = self.response()
        self.assertTrue(self.run_cli(*self.month, "--no-cache"))
        self.assertFalse(list(self.root.iterdir()))

    @patch("mates.urlopen")
    def test_terminal_progress_and_quiet_cache_hit(self, download):
        download.return_value = self.response()
        self.messages.isatty = lambda: True
        first = self.run_cli(*self.month)
        self.assertEqual(json.loads(first)["uci"], ["d8h4"])
        self.assertIn("Download:", self.messages.getvalue())
        self.assertIn("Scan:", self.messages.getvalue())
        pdf = self.root / "worksheet.pdf"
        self.run_cli(*self.month, "--pdf", str(pdf))
        self.assertIn("Using cached collection", self.messages.getvalue())
        self.assertIn("Render PDF:", self.messages.getvalue())
        with redirect_stderr(io.StringIO()) as quiet, patch("mates.source", side_effect=AssertionError):
            self.assertEqual(self.run_cli(*self.month, "--quiet"), first)
            self.assertEqual(quiet.getvalue(), "")

    def test_one_position_per_game_before_limit(self):
        path = self.root / "games.pgn"
        first = PGN.replace("Qh4#", "Nc6 { [%eval 0] } 3. a3 { [%eval #-1] } Qh4#")
        second = PGN.replace("example1", "example2").replace("f3", "f4")
        path.write_text(first + "\n" + second)
        options = ["--pgn", str(path), "--max-acpl", "1000", "--limit", "2"]

        def links(*extra):
            return [json.loads(line)["url"] for line in self.run_cli(*options, *extra).splitlines()]

        self.assertEqual(len(links("--allow-same-game", "--limit", "1")), 1)
        self.assertEqual(links("--allow-same-game"),
                         ["https://lichess.org/example1#3", "https://lichess.org/example1#5"])
        self.assertEqual(links(),
                         ["https://lichess.org/example1#3", "https://lichess.org/example2#3"])

    def test_local_changes_and_limit(self):
        path = self.root / "games.pgn"
        path.write_text(PGN)
        local = ["--pgn", str(path)]
        self.assertTrue(self.run_cli(*local))
        self.assertTrue(self.run_cli(*local, "--limit", "1"))
        path.write_text("")
        self.assertEqual(self.run_cli(*local), "")
        self.assertEqual(len(list((self.root / "collections").glob("*.jsonl"))), 3)
