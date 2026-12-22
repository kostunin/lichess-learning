# Lichess Learning

A Python project for creating chess study materials from Lichess games.

## Collect forced mates

Activate a Python 3.12 virtual environment and install the CLI from the project root. This example downloads a small
[Lichess monthly archive](https://database.lichess.org/) and stops at the
first matching position.

```sh
python -m pip install -e .
lichess-training mates --month 2013-01 --mate 2 --pieces 17 --piece rook \
  --blunders 1 --speed blitz --min-rating 1500 --limit 1 > mates.jsonl
```

Replace `--month YYYY-MM` with `--pgn games.pgn.zst` or `--pgn games.pgn`
to reuse a local archive. Recent monthly archives can be many gigabytes.
Only the source and `--mate` are required. Run `lichess-training mates --help`
for all options and `python -m unittest` for offline tests.

In a terminal, progress bars show download and scan sizes, the number of
selected positions and PDF rendering progress. The scan measures bytes read
and can stop early at `--limit`. Status messages and bars go to stderr, so
redirecting stdout produces clean JSONL. Use `-q` or `--quiet` to hide progress
and cache messages. Warnings and errors remain visible.

## Cache

By default, the first run downloads the **entire compressed monthly archive**
to `.mates-cache/raw/` before analysis, even with `--limit 1`. Change filters
to reuse this download. Local PGNs are read in place.

Completed selections, including empty results, are saved as JSONL under
`.mates-cache/collections/`. Repeating the same source, filters, search budget
and limit skips analysis. Local files are identified by absolute path, size
and modification time. PDF layout and output path do not affect selection.

- Use `--cache-dir PATH` to choose another storage location.
- Use `--no-cache` to stream directly and stop early without touching either cache.
- Use `--refresh` to download the month again and rebuild the requested
  selection. Other saved selections remain unchanged.

## Selection criteria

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

Generate a worksheet directly or print a saved JSONL collection.

```sh
lichess-training mates --month 2013-01 --mate 2 --limit 6 --pdf practice.pdf
lichess-training mates --jsonl mates.jsonl -o puzzles.pdf --per-page 8
```

Choose six boards in portrait (default, 74 mm each)
or eight in landscape (`--per-page 8`, 62 mm each).
Print on A4 at actual size (100%) in grayscale with automatic orientation.
Each board has White at the bottom. Above it, the puzzle description gives
the side to move and mate distance. The full clickable Lichess URL includes
the game ID and move number in half-moves. The PDF contains only puzzles.
