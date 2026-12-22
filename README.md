# Lichess Learning

A Python project for creating chess study materials from Lichess games.

## Collect forced mates

Run in a Python 3.12 virtual environment. This example streams a small
[Lichess monthly archive](https://database.lichess.org/) and stops at the
first matching position.

```sh
python -m pip install -r requirements.txt
python collect_mates.py --month 2013-01 --mate 2 --pieces 17 --piece rook \
  --blunders 1 --speed blitz --min-rating 1500 --limit 1 > mates.jsonl
```

Replace `--month YYYY-MM` with `--pgn games.pgn.zst` or `--pgn games.pgn`
to reuse a local archive. Recent monthly archives can be many gigabytes.
Only the source and `--mate` are required. Run `python collect_mates.py --help`
for all options and `python -m unittest` for offline tests.

Each JSON line contains a unique position (FEN), a link to the game at
that position, a verified solution in SAN and UCI, ratings and quality metrics.
The solution can differ from what the players played.

- `--mate` counts attacking moves under best defense. The search checks
  shorter distances first and considers every defense to the proposed attack.
  Only standard games with a matching Lichess mate annotation and complete
  move evaluations (except the final checkmate) are considered.
- `--pieces` counts all pieces including kings at the start of the solution.
  `--piece` filters the piece moved on the last move of the returned line,
  after any promotion. Other equally short solutions or defenses may use
  different pieces. The collector reports one line per position.
- `--speed` matches the archive's Event category. Both players must meet
  `--min-rating`. Both ratings must be present.
- `--blunders` is the exact combined count over the whole game. A blunder
  costs at least `--blunder-cp` (default 300) centipawns. The script starts at
  zero, caps evaluations at ±1000, assigns mate the corresponding extreme,
  and counts only changes against the mover. These estimates can differ
  from Lichess's displayed statistics.
- Each player must average at most `--max-acpl` (default 40) centipawns lost.
  When the immediately preceding move was a blunder, its loss and move
  are excluded from that player's average. Each side needs at least one
  remaining move. Use `--origin blunder` for those positions, or
  `--origin performance --blunders 0` for games without blunders.
  The default accepts either origin.
- Longer mates can be expensive. The solver skips candidates exceeding
  `--nodes` (default 250000 per position) and prints a warning to stderr.

## Print A4 worksheets

Install the dependencies above, then render the collector's output.

```sh
python render_mates.py mates.jsonl -o practice.pdf
python render_mates.py mates.jsonl -o puzzles.pdf --per-page 8
```

Choose six boards in portrait (default, 74 mm each)
or eight in landscape (`--per-page 8`, 62 mm each).
Print on A4 at actual size (100%) in grayscale with automatic orientation.
Each board has White at the bottom. Above it, the puzzle description gives
the side to move and mate distance. The full clickable Lichess URL includes
the game ID and move number in half-moves. The PDF contains only puzzles.
