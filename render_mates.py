"""Turn collect_mates.py JSON Lines into printable A4 chess worksheets."""
import argparse
import io
import json
import re
import sys
from pathlib import Path

import chess
import chess.svg
from reportlab.graphics import renderPDF
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from svglib.svglib import svg2rlg

CELL = 10 * mm
BOARD = 8 * CELL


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


def define_pieces(pdf):
    # Store each vector symbol once and reuse it across the document.
    for symbol in "KQRBNPkqrbnp":
        piece = chess.Piece.from_symbol(symbol)
        drawing = svg2rlg(io.BytesIO(chess.svg.piece(piece).encode()))
        pdf.beginForm(symbol, 0, 0, CELL, CELL)
        pdf.scale(CELL / drawing.width, CELL / drawing.height)
        renderPDF.draw(drawing, pdf, 0, 0)
        pdf.endForm()


def puzzle(pdf, number, board, row, per_page):
    columns = 2 if per_page == 6 else 4
    width, height = A4 if per_page == 6 else landscape(A4)
    slot = (number - 1) % per_page
    pitch_x = (width - 20 * mm) / columns
    pitch_y = (height - 18 * mm) / (per_page // columns)
    size = (74 if per_page == 6 else 62) * mm
    x = 12 * mm + (slot % columns + 0.5) * pitch_x - size / 2
    y = height - 9 * mm - (slot // columns + 0.5) * pitch_y - size / 2 - 3 * mm
    side = "White" if board.turn else "Black"
    description = f"{number:02d}   {side} to move and mate in {row['mate']}"
    pdf.setFont("Helvetica-Bold", 10)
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
    pdf.setFont("Helvetica", 8)
    pdf.setStrokeGray(0.55)
    pdf.setLineWidth(0.35)
    for i in range(8):
        pdf.drawCentredString((i + 0.5) * CELL, -10, chess.FILE_NAMES[i])
        pdf.drawCentredString(-9, (i + 0.5) * CELL - 3, str(i + 1))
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


def render(stream, output, per_page=6):
    pdf = Canvas(str(output), pagesize=A4 if per_page == 6 else landscape(A4))
    pdf.setTitle("Checkmate practice")
    define_pieces(pdf)
    count = 0
    for count, (board, row) in enumerate(positions(stream), 1):
        puzzle(pdf, count, board, row, per_page)
        if count % per_page == 0:
            pdf.showPage()
    if not count:
        raise ValueError("no positions to print")
    if count % per_page:
        pdf.showPage()
    pdf.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Collector JSONL file")
    parser.add_argument("-o", "--output", type=Path, default=Path("mates.pdf"))
    parser.add_argument("--per-page", type=int, choices=(6, 8), default=6,
                        help="Six boards in portrait (default) or eight in landscape")
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error("choose a separate PDF output path")
    try:
        with args.input.open(encoding="utf-8") as stream:
            render(stream, args.output, args.per_page)
    except (OSError, ValueError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
