"""Stream analysed Lichess games and emit verified forced mates as JSON Lines."""
import argparse
import io
import json
import re
import sys
from contextlib import contextmanager, ExitStack
from pathlib import Path
from urllib.request import urlopen

import chess
import chess.pgn
import zstandard


@contextmanager
def source(args):
    with ExitStack() as stack:
        if args.month:
            url = f"https://database.lichess.org/standard/lichess_db_standard_rated_{args.month}.pgn.zst"
            raw = stack.enter_context(urlopen(url, timeout=60))
        else:
            raw = stack.enter_context(args.pgn.open("rb"))
        if args.month or args.pgn.suffix == ".zst":
            raw = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw))
        yield stack.enter_context(io.TextIOWrapper(raw, encoding="utf-8-sig"))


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
            if args.pieces is None or len(board.piece_map()) == args.pieces:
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
            print(f"Search limit at {game.headers['Site']}#{board.ply()}", file=sys.stderr)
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


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--month", help="Lichess archive YYYY-MM")
    group.add_argument("--pgn", type=Path, help="Local Lichess PGN or PGN.zst")
    parser.add_argument("--mate", required=True, type=int, help="Exact number of attacking moves")
    parser.add_argument("--pieces", type=int, help="Exact piece count including kings")
    parser.add_argument("--piece", choices=chess.PIECE_NAMES[1:])
    parser.add_argument("--blunders", type=int, help="Exact total for both sides")
    parser.add_argument("--speed", choices=["ultrabullet", "bullet", "blitz", "rapid", "classical", "correspondence"])
    parser.add_argument("--min-rating", type=int, default=0, help="Minimum Elo for both players")
    parser.add_argument("--origin", choices=["either", "blunder", "performance"], default="either",
                        help="Filter by whether the immediately preceding move was a blunder")
    parser.add_argument("--max-acpl", type=int, default=40, help="Per player, excluding triggering blunder (40)")
    parser.add_argument("--blunder-cp", type=int, default=300, help="Minimum loss for a blunder (300)")
    parser.add_argument("--nodes", type=int, default=250000, help="Search budget per candidate (250000)")
    parser.add_argument("--limit", type=int, help="Stop after this many unique positions")
    args = parser.parse_args(argv)
    if args.month and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", args.month):
        parser.error("expected YYYY-MM")
    for name in ("mate", "nodes", "limit", "blunder_cp", "pieces"):
        if getattr(args, name) is not None and getattr(args, name) < 1:
            parser.error(f"{name} must be positive")
    if min(args.min_rating, args.max_acpl, args.blunders or 0) < 0:
        parser.error("rating, ACPL and blunders must be nonnegative")
    if args.pieces and not 3 <= args.pieces <= 32:
        parser.error("expected 3 to 32 pieces")
    return args


def main():
    args = arguments()
    seen = set()
    with source(args) as stream:
        for game in games(stream, args):
            for result in analyse(game, args):
                key = tuple(result["fen"].split()[:4])
                if key in seen:
                    continue
                seen.add(key)
                print(json.dumps(result), flush=True)
                if len(seen) == args.limit:
                    return


if __name__ == "__main__":
    try:
        main()
    except (OSError, zstandard.ZstdError) as error:
        sys.exit(str(error))
