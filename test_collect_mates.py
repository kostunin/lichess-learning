import io
import unittest

import chess

from collect_mates import SearchLimit, analyse, arguments, games, solve


PGN = """[Event "Rated Blitz game"]
[Site "https://lichess.org/example1"]
[WhiteElo "1700"]
[BlackElo "1800"]
[Result "0-1"]

1. f3 { [%eval -0.30] } e5 { [%eval -0.10] } 2. g4?? { [%eval #-1] } Qh4# 0-1
"""


def collect(extra="", data=PGN):
    args = arguments(["--month", "2013-01", "--mate", "1", *extra.split()])
    return [row for game in games(io.StringIO(data), args) for row in analyse(game, args)]


class CollectorTests(unittest.TestCase):
    def test_blunder(self):
        row, = collect("--pieces 32 --piece queen --min-rating 1700 --speed blitz "
                       "--blunders 1 --origin blunder --max-acpl 30")
        self.assertEqual(row["uci"], ["d8h4"])
        self.assertEqual(row["adjusted_acpl"], {"white": 30, "black": 10})
        self.assertEqual(row["loss_cp"], 990)

    def test_rejections(self):
        for option in ("--pieces 31", "--piece rook", "--min-rating 1701", "--speed bullet",
                       "--blunders 0", "--max-acpl 29", "--origin performance"):
            with self.subTest(option=option):
                self.assertEqual(collect(option), [])
        self.assertEqual(collect(data=PGN.replace("[%eval -0.30]", "")), [])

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
