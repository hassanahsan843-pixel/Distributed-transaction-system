"""A small PDF writer for plain tables of ASCII text, which is all that a statement contains."""

from collections.abc import Sequence

WIDTH, HEIGHT, MARGIN, LINE = 595, 842, 40, 11
ROWS = 62


def _text(x: int, y: int, font: str, size: float, text: str) -> str:
    safe = text.encode("ascii", "replace").decode().translate({ord(c): f"\\{c}" for c in "\\()"})
    return f"BT /{font} {size} Tf {x} {y} Td ({safe}) Tj ET"


def document(title: str, facts: Sequence[str], header: str, lines: Sequence[str], footer: str) -> bytes:
    """`facts` appear on the first page. The header of the table and the footer appear on every page."""
    pages: list[list[str]] = []
    rest = list(lines)
    while rest or not pages:
        room = ROWS - (len(facts) + 3 if not pages else 0)
        pages.append(rest[:room])
        rest = rest[room:]
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{5 + 2 * i} 0 R' for i in range(len(pages)))}]"
        f" /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    for number, rows in enumerate(pages, 1):
        y, parts = HEIGHT - MARGIN - 10, []
        if number == 1:
            parts.append(_text(MARGIN, y, "B", 16, title))
            y -= 2 * LINE
            for fact in facts:
                parts.append(_text(MARGIN, y, "C", 9, fact))
                y -= LINE
            y -= LINE
        parts.append(_text(MARGIN, y, "C", 7.5, header))
        parts.append(f"{MARGIN} {y - 3} m {WIDTH - MARGIN} {y - 3} l 0.5 w S")
        for row in rows:
            y -= LINE
            parts.append(_text(MARGIN, y, "C", 7.5, row))
        parts.append(_text(MARGIN, 28, "C", 7.5, f"{footer}    Page {number} of {len(pages)}"))
        content = "\n".join(parts).encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] /Contents {6 + 2 * (number - 1)} 0 R"
            " /Resources << /Font << /C 3 0 R /B 4 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    result, positions = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for number, body in enumerate(objects, 1):
        positions.append(len(result))
        result += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(result)
    result += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    result += b"".join(b"%010d 00000 n \n" % p for p in positions)
    result += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(result)
