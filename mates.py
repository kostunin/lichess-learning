"""Collect verified Lichess mates as JSON Lines or print an A4 PDF."""
import argparse
import hashlib
import io
import json
import re
import sqlite3
import sys
from contextlib import closing, contextmanager, ExitStack
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import chess
import chess.pgn
import chess.svg
import zstandard
from reportlab.graphics import renderPDF
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.pdfgen.canvas import Canvas
from svglib.svglib import svg2rlg
from tqdm import tqdm

CELL = 10 * mm
BOARD = 8 * CELL
PIECE_SETS = ("cburnett", "anarcandy", "celtic", "fantasy", "spatial")


@contextmanager
def staging(path):
    """Publish only complete files, including when a run is interrupted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / path.name
        yield temp
        temp.replace(path)


def status(args, message):
    if not args.quiet:
        tqdm.write(message, file=sys.stderr)


def byte_progress(args, label, total):
    return tqdm(desc=label, total=total, unit="B", unit_scale=True, unit_divisor=1024,
                dynamic_ncols=True, disable=args.quiet or not sys.stderr.isatty())


class ScanReader(io.RawIOBase):
    """Count source bytes before decompression and text buffering."""

    def __init__(self, raw, progress):
        self.raw = raw
        self.progress = progress

    def readable(self):
        return True

    def readinto(self, buffer):
        size = self.raw.readinto(buffer)
        self.progress.update(size)
        return size


def archive(args, stack):
    if args.pgn:
        return stack.enter_context(args.pgn.open("rb")), args.pgn.stat().st_size
    name = f"lichess_db_standard_rated_{args.month}.pgn.zst"
    url = f"https://database.lichess.org/standard/{name}"
    if args.no_cache:
        status(args, f"Streaming {name}")
        response = stack.enter_context(urlopen(url, timeout=60))
        return response, int(response.headers.get("Content-Length", 0)) or None
    path = args.cache_dir / "raw" / name
    if args.refresh or not path.exists():
        status(args, f"Downloading {name}")
        with staging(path) as temp, urlopen(url, timeout=60) as response, temp.open("wb") as out:
            expected = response.headers.get("Content-Length")
            with byte_progress(args, "Download", int(expected) if expected else None) as bar:
                while chunk := response.read(1024 * 1024):
                    out.write(chunk)
                    bar.update(len(chunk))
            if expected is not None and out.tell() != int(expected):
                raise OSError(f"Incomplete download of {name}")
    else:
        status(args, f"Using cached archive {path}")
    return stack.enter_context(path.open("rb")), path.stat().st_size


@contextmanager
def source(args):
    with ExitStack() as stack:
        raw, size = archive(args, stack)
        status(args, f"Scanning {args.pgn or args.month} for mate in {args.mate}")
        bar = stack.enter_context(byte_progress(args, "Scan", size))
        raw = stack.enter_context(ScanReader(raw, bar))
        if args.month or args.pgn.suffix == ".zst":
            raw = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw))
        yield stack.enter_context(io.TextIOWrapper(raw, encoding="utf-8-sig")), bar


def games(stream, args):
    # Lichess archives have one Event header per game. Avoid parsing millions
    # of unanalysed games or games without the requested mate score.
    marker = re.compile(rf"\[%eval #-?{args.mate}(?:,|\])")
    block = []
    for line in stream:
        if line.startswith("[Event ") and block:
            yield from parse_game(block, marker, args)
            block = []
        block.append(line)
    if block:
        yield from parse_game(block, marker, args)


def parse_game(block, marker, args):
    data = "".join(block)
    if not marker.search(data):
        return
    reader = io.StringIO(data)
    headers = chess.pgn.read_headers(reader)
    if not headers or headers.get("Variant", "Standard") != "Standard":
        return
    if args.speed and args.speed not in headers["Event"].lower().split():
        return
    for side in ("White", "Black"):
        rating = headers.get(side + "Elo", "")
        if not rating.isdecimal() or int(rating) < args.min_rating:
            return
    reader.seek(0)
    game = chess.pgn.read_game(reader)
    if game and not game.errors:
        yield game


class SearchLimit(Exception):
    pass


def solve(board, moves, budget):
    """Return a shortest forcing line against longest resistance."""
    attacker = board.turn

    def search(left):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise SearchLimit
        attacking = board.turn == attacker
        if not attacking and board.is_checkmate():
            return []
        if not left or board.is_game_over():
            return None
        if not attacking and board.can_claim_draw():
            return None

        legal = list(board.legal_moves)
        if attacking:
            legal.sort(key=board.gives_check, reverse=True)
        longest = None
        for move in legal:
            if left == 1 and not board.gives_check(move):
                break
            board.push(move)
            try:
                tail = search(left - 1)
            finally:
                board.pop()
            if attacking:
                if tail is not None:
                    return [move] + tail
            elif tail is None:
                return None
            elif longest is None or len(tail) + 1 > len(longest):
                longest = [move] + tail
        return longest

    for distance in range(1, moves + 1):
        line = search(2 * distance - 1)
        if line is not None:
            return line if distance == moves else None
    return None


def analyse(game, args):
    board = game.board()
    previous = 0
    losses = {chess.WHITE: [], chess.BLACK: []}
    candidates = []
    blunders = 0
    for node in game.mainline():
        mover = board.turn
        board.push(node.move)
        evaluation = node.eval()
        if board.is_checkmate():
            score = 1000 if mover else -1000
        elif evaluation is None:
            return
        else:
            score = max(-1000, min(1000, evaluation.white().score(mate_score=10000)))
        loss = max(0, (previous - score) if mover else (score - previous))
        losses[mover].append(loss)
        previous = score
        blunder = loss >= args.blunder_cp
        blunders += blunder
        if evaluation and evaluation.pov(board.turn).mate() == args.mate:
            if args.min_pieces <= len(board.piece_map()) <= args.max_pieces:
                candidates.append((node, blunder, loss))

    if args.blunders is not None and blunders != args.blunders:
        return
    for node, trigger, loss in candidates:
        if args.origin == "blunder" and not trigger:
            continue
        if args.origin == "performance" and trigger:
            continue
        board = node.board()
        acpl = {}
        for color, values in losses.items():
            exclude = trigger and color != board.turn
            count = len(values) - int(exclude)
            if not count:
                break
            acpl[chess.COLOR_NAMES[color]] = (sum(values) - (loss if exclude else 0)) / count
        if len(acpl) != 2 or max(acpl.values()) > args.max_acpl:
            continue
        try:
            line = solve(board, args.mate, args.nodes)
        except SearchLimit:
            tqdm.write(f"Search limit at {game.headers['Site']}#{board.ply()}", file=sys.stderr)
            continue
        if not line:
            continue
        end = board.copy()
        for move in line:
            end.push(move)
        piece = chess.piece_name(end.piece_type_at(line[-1].to_square))
        if args.piece and piece != args.piece:
            continue
        yield {
            "url": f"{game.headers['Site']}#{board.ply()}",
            "fen": board.fen(), "mate": args.mate, "pieces": len(board.piece_map()),
            "piece": piece, "solution": board.variation_san(line),
            "uci": [move.uci() for move in line],
            "event": game.headers["Event"], "time_control": game.headers.get("TimeControl"),
            "white_elo": int(game.headers["WhiteElo"]), "black_elo": int(game.headers["BlackElo"]),
            "blunders": blunders, "previous_move": node.san(), "loss_cp": loss,
            "trigger_blunder": trigger, "adjusted_acpl": {k: round(v, 2) for k, v in acpl.items()},
        }


def positions(stream):
    for number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("fen"), str):
                raise ValueError("expected a position with a FEN")
            board = chess.Board(row["fen"])
            if not board.is_valid():
                raise ValueError("invalid chess position")
            if type(row.get("mate")) is not int or row["mate"] < 1:
                raise ValueError("expected a positive mate distance")
            url = row.get("url")
            if not isinstance(url, str) or not re.fullmatch(
                r"https?://(?:www\.)?lichess\.org/[a-zA-Z0-9]{8}(?:#[0-9]+)?", url
            ):
                raise ValueError("expected a Lichess game URL")
        except ValueError as error:
            raise ValueError(f"line {number} - {error}") from error
        yield board, row


def define_pieces(pdf, piece_set):
    if piece_set not in PIECE_SETS:
        raise ValueError(f"Unknown piece set: {piece_set}")
    # Store each vector symbol once and reuse it across the document.
    for symbol in "KQRBNPkqrbnp":
        piece = chess.Piece.from_symbol(symbol)
        if piece_set == "cburnett":
            svg = chess.svg.piece(piece).encode()
        else:
            color = "w" if piece.color else "b"
            svg = (files("mates_pieces") / piece_set / f"{color}{symbol.upper()}.svg").read_bytes()
        drawing = svg2rlg(io.BytesIO(svg))
        pdf.beginForm(symbol, 0, 0, CELL, CELL)
        pdf.scale(CELL / drawing.width, CELL / drawing.height)
        renderPDF.draw(drawing, pdf, 0, 0)
        pdf.endForm()


def russian_font():
    for name in ("DejaVuSans-Bold", "LiberationSans-Bold", "arialbd"):
        try:
            pdfmetrics.registerFont(TTFont(name, name + ".ttf"))
            return name
        except TTFError:
            continue
    raise ValueError("Russian worksheets require DejaVu Sans Bold, Liberation Sans Bold or Arial Bold")


def caption(white, mate, lang, kids):
    if lang == "RU":
        side = "белых" if white else "чёрных"
        text = f"Ход {side}. Мат в {mate}"
    else:
        side = "White" if white else "Black"
        text = f"{side} to move. Mate in {mate}" if kids else f"{side} to move and mate in {mate}"
    return text.upper() if kids else text


def puzzle(pdf, slot, board, row, per_page, description, font, kids):
    columns = 2 if per_page == 6 else 4
    width, height = A4 if per_page == 6 else landscape(A4)
    pitch_x = (width - 20 * mm) / columns
    pitch_y = (height - 18 * mm) / (per_page // columns)
    size = (74 if per_page == 6 else 62) * mm
    x = 12 * mm + (slot % columns + 0.5) * pitch_x - size / 2
    y = height - 9 * mm - (slot // columns + 0.5) * pitch_y - size / 2 - 3 * mm
    font_size = min(12 if kids else 10, size / pdf.stringWidth(description, font, 1))
    pdf.setFont(font, font_size)
    pdf.drawString(x, y + size + 7 * mm, description)
    url = row["url"]
    baseline = y + size + 2.5 * mm
    pdf.setFont("Helvetica", 9)
    pdf.drawString(x, baseline, url)
    pdf.linkURL(url, (x, baseline - 2, x + pdf.stringWidth(url, "Helvetica", 9), baseline + 8))

    pdf.saveState()
    pdf.translate(x, y)
    pdf.scale(size / BOARD, size / BOARD)
    draw_board(pdf, board)
    pdf.restoreState()


def draw_board(pdf, board):
    pdf.setFont("Helvetica", 11)
    pdf.setStrokeGray(0.55)
    pdf.setLineWidth(0.35)
    for i in range(8):
        pdf.drawCentredString((i + 0.5) * CELL, -12, chess.FILE_NAMES[i])
        pdf.drawCentredString(-9, (i + 0.5) * CELL - 4, str(i + 1))
        for j in range(8):
            pdf.saveState()
            pdf.translate(i * CELL, j * CELL)
            pdf.setFillGray(0.77 if (i + j) % 2 == 0 else 1)
            pdf.rect(0, 0, CELL, CELL, fill=1)
            piece = board.piece_at(chess.square(i, j))
            if piece:
                pdf.doForm(piece.symbol())
            pdf.restoreState()
    pdf.setStrokeGray(0)
    pdf.setLineWidth(0.8)
    pdf.rect(0, 0, BOARD, BOARD)


def position_key(fen):
    # Move counters do not affect puzzle identity.
    return " ".join(fen.split()[:4])


@contextmanager
def render_history(args):
    if not args.cache_render:
        yield None
        return
    path = args.render_cache_file or args.cache_dir / "render.sqlite3"
    if args.pdf.resolve() == path.resolve():
        raise ValueError("choose a PDF path separate from the render cache")
    if not args.cache_render_readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:" if args.cache_render_readonly else path)) as db, db:
        # Keep duplicate detection within the preview, including for JSONL input.
        if args.cache_render_readonly and path.exists():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source_db:
                source_db.backup(db)
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS printed (fen TEXT PRIMARY KEY)")
        yield db


def render(stream, output, per_page=6, progress=None, *, lang="EN", kids=False,
           piece_set="cburnett", history=None, limit=None):
    lang = lang.upper()
    if lang not in ("EN", "RU"):
        raise ValueError("expected EN or RU")
    font = russian_font() if lang == "RU" else "Helvetica-Bold"
    page_size = A4 if per_page == 6 else landscape(A4)
    pdf = Canvas(str(output), pagesize=page_size)
    pdf.setTitle("Задачи на мат" if lang == "RU" else "Checkmate practice")
    define_pieces(pdf, piece_set)
    count = 0
    offset = history.execute("SELECT COUNT(*) FROM printed").fetchone()[0] if history is not None else 0
    for board, row in positions(stream):
        if history is not None:
            key = position_key(board.fen())
            if not history.execute("INSERT OR IGNORE INTO printed VALUES (?)", (key,)).rowcount:
                continue
        if piece_set == "anarcandy" and count % per_page == 0:
            pdf.setFont("Helvetica", 7)
            pdf.drawCentredString(page_size[0] / 2, 6 * mm,
                                  "Anarcandy by caderek via Lichess | CC BY-NC-SA 4.0 | "
                                  "https://creativecommons.org/licenses/by-nc-sa/4.0/")
        description = caption(board.turn, row["mate"], lang, kids)
        description = f"{offset + count + 1:02d}   {description}"
        puzzle(pdf, count % per_page, board, row, per_page, description, font, kids)
        count += 1
        if progress is not None:
            progress.update()
        if count % per_page == 0:
            pdf.showPage()
        if count == limit:
            break
    if not count and history is not None:
        return 0
    if not count:
        raise ValueError("no positions to print")
    if count % per_page:
        pdf.showPage()
    pdf.save()
    return count


def arguments(argv=None):
    root = argparse.ArgumentParser(description="Create chess training materials from Lichess games.")
    commands = root.add_subparsers(required=True)
    parser = commands.add_parser("mates", help=__doc__, description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--month", help="Lichess archive YYYY-MM")
    group.add_argument("--pgn", type=Path, help="Local Lichess PGN or PGN.zst")
    group.add_argument("--jsonl", type=Path, help="Render an existing collection (requires --pdf)")
    parser.add_argument("-o", "--pdf", "--output", type=Path, help="Write a worksheet instead of JSONL")
    parser.add_argument("--per-page", type=int, choices=(6, 8), default=6)
    parser.add_argument("--lang", "--language", type=str.upper, choices=("EN", "RU"), default="EN",
                        help="Worksheet language (default EN)")
    parser.add_argument("--piece-set", type=str.lower, choices=PIECE_SETS, default="cburnett",
                        help="Worksheet piece style (default cburnett, anarcandy for non-commercial use)")
    parser.add_argument("--kids", action="store_true", help="Print simple uppercase puzzle descriptions")
    parser.add_argument("-q", "--quiet", action="store_true", help="Hide progress bars and status messages")
    parser.add_argument("--cache-dir", type=Path, default=Path(".mates-cache"))
    parser.add_argument("--cache-render", "--render-cache", action="store_true",
                        help="Skip previously printed positions and continue puzzle numbering")
    parser.add_argument("--cache-render-readonly", action="store_true",
                        help="Use print history without recording this PDF (implies --cache-render)")
    parser.add_argument("--render-cache-file", type=Path, metavar="PATH",
                        help="Use this SQLite file for print history (implies --cache-render)")
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--no-cache", action="store_true", help="Stream without reading or writing caches")
    cache.add_argument("--refresh", action="store_true", help="Refresh the archive and selected collection")
    parser.add_argument("--mate", type=int, help="Exact number of attacking moves")
    parser.add_argument("--min-pieces", type=int, default=3, help="Minimum piece count including kings (3)")
    parser.add_argument("--max-pieces", type=int, default=32, help="Maximum piece count including kings (32)")
    parser.add_argument("--piece", choices=chess.PIECE_NAMES[1:])
    parser.add_argument("--blunders", type=int, help="Exact total for both sides")
    parser.add_argument("--speed", choices=["ultrabullet", "bullet", "blitz", "rapid", "classical", "correspondence"])
    parser.add_argument("--min-rating", type=int, default=0, help="Minimum Elo for both players")
    parser.add_argument("--origin", choices=["either", "blunder", "performance"], default="either",
                        help="Filter by whether the immediately preceding move was a blunder")
    parser.add_argument("--max-acpl", type=int, default=40, help="Per player, excluding triggering blunder (40)")
    parser.add_argument("--blunder-cp", type=int, default=300, help="Minimum loss for a blunder (300)")
    parser.add_argument("--nodes", type=int, default=250000, help="Search budget per candidate (250000)")
    parser.add_argument("--allow-same-game", action="store_true",
                        help="Collect multiple distinct positions per game (default one)")
    parser.add_argument("--limit", type=int, help="Stop after this many unique positions")
    args = root.parse_args(argv)
    if args.render_cache_file:
        args.render_cache_file = args.render_cache_file.expanduser()
    if args.render_cache_file or args.cache_render_readonly:
        args.cache_render = True
    if args.cache_render and (not args.pdf or args.no_cache):
        parser.error("--cache-render requires --pdf and cannot be used with --no-cache")
    if args.cache_render and args.limit is not None and args.limit < 1:
        parser.error("limit must be positive")
    if args.pdf and (args.jsonl or args.pgn) and args.pdf.resolve() == (args.jsonl or args.pgn).resolve():
        parser.error("choose a separate PDF output path")
    if args.jsonl:
        if not args.pdf or args.mate is not None:
            parser.error("--jsonl requires --pdf and cannot be used with --mate")
        return args
    if args.mate is None:
        parser.error("--mate is required for collection")
    if args.month is not None and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", args.month):
        parser.error("expected YYYY-MM")
    for name in ("mate", "nodes", "limit", "blunder_cp"):
        if getattr(args, name) is not None and getattr(args, name) < 1:
            parser.error(f"{name} must be positive")
    if min(args.min_rating, args.max_acpl, args.blunders or 0) < 0:
        parser.error("rating, ACPL and blunders must be nonnegative")
    if not 3 <= args.min_pieces <= args.max_pieces <= 32:
        parser.error("expected 3 <= --min-pieces <= --max-pieces <= 32")
    return args


def select(args, history=None):
    seen = set()
    selected_games = set()
    with source(args) as (stream, bar):
        for game in games(stream, args):
            site = game.headers["Site"]
            if site in selected_games:
                continue
            for result in analyse(game, args):
                key = position_key(result["fen"])
                if history is not None and history.execute(
                    "SELECT 1 FROM printed WHERE fen = ?", (key,)
                ).fetchone():
                    continue
                if key in seen:
                    continue
                seen.add(key)
                target = f"/{args.limit}" if args.limit else ""
                bar.set_postfix_str(f"{len(seen)}{target} selected", refresh=False)
                yield json.dumps(result) + "\n"
                if not args.allow_same_game:
                    selected_games.add(site)
                    break
                if len(seen) == args.limit:
                    break
            if len(seen) == args.limit:
                break
    status(args, f"Selected {len(seen)} positions")


def collection_path(args):
    # Include every selection option, independent of how the output is displayed.
    excluded = {
        "quiet", "cache_render", "cache_render_readonly", "render_cache_file",
        "cache_dir", "refresh", "no_cache",
        "pdf", "per_page", "lang", "kids", "piece_set", "jsonl", "pgn",
    }
    key = {k: v for k, v in vars(args).items() if k not in excluded}
    key["version"] = 1
    if args.pgn:
        stat = args.pgn.stat()
        key["pgn"] = [str(args.pgn.resolve()), stat.st_size, stat.st_mtime_ns]
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return args.cache_dir / "collections" / f"{digest}.jsonl"


def collection(args, history=None):
    # A limited selection depends on the print history. Keep it out of the shared cache.
    if history is not None and args.limit and history.execute("SELECT 1 FROM printed LIMIT 1").fetchone():
        yield from select(args, history)
        return
    if args.no_cache:
        yield from select(args)
        return
    path = collection_path(args)
    if path.exists() and not args.refresh:
        status(args, f"Using cached collection {path}")
        with path.open(encoding="utf-8") as stream:
            yield from stream
        return
    with staging(path) as temp, temp.open("w", encoding="utf-8") as out:
        for line in select(args):
            out.write(line)
            yield line


def worksheet(args):
    with render_history(args) as history, tqdm(
        desc="Render PDF", unit=" board", dynamic_ncols=True,
        disable=args.quiet or not sys.stderr.isatty()
    ) as bar:
        source_rows = (args.jsonl.open(encoding="utf-8") if args.jsonl
                       else closing(collection(args, history)))
        with source_rows as stream:
            count = render(stream, args.pdf, args.per_page, progress=bar, lang=args.lang,
                           kids=args.kids, piece_set=args.piece_set, history=history,
                           limit=args.limit if args.jsonl and args.cache_render else None)
    status(args, f"Saved {args.pdf}" if count else "No new positions to print. PDF unchanged.")


def main(argv=None):
    args = arguments(argv)
    if args.pdf:
        worksheet(args)
    else:
        for line in collection(args):
            print(line, end="", flush=True)


def cli(argv=None):
    try:
        main(argv)
    except (OSError, ValueError, sqlite3.Error, zstandard.ZstdError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    cli(["mates", *sys.argv[1:]])
