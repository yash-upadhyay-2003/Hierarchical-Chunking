"""Minimal deterministic PDF 1.4 generator for standalone package testing."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


def _escape_pdf_text(text: str) -> str:
    """Escape text for PDF literal strings using WinAnsiEncoding."""
    encoded = text.encode("cp1252", errors="replace")
    out: list[str] = []
    for byte in encoded:
        ch = chr(byte)
        if ch in ("\\", "(", ")"):
            out.append("\\" + ch)
        elif 32 <= byte <= 126:
            out.append(ch)
        else:
            out.append(f"\\{byte:03o}")
    return "".join(out)


@dataclass
class SyntheticPage:
    """Builder for a single PDF page (default Letter: 612 x 792 pt)."""

    width: float = 612.0
    height: float = 792.0
    commands: list[str] = field(default_factory=list)

    def add_text(
        self,
        text: str,
        x: float,
        top: float,
        font_size: float = 11.0,
        bold: bool = False,
    ) -> None:
        """Draw text at (x, top) where top is distance from the top edge."""
        y_pdf = self.height - top - font_size
        font_key = "/F2" if bold else "/F1"
        escaped = _escape_pdf_text(text)
        self.commands.append(
            f"BT {font_key} {font_size:.2f} Tf 1 0 0 1 {x:.2f} {y_pdf:.2f} Tm ({escaped}) Tj ET"
        )

    def add_line(
        self,
        x1: float,
        top1: float,
        x2: float,
        top2: float,
        line_width: float = 1.0,
    ) -> None:
        """Draw a stroked line segment using top-down coordinates."""
        y1 = self.height - top1
        y2 = self.height - top2
        self.commands.append(
            f"{line_width:.2f} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S"
        )

    def add_bordered_table(
        self,
        x: float,
        top: float,
        col_widths: list[float],
        row_heights: list[float],
        rows: list[list[str]],
        font_size: float = 10.0,
        bold_header: bool = True,
    ) -> float:
        """Draw a complete grid-bordered table with optional multiline cells. Returns bottom y."""
        total_w = sum(col_widths)
        total_h = sum(row_heights)

        cur_y = top
        self.add_line(x, cur_y, x + total_w, cur_y)
        for rh in row_heights:
            cur_y += rh
            self.add_line(x, cur_y, x + total_w, cur_y)

        cur_x = x
        self.add_line(cur_x, top, cur_x, top + total_h)
        for cw in col_widths:
            cur_x += cw
            self.add_line(cur_x, top, cur_x, top + total_h)

        row_y = top
        for r_idx, row in enumerate(rows):
            cell_x = x
            for c_idx, cell_text in enumerate(row):
                cw = col_widths[c_idx]
                lines = cell_text.splitlines() if cell_text else [""]
                for l_idx, line in enumerate(lines):
                    text_top = row_y + 6.0 + l_idx * (font_size + 3.0)
                    self.add_text(
                        line,
                        x=cell_x + 5.0,
                        top=text_top,
                        font_size=font_size,
                        bold=(bold_header and r_idx == 0),
                    )
                cell_x += cw
            row_y += row_heights[r_idx]

        return top + total_h


def build_pdf(pages: list[SyntheticPage], output_path: str | Path) -> Path:
    """Serialize SyntheticPage objects into a valid multi-page PDF file."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    objects: list[bytes] = []

    def add_obj(body: str | bytes) -> int:
        raw = body.encode("latin-1") if isinstance(body, str) else body
        objects.append(raw)
        return len(objects)

    catalog_id = add_obj("<< /Type /Catalog /Pages 2 0 R >>")
    pages_placeholder_idx = len(objects)
    add_obj("")
    font1_id = add_obj(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    font2_id = add_obj(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )

    page_ids: list[int] = []
    for page in pages:
        stream_str = "\n".join(page.commands)
        stream_bytes = stream_str.encode("latin-1")
        content_id = add_obj(
            b"<< /Length "
            + str(len(stream_bytes)).encode("ascii")
            + b" >>\nstream\n"
            + stream_bytes
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page.width:.2f} {page.height:.2f}] "
            f"/Resources << /Font << /F1 {font1_id} 0 R /F2 {font2_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        )
        page_ids.append(page_id)

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_placeholder_idx] = (
        f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("latin-1")
    )

    chunks: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = [0]
    for idx, obj_bytes in enumerate(objects, start=1):
        offsets.append(sum(len(c) for c in chunks))
        chunks.append(f"{idx} 0 obj\n".encode("ascii"))
        chunks.append(obj_bytes)
        chunks.append(b"\nendobj\n")

    xref_offset = sum(len(c) for c in chunks)
    chunks.append(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    chunks.append(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        chunks.append(f"{off:010d} 00000 n \n".encode("ascii"))

    chunks.append(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )

    path.write_bytes(b"".join(chunks))
    return path
