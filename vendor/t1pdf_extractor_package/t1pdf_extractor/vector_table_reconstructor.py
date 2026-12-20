"""PDF-native vector-to-text table reconstruction for unreadable vector-outlined tables."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import re
import time
from typing import Any

import pymupdf

_TEMPLATE_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz.,-%()/&:'+-*\u20b9"
_NUMERIC_CONTEXT_RE = re.compile(r"^[\d.,\-()%]+$")
_GRID_SIZE = 20
_TEMPLATE_CACHE: dict[tuple[str, float], list["FontTemplate"]] = {}


def get_cached_font_templates(pdf_path: str, fdoc: pymupdf.Document) -> list["FontTemplate"]:
    """Return cached FontTemplates for pdf_path (keyed by path and mtime)."""
    try:
        mtime = os.path.getmtime(pdf_path)
    except OSError:
        mtime = 0.0
    key = (os.path.abspath(pdf_path), mtime)
    cached = _TEMPLATE_CACHE.get(key)
    if cached is not None:
        return cached
    templates = build_document_font_templates(fdoc)
    if len(_TEMPLATE_CACHE) >= 8:
        _TEMPLATE_CACHE.clear()
    _TEMPLATE_CACHE[key] = templates
    return templates


@dataclass(frozen=True)
class GlyphInstance:
    """Segmented vector glyph with separate visual recognition and contextual resolution."""

    orig_bbox: tuple[float, float, float, float]
    norm_bbox: tuple[float, float, float, float]
    grid: tuple[float, ...]
    aspect: float
    cluster_id: int = -1
    char: str = "?"
    confidence: float = 0.0
    status: str = "unknown"  # high_confidence | ambiguous | unknown
    candidates: tuple[tuple[str, float], ...] = ()
    rel_height: float = 1.0
    baseline_rel: float = 0.0
    resolved_char: str = ""
    resolution_method: str = "visual"  # visual | numeric_word_context | alpha_word_context
    resolution_evidence: str = ""
    resolution_confidence: float = 0.0


@dataclass
class VectorReconstructionDiagnostics:
    """Structured diagnostics for a single vector-table reconstruction attempt."""

    page_number: int
    bbox: tuple[float, float, float, float]
    rotated_degrees: int
    total_glyphs: int
    cluster_count: int
    high_confidence_count: int
    ambiguous_count: int
    unknown_count: int
    elapsed_seconds: float
    status: str  # reconstructed | rejected_low_confidence | rejected_empty_structure
    notes: list[str] = field(default_factory=list)


def _cosine_similarity(v1: tuple[float, ...], v2: tuple[float, ...]) -> float:
    return sum(a * b for a, b in zip(v1, v2))


def _to_unit_vector(vals: list[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(v * v for v in vals))
    if norm <= 0.0:
        return tuple(0.0 for _ in vals)
    return tuple(v / norm for v in vals)


def _samples_to_normalized_grid_with_box(
    samples: bytes,
    pw: int,
    ph: int,
    size: int = _GRID_SIZE,
) -> tuple[tuple[float, ...], float, tuple[int, int, int, int]] | None:
    xs: list[int] = []
    ys: list[int] = []
    for y in range(ph):
        roff = y * pw
        for x in range(pw):
            if samples[roff + x] < 235:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    bx0, bx1 = min(xs), max(xs) + 1
    by0, by1 = min(ys), max(ys) + 1
    bw, bh = bx1 - bx0, by1 - by0
    if bw <= 0 or bh <= 0:
        return None
    aspect = bw / bh

    grid: list[float] = []
    for gy in range(size):
        y_start = by0 + (gy * bh) / size
        y_end = by0 + ((gy + 1) * bh) / size
        iy0 = max(0, int(math.floor(y_start)))
        iy1 = min(ph, max(iy0 + 1, int(math.ceil(y_end))))
        for gx in range(size):
            x_start = bx0 + (gx * bw) / size
            x_end = bx0 + ((gx + 1) * bw) / size
            ix0 = max(0, int(math.floor(x_start)))
            ix1 = min(pw, max(ix0 + 1, int(math.ceil(x_end))))
            acc = 0.0
            cnt = 0
            for sy in range(iy0, iy1):
                roff = sy * pw
                for sx in range(ix0, ix1):
                    acc += (255.0 - float(samples[roff + sx])) / 255.0
                    cnt += 1
            grid.append(acc / cnt if cnt else 0.0)
    return _to_unit_vector(grid), aspect, (bx0, by0, bx1, by1)


def _samples_to_normalized_grid(samples: bytes, pw: int, ph: int, size: int = _GRID_SIZE) -> tuple[tuple[float, ...], float] | None:
    res = _samples_to_normalized_grid_with_box(samples, pw, ph, size=size)
    if res is None:
        return None
    grid, aspect, _ = res
    return grid, aspect


def _rotate_point(x: float, y: float, bbox: tuple[float, float, float, float], degrees: int) -> tuple[float, float]:
    """Rotate point inside bbox by 0, 90 (CW), or 270 (90 CCW to upright landscape) degrees."""
    x0, y0, x1, y1 = bbox
    if degrees == 270:
        # 90 deg clockwise in screen coords (turns vertical bottom-to-top text upright)
        return (y - y0, x1 - x)
    if degrees == 90:
        return (y1 - y, x - x0)
    return (x, y)


def _rotate_rect(r: tuple[float, float, float, float], bbox: tuple[float, float, float, float], degrees: int) -> tuple[float, float, float, float]:
    if degrees == 0:
        return r
    p1 = _rotate_point(r[0], r[1], bbox, degrees)
    p2 = _rotate_point(r[2], r[3], bbox, degrees)
    return (min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))


def rasterize_vector_drawings_group(
    drawings: list[dict],
    norm_bbox: tuple[float, float, float, float],
    table_bbox: tuple[float, float, float, float],
    degrees: int = 0,
    size: int = _GRID_SIZE,
    tmp_doc: pymupdf.Document | None = None,
) -> tuple[tuple[float, ...], float] | None:
    """Rasterize one or more vector path dicts into a normalized grayscale grid."""
    nx0, ny0, nx1, ny1 = norm_bbox
    nw = nx1 - nx0
    nh = ny1 - ny0
    if nw <= 0.1 or nh <= 0.1:
        return None

    scale = (size - 2) / max(nw, nh)
    w_px = max(4, int(round(nw * scale)) + 4)
    h_px = max(4, int(round(nh * scale)) + 4)

    own_doc = tmp_doc is None
    doc = pymupdf.open() if own_doc else tmp_doc
    pg = doc.new_page(width=w_px, height=h_px)
    sh = pg.new_shape()

    def _pt(p: Any) -> pymupdf.Point:
        rx, ry = _rotate_point(float(p.x), float(p.y), table_bbox, degrees)
        return pymupdf.Point((rx - nx0) * scale + 2.0, (ry - ny0) * scale + 2.0)

    for dr in drawings:
        for it in dr.get("items", []):
            k = it[0]
            if k == "l":
                sh.draw_line(_pt(it[1]), _pt(it[2]))
            elif k == "c":
                sh.draw_bezier(_pt(it[1]), _pt(it[2]), _pt(it[3]), _pt(it[4]))
            elif k == "re":
                r = it[1]
                rr = _rotate_rect((float(r.x0), float(r.y0), float(r.x1), float(r.y1)), table_bbox, degrees)
                sh.draw_rect(
                    pymupdf.Rect(
                        (rr[0] - nx0) * scale + 2.0,
                        (rr[1] - ny0) * scale + 2.0,
                        (rr[2] - nx0) * scale + 2.0,
                        (rr[3] - ny0) * scale + 2.0,
                    )
                )
            elif k == "qu":
                q = it[1]
                sh.draw_quad(pymupdf.Quad(_pt(q.ul), _pt(q.ur), _pt(q.ll), _pt(q.lr)))

    sh.finish(fill=(0, 0, 0), color=None, even_odd=True)
    sh.commit()
    pm = pg.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
    res = _samples_to_normalized_grid(pm.samples, pm.width, pm.height, size=size)
    doc.delete_page(-1)
    if own_doc:
        doc.close()
    return res


@dataclass(frozen=True)
class FontTemplate:
    char: str
    font_name: str
    grid: tuple[float, ...]
    aspect: float
    rel_height: float = 1.0
    baseline_rel: float = 0.0


def build_document_font_templates(doc: pymupdf.Document, size: int = _GRID_SIZE) -> list[FontTemplate]:
    """Build normalized glyph templates preserving cap-relative height and baseline offset."""
    templates: list[FontTemplate] = []
    font_specs: list[tuple[str, pymupdf.Font | None, str | None]] = [
        ("tiro", None, "tiro"),
        ("tibo", None, "tibo"),
        ("helv", None, "helv"),
        ("hebo", None, "hebo"),
    ]
    seen_xrefs: set[int] = set()
    for pg in doc:
        for f in pg.get_fonts(full=True):
            xref, ext = f[0], f[1]
            if xref in seen_xrefs or ext not in ("ttf", "otf", "cff", "pfb"):
                continue
            seen_xrefs.add(xref)
            try:
                name, _, _, buf = doc.extract_font(xref)
                if buf:
                    font_specs.append((name, pymupdf.Font(fontbuffer=buf), None))
            except Exception:
                continue

    baseline_y = 34.0
    tmp = pymupdf.open()
    for fname, font_obj, base_name in font_specs:
        # Render 'H' first to calibrate cap-height and baseline for this font
        cap_h = 17.0
        p_cap = tmp.new_page(width=48, height=48)
        cap_ok = True
        if font_obj is not None:
            try:
                tw = pymupdf.TextWriter(p_cap.rect)
                tw.append((8, baseline_y), "H", font=font_obj, fontsize=24)
                tw.write_text(p_cap)
            except Exception:
                cap_ok = False
        else:
            p_cap.insert_text((8, baseline_y), "H", fontsize=24, fontname=base_name)
        if cap_ok:
            pm_cap = p_cap.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
            res_cap = _samples_to_normalized_grid_with_box(pm_cap.samples, pm_cap.width, pm_cap.height, size=size)
            if res_cap is not None:
                _, _, (_, cy0, _, cy1) = res_cap
                cap_h = max(6.0, float(cy1 - cy0))
                baseline_y_eff = float(cy1)
            else:
                baseline_y_eff = baseline_y
        else:
            baseline_y_eff = baseline_y
        tmp.delete_page(-1)

        for ch in _TEMPLATE_CHARS:
            p2 = tmp.new_page(width=48, height=48)
            if font_obj is not None:
                tw = pymupdf.TextWriter(p2.rect)
                try:
                    tw.append((8, baseline_y), ch, font=font_obj, fontsize=24)
                    tw.write_text(p2)
                except Exception:
                    tmp.delete_page(-1)
                    continue
            else:
                p2.insert_text((8, baseline_y), ch, fontsize=24, fontname=base_name)
            pm = p2.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
            res = _samples_to_normalized_grid_with_box(pm.samples, pm.width, pm.height, size=size)
            tmp.delete_page(-1)
            if res is None:
                continue
            grid, aspect, (_, by0, _, by1) = res
            rel_h = round((by1 - by0) / cap_h, 3)
            base_rel = round((baseline_y_eff - by1) / cap_h, 3)
            templates.append(
                FontTemplate(
                    char=ch,
                    font_name=fname,
                    grid=grid,
                    aspect=aspect,
                    rel_height=rel_h,
                    baseline_rel=base_rel,
                )
            )
    tmp.close()
    return templates


def extract_region_drawings(page: pymupdf.Page, bbox: tuple[float, float, float, float]) -> list[dict]:
    """Extract filled non-white vector drawings intersecting the table bbox."""
    clip = pymupdf.Rect(*bbox)
    out: list[dict] = []
    for dr in page.get_drawings():
        r = dr.get("rect")
        if not r or not clip.intersects(r):
            continue
        fill = dr.get("fill")
        if fill is None:
            continue
        # Skip white/near-white background fills
        if isinstance(fill, tuple) and len(fill) >= 3 and all(float(c) >= 0.96 for c in fill[:3]):
            continue
        out.append(dr)
    return out


def detect_glyph_rotation(
    drawings: list[dict],
    table_bbox: tuple[float, float, float, float] | None = None,
    templates: list[FontTemplate] | None = None,
) -> int:
    """Detect whether glyph paths are portrait (0) or rotated (90 or 270) via aspect + template fit."""
    tall = 0
    wide = 0
    sample_drs: list[dict] = []
    for dr in drawings:
        r = dr["rect"]
        w, h = float(r.width), float(r.height)
        if not (0.8 <= w <= 22.0 and 0.8 <= h <= 22.0):
            continue
        if h > w * 1.15:
            tall += 1
        elif w > h * 1.15:
            wide += 1
            if len(sample_drs) < 35 and w >= 3.5 and h >= 2.5:
                sample_drs.append(dr)
    if wide <= max(20, tall * 2):
        return 0
    if not table_bbox or not templates or not sample_drs:
        return 90

    # Disambiguate 90 deg vs 270 deg by comparing upright template similarity.
    scores: dict[int, float] = {}
    for deg in (90, 270):
        tot = 0.0
        cnt = 0
        for dr in sample_drs:
            r = dr["rect"]
            orig = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
            nbox = _rotate_rect(orig, table_bbox, deg)
            res = rasterize_vector_drawings_group([dr], nbox, table_bbox, degrees=deg)
            if res is None:
                continue
            grid, asp = res
            best = max(
                (_cosine_similarity(grid, t.grid) for t in templates if abs(asp - t.aspect) <= 0.35),
                default=0.0,
            )
            tot += best
            cnt += 1
        scores[deg] = (tot / cnt) if cnt else 0.0
    return 90 if scores.get(90, 0.0) >= scores.get(270, 0.0) else 270


def segment_vector_glyphs(
    drawings: list[dict],
    table_bbox: tuple[float, float, float, float],
    degrees: int = 0,
) -> list[GlyphInstance]:
    """Filter out borders/decorations and segment character glyphs (merging multi-part marks like 'i')."""
    raw_items: list[tuple[tuple[float, float, float, float], tuple[float, float, float, float], dict]] = []
    for dr in drawings:
        r = dr["rect"]
        orig = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
        norm = _rotate_rect(orig, table_bbox, degrees)
        nw = norm[2] - norm[0]
        nh = norm[3] - norm[1]
        # Exclude table borders, rules, shading rects, and tiny noise
        if nw < 0.7 or nh < 0.7 or nw > 18.0 or nh > 18.0:
            continue
        if nw > 12.0 and nh < 1.2:
            continue
        if nh > 12.0 and nw < 1.2:
            continue
        raw_items.append((orig, norm, dr))

    if not raw_items:
        return []

    # Merge vertically stacked multi-component glyphs (e.g. dot over 'i'/'j', ':' or '%' parts)
    raw_items.sort(key=lambda it: (it[1][0], it[1][1]))
    used = [False] * len(raw_items)
    grouped: list[tuple[tuple[float, float, float, float], tuple[float, float, float, float], list[dict]]] = []
    for i, (orig_i, norm_i, dr_i) in enumerate(raw_items):
        if used[i]:
            continue
        used[i] = True
        o_box = orig_i
        n_box = norm_i
        drs = [dr_i]
        # Look ahead for vertically aligned small dot/part within same x-column
        for j in range(i + 1, len(raw_items)):
            if used[j]:
                continue
            orig_j, norm_j, dr_j = raw_items[j]
            if norm_j[0] > n_box[2] + 1.5:
                break
            x_overlap = min(n_box[2], norm_j[2]) - max(n_box[0], norm_j[0])
            combined_h = max(n_box[3], norm_j[3]) - min(n_box[1], norm_j[1])
            combined_w = max(n_box[2], norm_j[2]) - min(n_box[0], norm_j[0])
            small_part = (norm_j[3] - norm_j[1] <= 3.0) or (n_box[3] - n_box[1] <= 3.0)
            if small_part and x_overlap >= -0.5 and combined_h <= 12.5 and combined_w <= 10.0:
                used[j] = True
                o_box = (min(o_box[0], orig_j[0]), min(o_box[1], orig_j[1]), max(o_box[2], orig_j[2]), max(o_box[3], orig_j[3]))
                n_box = (min(n_box[0], norm_j[0]), min(n_box[1], norm_j[1]), max(n_box[2], norm_j[2]), max(n_box[3], norm_j[3]))
                drs.append(dr_j)
        grouped.append((o_box, n_box, drs))

    glyphs: list[GlyphInstance] = []
    tmp_doc = pymupdf.open()
    try:
        for o_box, n_box, drs in grouped:
            # Suppress overprinted duplicate vector glyphs (e.g. synthetic bold drawn twice)
            if any(
                abs(g.norm_bbox[0] - n_box[0]) <= 1.2
                and abs(g.norm_bbox[1] - n_box[1]) <= 1.2
                and abs(g.norm_bbox[2] - n_box[2]) <= 1.2
                and abs(g.norm_bbox[3] - n_box[3]) <= 1.2
                for g in glyphs[-12:]
            ):
                continue
            res = rasterize_vector_drawings_group(drs, n_box, table_bbox, degrees=degrees, tmp_doc=tmp_doc)
            if res is None:
                continue
            grid, asp = res
            glyphs.append(GlyphInstance(orig_bbox=o_box, norm_bbox=n_box, grid=grid, aspect=asp))
    finally:
        tmp_doc.close()
    return glyphs


def _estimate_glyph_line_geometry(glyphs: list[GlyphInstance]) -> list[tuple[float, float]]:
    """Estimate (rel_height, baseline_rel) for each glyph using provisional horizontal line bands."""
    if not glyphs:
        return []
    indexed = sorted(
        enumerate(glyphs),
        key=lambda ig: ((ig[1].norm_bbox[1] + ig[1].norm_bbox[3]) / 2.0, ig[1].norm_bbox[0]),
    )
    lines: list[list[tuple[int, GlyphInstance]]] = []
    cur: list[tuple[int, GlyphInstance]] = []
    mean_mid = 0.0
    body_cnt = 0
    mean_h = 8.0

    for orig_i, g in indexed:
        gt, gb = g.norm_bbox[1], g.norm_bbox[3]
        gh = gb - gt
        gmid = (gt + gb) / 2.0
        if not cur:
            cur = [(orig_i, g)]
            mean_mid = gmid
            body_cnt = 1 if gh >= 3.5 else 0
            mean_h = gh if gh >= 3.5 else 8.0
        else:
            tol = max(2.5, mean_h * 0.45)
            is_small = gh < 3.5
            if (is_small and mean_mid - mean_h * 0.6 <= gmid <= mean_mid + mean_h * 0.65) or (
                not is_small and abs(gmid - mean_mid) <= tol
            ):
                cur.append((orig_i, g))
                if not is_small:
                    body_cnt += 1
                    mean_mid = (mean_mid * (body_cnt - 1) + gmid) / body_cnt if body_cnt > 1 else gmid
                    mean_h = (mean_h * (body_cnt - 1) + gh) / body_cnt if body_cnt > 1 else gh
            else:
                lines.append(cur)
                cur = [(orig_i, g)]
                mean_mid = gmid
                body_cnt = 1 if gh >= 3.5 else 0
                mean_h = gh if gh >= 3.5 else 8.0
    if cur:
        lines.append(cur)

    out: list[tuple[float, float]] = [(1.0, 0.0)] * len(glyphs)
    for ln in lines:
        tall_heights = sorted(g.norm_bbox[3] - g.norm_bbox[1] for _, g in ln if (g.norm_bbox[3] - g.norm_bbox[1]) >= 4.0)
        cap_h = tall_heights[int(len(tall_heights) * 0.85)] if tall_heights else 8.0
        cap_h = max(4.0, cap_h)
        # Baseline is the median bottom y of tall non-descender body glyphs
        bots = sorted(g.norm_bbox[3] for _, g in ln if (g.norm_bbox[3] - g.norm_bbox[1]) >= cap_h * 0.65)
        base_y = bots[len(bots) // 2] if bots else max(g.norm_bbox[3] for _, g in ln)
        for orig_i, g in ln:
            gh = g.norm_bbox[3] - g.norm_bbox[1]
            out[orig_i] = (round(gh / cap_h, 3), round((base_y - g.norm_bbox[3]) / cap_h, 3))
    return out


def cluster_and_recognize_glyphs(
    glyphs: list[GlyphInstance],
    templates: list[FontTemplate],
    cluster_sim_threshold: float = 0.95,
) -> tuple[list[GlyphInstance], int]:
    """Cluster geometrically identical glyphs (with scale & baseline) and match per-font."""
    if not glyphs:
        return [], 0

    line_geom = _estimate_glyph_line_geometry(glyphs)

    # Cluster by normalized shape + aspect + relative height + baseline position
    clusters: list[tuple[tuple[float, ...], float, float, float, list[int]]] = []
    for idx, g in enumerate(glyphs):
        rel_h, base_rel = line_geom[idx]
        placed = False
        for c_grid, c_asp, c_rh, c_br, members in clusters:
            if (
                abs(g.aspect - c_asp) <= 0.20
                and abs(rel_h - c_rh) <= 0.16
                and abs(base_rel - c_br) <= 0.25
                and _cosine_similarity(g.grid, c_grid) >= cluster_sim_threshold
            ):
                members.append(idx)
                placed = True
                break
        if not placed:
            clusters.append((g.grid, g.aspect, rel_h, base_rel, [idx]))

    # Group templates by font_name to avoid indiscriminate cross-font competition
    by_font: dict[str, list[FontTemplate]] = {}
    for t in templates:
        by_font.setdefault(t.font_name, []).append(t)

    def _geom_compatible(c_asp: float, c_rh: float, c_br: float, t: FontTemplate) -> bool:
        if abs(c_asp - t.aspect) > 0.35:
            return False
        if abs(c_rh - t.rel_height) > 0.21:
            return False
        if abs(c_br - t.baseline_rel) > 0.35:
            return False
        return True

    # Pass 1: Vote for the dominant font family(ies) using clear geometric matches
    font_votes: dict[str, int] = {}
    for c_grid, c_asp, c_rh, c_br, members in clusters:
        best_sim = 0.0
        best_font = ""
        for t in templates:
            if not _geom_compatible(c_asp, c_rh, c_br, t):
                continue
            sim = _cosine_similarity(c_grid, t.grid)
            if sim > best_sim:
                best_sim = sim
                best_font = t.font_name
        if best_sim >= 0.85 and best_font:
            font_votes[best_font] = font_votes.get(best_font, 0) + len(members)

    top_fonts = [fn for fn, _ in sorted(font_votes.items(), key=lambda kv: kv[1], reverse=True)[:4]]
    active_templates = [t for fn in top_fonts for t in by_font.get(fn, [])]
    if not active_templates:
        active_templates = templates

    # Pass 2: Match each cluster against active font templates (fallback to all if best < 0.85)
    recognized = list(glyphs)
    for cid, (c_grid, c_asp, c_rh, c_br, members) in enumerate(clusters):
        best_per_char: dict[str, float] = {}
        for pool in (active_templates, templates):
            for t in pool:
                if not _geom_compatible(c_asp, c_rh, c_br, t):
                    continue
                sim = _cosine_similarity(c_grid, t.grid)
                if t.char not in best_per_char or sim > best_per_char[t.char]:
                    best_per_char[t.char] = sim
            if best_per_char and max(best_per_char.values()) >= 0.85:
                break

        if not best_per_char:
            for mi in members:
                g = recognized[mi]
                rh, br = line_geom[mi]
                recognized[mi] = GlyphInstance(
                    g.orig_bbox, g.norm_bbox, g.grid, g.aspect, cid, "?", 0.0, "unknown", (), rh, br
                )
            continue

        best_list = sorted(best_per_char.items(), key=lambda kv: kv[1], reverse=True)
        best_ch, best_sim = best_list[0]
        second_sim = best_list[1][1] if len(best_list) > 1 else 0.0
        margin = best_sim - second_sim

        # Genuine ambiguity calibration: require both high similarity AND clear margin
        if best_sim < 0.65:
            status = "unknown"
            assigned = "?"
        elif best_sim < 0.78 or margin < 0.025:
            status = "ambiguous"
            assigned = best_ch
        else:
            status = "high_confidence"
            assigned = best_ch

        cands = tuple((ch, round(min(1.0, sc), 3)) for ch, sc in best_list[:5])
        for mi in members:
            g = recognized[mi]
            rh, br = line_geom[mi]
            recognized[mi] = GlyphInstance(
                g.orig_bbox,
                g.norm_bbox,
                g.grid,
                g.aspect,
                cid,
                assigned,
                round(min(1.0, best_sim), 3),
                status,
                cands,
                rh,
                br,
            )
    return recognized, len(clusters)


def _is_numeric_context_word(wd: list[GlyphInstance], cap_h: float) -> bool:
    """Distinguish numeric/decimal/date tokens from mixed alphanumeric or prose tokens using candidate evidence."""
    if not wd:
        return False
    if any(g.status == "high_confidence" and g.char.isalpha() for g in wd):
        return False

    digit_cnt = 0
    zero_cand_cnt = 0
    unknown_cnt = 0
    has_interior_sep = False
    n = len(wd)

    for idx, g in enumerate(wd):
        gh = g.norm_bbox[3] - g.norm_bbox[1]
        cand_map = dict(g.candidates)
        if g.char.isdigit():
            digit_cnt += 1
        if g.status == "unknown":
            unknown_cnt += 1
            if 0 < idx < n - 1:
                has_interior_sep = True
            continue
        if g.char in "0123456789.,-%()/":
            if g.char in ".," and 0 < idx < n - 1:
                has_interior_sep = True
            continue
        if g.status != "high_confidence":
            if "0" in cand_map and cand_map["0"] >= 0.70:
                zero_cand_cnt += 1
            is_tiny_dot = gh <= cap_h * 0.35 and "." in cand_map and cand_map["."] >= 0.75
            if is_tiny_dot and 0 < idx < n - 1:
                has_interior_sep = True
                continue
            if g.char in "OoIlD" or any(c in "0123456789.,-%/" and sc >= 0.70 for c, sc in g.candidates):
                continue
        return False

    if unknown_cnt > max(1, n // 4):
        return False
    if digit_cnt >= 1:
        return True
    # Pure-zero decimal tokens such as "0.00" misread as "D?DD", "D₹DD", or "O.OO"
    if n >= 3 and has_interior_sep and zero_cand_cnt >= 2:
        return True
    return False


def _apply_line_height_and_numeric_disambiguation(line_glyphs: list[GlyphInstance]) -> list[GlyphInstance]:
    """Populate contextual resolution fields without altering original visual recognition fields."""
    if not line_glyphs:
        return line_glyphs
    heights = sorted(g.norm_bbox[3] - g.norm_bbox[1] for g in line_glyphs if g.norm_bbox[3] - g.norm_bbox[1] >= 4.0)
    cap_h = heights[int(len(heights) * 0.85)] if heights else 8.0

    # Group into provisional words by horizontal gap
    avg_h = max(6.0, cap_h)
    word_gap = max(2.0, avg_h * 0.30)
    words: list[list[GlyphInstance]] = []
    cur: list[GlyphInstance] = [line_glyphs[0]]
    for g in line_glyphs[1:]:
        if g.norm_bbox[0] - cur[-1].norm_bbox[2] > word_gap:
            words.append(cur)
            cur = [g]
        else:
            cur.append(g)
    words.append(cur)

    updated: list[GlyphInstance] = []
    for wd in words:
        is_numeric_word = _is_numeric_context_word(wd, cap_h)
        n = len(wd)
        for idx, g in enumerate(wd):
            res_ch = g.char
            method = "visual"
            evidence = ""
            res_conf = g.confidence
            gh = g.norm_bbox[3] - g.norm_bbox[1]
            cand_map = dict(g.candidates)
            cand_chars = set(cand_map.keys())
            if is_numeric_word and g.status == "ambiguous":
                if 0 < idx < n - 1 and gh <= cap_h * 0.35 and "." in cand_map and cand_map["."] >= 0.75 and g.char != ".":
                    res_ch = "."
                    method = "numeric_word_context"
                    evidence = "interior_dot_geometry_with_dot_candidate"
                    res_conf = cand_map["."]
                elif g.char in ("O", "o", "D") and "0" in cand_chars and cand_map["0"] >= 0.70:
                    res_ch = "0"
                    method = "numeric_word_context"
                    evidence = "numeric_token_with_zero_candidate"
                    res_conf = cand_map["0"]
                elif g.char in ("I", "l") and "1" in cand_chars and cand_map["1"] >= 0.70:
                    res_ch = "1"
                    method = "numeric_word_context"
                    evidence = "numeric_token_with_one_candidate"
                    res_conf = cand_map["1"]
                elif g.char == "1" and "1" in cand_chars:
                    res_ch = "1"
                    method = "numeric_word_context"
                    evidence = "numeric_token_confirms_digit_one"
                    res_conf = cand_map["1"]
                elif g.char == "0" and "0" in cand_chars:
                    res_ch = "0"
                    method = "numeric_word_context"
                    evidence = "numeric_token_confirms_digit_zero"
                    res_conf = cand_map["0"]
            elif not is_numeric_word and g.status == "ambiguous":
                if g.char in ("0", "O") and gh < cap_h * 0.78 and "o" in cand_chars:
                    res_ch = "o"
                    method = "alpha_word_context"
                    evidence = "x_height_below_cap_with_o_candidate"
                    res_conf = cand_map["o"]
                elif g.char == "1" and gh < cap_h * 0.85 and "l" in cand_chars:
                    res_ch = "l"
                    method = "alpha_word_context"
                    evidence = "alpha_token_with_l_candidate"
                    res_conf = cand_map["l"]

            updated.append(
                GlyphInstance(
                    orig_bbox=g.orig_bbox,
                    norm_bbox=g.norm_bbox,
                    grid=g.grid,
                    aspect=g.aspect,
                    cluster_id=g.cluster_id,
                    char=g.char,
                    confidence=g.confidence,
                    status=g.status,
                    candidates=g.candidates,
                    rel_height=g.rel_height,
                    baseline_rel=g.baseline_rel,
                    resolved_char=res_ch,
                    resolution_method=method,
                    resolution_evidence=evidence,
                    resolution_confidence=res_conf,
                )
            )
    return updated


def reconstruct_text_lines(glyphs: list[GlyphInstance]) -> list[tuple[tuple[float, float, float, float], str, list[GlyphInstance]]]:
    """Group recognized glyphs into reading-order lines using running-mean baseline centers."""
    if not glyphs:
        return []
    ordered = sorted(glyphs, key=lambda g: ((g.norm_bbox[1] + g.norm_bbox[3]) / 2.0, g.norm_bbox[0]))
    lines_raw: list[list[GlyphInstance]] = []
    cur: list[GlyphInstance] = []
    mean_mid = 0.0
    body_cnt = 0
    mean_h = 8.0

    for g in ordered:
        gt, gb = g.norm_bbox[1], g.norm_bbox[3]
        gh = gb - gt
        gmid = (gt + gb) / 2.0
        if not cur:
            cur = [g]
            mean_mid = gmid
            body_cnt = 1 if gh >= 3.5 else 0
            mean_h = gh if gh >= 3.5 else 8.0
        else:
            tol = max(2.5, mean_h * 0.45)
            # Punctuation/dots sit near the bottom of the line (up to +0.55 * mean_h below mean_mid)
            is_small = gh < 3.5
            if (is_small and mean_mid - mean_h * 0.6 <= gmid <= mean_mid + mean_h * 0.65) or (
                not is_small and abs(gmid - mean_mid) <= tol
            ):
                cur.append(g)
                if not is_small:
                    body_cnt += 1
                    mean_mid = (mean_mid * (body_cnt - 1) + gmid) / body_cnt if body_cnt > 1 else gmid
                    mean_h = (mean_h * (body_cnt - 1) + gh) / body_cnt if body_cnt > 1 else gh
            else:
                lines_raw.append(cur)
                cur = [g]
                mean_mid = gmid
                body_cnt = 1 if gh >= 3.5 else 0
                mean_h = gh if gh >= 3.5 else 8.0
    if cur:
        lines_raw.append(cur)

    lines_out: list[tuple[tuple[float, float, float, float], str, list[GlyphInstance]]] = []
    for ln in lines_raw:
        ln.sort(key=lambda g: g.norm_bbox[0])
        ln = _apply_line_height_and_numeric_disambiguation(ln)
        heights = [g.norm_bbox[3] - g.norm_bbox[1] for g in ln if g.norm_bbox[3] - g.norm_bbox[1] >= 4.0]
        med_h = sorted(heights)[len(heights) // 2] if heights else 8.0
        word_gap = max(2.0, med_h * 0.30)

        parts: list[str] = []
        prev_x1: float | None = None
        for g in ln:
            if prev_x1 is not None and (g.norm_bbox[0] - prev_x1) > word_gap:
                parts.append(" ")
            parts.append(g.resolved_char or g.char)
            prev_x1 = g.norm_bbox[2]
        lbox = (
            min(g.norm_bbox[0] for g in ln),
            min(g.norm_bbox[1] for g in ln),
            max(g.norm_bbox[2] for g in ln),
            max(g.norm_bbox[3] for g in ln),
        )
        lines_out.append((lbox, "".join(parts), ln))
    return lines_out


def _refine_vector_table_bbox(
    fpg: pymupdf.Page,
    seed_bbox: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Refine table bbox using connected vector lines/rects so clipped edges expand and non-table headers trim."""
    pw, ph = float(fpg.rect.width), float(fpg.rect.height)
    prims: list[tuple[float, float, float, float]] = []
    for d in fpg.get_drawings():
        r = d.get("rect")
        if not r:
            continue
        b = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
        w, h = b[2] - b[0], b[3] - b[1]
        if w > pw * 0.92 and h > ph * 0.92:
            continue
        if (w >= 25.0 and h <= 3.5) or (h >= 25.0 and w <= 3.5) or (w >= 20.0 and h >= 8.0):
            prims.append(b)
    if not prims:
        return seed_bbox

    def _overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float], tol: float = 0.8) -> bool:
        return not (a[2] < b[0] - tol or b[2] < a[0] - tol or a[3] < b[1] - tol or b[3] < a[1] - tol)

    comp = [b for b in prims if _overlaps(b, seed_bbox, tol=0.8)]
    if not comp:
        return seed_bbox

    changed = True
    while changed:
        changed = False
        ubox = (
            min(b[0] for b in comp),
            min(b[1] for b in comp),
            max(b[2] for b in comp),
            max(b[3] for b in comp),
        )
        for b in prims:
            if b not in comp and _overlaps(b, ubox, tol=0.8):
                comp.append(b)
                changed = True

    if len(comp) < 4:
        return seed_bbox

    cx0 = min(b[0] for b in comp)
    cy0 = min(b[1] for b in comp)
    cx1 = max(b[2] for b in comp)
    cy1 = max(b[3] for b in comp)
    # Preserve seed bottom/top if component misses an unbordered total line within 20pt,
    # but allow trimming large non-table header strips (>30pt) that contain no vector lines.
    if cx0 < seed_bbox[0] or (cx0 - seed_bbox[0]) > 30.0:
        rx0 = max(0.0, cx0 - 1.0)
    else:
        rx0 = min(seed_bbox[0], cx0)
    if cx1 > seed_bbox[2] or (seed_bbox[2] - cx1) > 30.0:
        rx1 = min(pw, cx1 + 1.0)
    else:
        rx1 = max(seed_bbox[2], cx1)
    ry0 = min(seed_bbox[1], cy0) if (cy0 - seed_bbox[1]) <= 30.0 else max(0.0, cy0 - 1.0)
    ry1 = max(seed_bbox[3], cy1) if (seed_bbox[3] - cy1) <= 30.0 else min(ph, cy1 + 1.0)
    return (rx0, ry0, rx1, ry1)


def _cluster_coords(vals: list[float], tol: float = 3.0) -> list[float]:
    if not vals:
        return []
    s = sorted(vals)
    clusters: list[list[float]] = [[s[0]]]
    for v in s[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _build_vector_grid_from_drawings(
    drawings: list[dict],
    table_bbox: tuple[float, float, float, float],
    degrees: int,
) -> list[list[tuple[float, float, float, float] | None]] | None:
    """Build non-overlapping reading-order grid cells from vector lines and rectangles."""
    norm_tbox = _rotate_rect(table_bbox, table_bbox, degrees)
    tw = max(1.0, norm_tbox[2] - norm_tbox[0])
    th = max(1.0, norm_tbox[3] - norm_tbox[1])

    xs: list[float] = [norm_tbox[0], norm_tbox[2]]
    ys: list[float] = [norm_tbox[1], norm_tbox[3]]
    v_count = 0
    h_count = 0

    for d in drawings:
        r = d.get("rect")
        if not r:
            continue
        rb = _rotate_rect((float(r.x0), float(r.y0), float(r.x1), float(r.y1)), table_bbox, degrees)
        w, h = rb[2] - rb[0], rb[3] - rb[1]
        if w <= 3.5 and h >= max(20.0, th * 0.15):
            xs.append((rb[0] + rb[2]) / 2.0)
            v_count += 1
        elif h <= 3.5 and w >= max(20.0, tw * 0.15):
            ys.append((rb[1] + rb[3]) / 2.0)
            h_count += 1
        elif w >= 20.0 and h >= 8.0:
            if h >= th * 0.15:
                xs.extend([rb[0], rb[2]])
            if w >= tw * 0.15:
                ys.extend([rb[1], rb[3]])

    if v_count == 0 and h_count == 0:
        return None
    col_xs = _cluster_coords(xs, tol=3.5)
    row_ys = _cluster_coords(ys, tol=3.5)
    if len(col_xs) < 3 or len(row_ys) < 3:
        return None

    grid: list[list[tuple[float, float, float, float] | None]] = []
    for r in range(len(row_ys) - 1):
        row: list[tuple[float, float, float, float] | None] = []
        for c in range(len(col_xs) - 1):
            row.append((col_xs[c], row_ys[r], col_xs[c + 1], row_ys[r + 1]))
        grid.append(row)
    return grid


def reconstruct_cells_from_vector_grid(
    glyphs: list[GlyphInstance],
    grid_rows: list[list[tuple[float, float, float, float] | None]],
    table_bbox: tuple[float, float, float, float],
    degrees: int,
    already_normalized: bool = False,
) -> list[list[str]]:
    """Assign recognized glyphs to unique vector grid cells (single-owner), splitting multi-line aligned sub-rows."""
    norm_cells: list[tuple[int, int, tuple[float, float, float, float]]] = []
    for r_idx, r_cells in enumerate(grid_rows):
        for c_idx, c_box in enumerate(r_cells):
            if c_box is None:
                continue
            nb = c_box if already_normalized else _rotate_rect(c_box, table_bbox, degrees)
            norm_cells.append((r_idx, c_idx, nb))

    # Strict single-owner glyph assignment: each glyph belongs to at most one cell
    cell_glyphs_map: dict[tuple[int, int], list[GlyphInstance]] = {}
    for g in glyphs:
        gx = (g.norm_bbox[0] + g.norm_bbox[2]) / 2.0
        gy = (g.norm_bbox[1] + g.norm_bbox[3]) / 2.0
        best_key: tuple[int, int] | None = None
        best_dist = float("inf")
        for r_idx, c_idx, (cx0, ctop, cx1, cbot) in norm_cells:
            if cx0 <= gx <= cx1 and ctop <= gy <= cbot:
                dist = abs(gx - (cx0 + cx1) / 2.0) + abs(gy - (ctop + cbot) / 2.0)
                if dist < best_dist:
                    best_dist = dist
                    best_key = (r_idx, c_idx)
        if best_key is None:
            for r_idx, c_idx, (cx0, ctop, cx1, cbot) in norm_cells:
                if (cx0 - 1.5 <= gx <= cx1 + 1.5) and (ctop - 1.5 <= gy <= cbot + 1.5):
                    dx = max(0.0, cx0 - gx, gx - cx1)
                    dy = max(0.0, ctop - gy, gy - cbot)
                    dist = dx * dx + dy * dy
                    if dist < best_dist:
                        best_dist = dist
                        best_key = (r_idx, c_idx)
        if best_key is not None:
            cell_glyphs_map.setdefault(best_key, []).append(g)

    matrix: list[list[str]] = []
    for r_idx, r_cells in enumerate(grid_rows):
        num_cols = len(r_cells)
        cell_lines_per_col: list[list[tuple[float, float, str]]] = [[] for _ in range(num_cols)]
        for c_idx in range(num_cols):
            cell_glyphs = cell_glyphs_map.get((r_idx, c_idx))
            if not cell_glyphs:
                continue
            for lbox, txt, _ in reconstruct_text_lines(cell_glyphs):
                if txt.strip():
                    cell_lines_per_col[c_idx].append((lbox[1], lbox[3], txt.strip()))

        # Check if this grid row is a tall container holding multiple aligned sub-rows across columns
        max_lines = max((len(cl) for cl in cell_lines_per_col), default=0)
        if max_lines >= 2 and sum(1 for cl in cell_lines_per_col if len(cl) >= 2) >= 2:
            # Group sub-lines across columns using running-mean vertical center (prevents chaining)
            all_sub = sorted(
                [(lt, lb, ci, txt) for ci, cl in enumerate(cell_lines_per_col) for lt, lb, txt in cl],
                key=lambda x: ((x[0] + x[1]) / 2.0, x[2]),
            )
            sub_rows: list[list[str]] = []
            cur_row = [""] * num_cols
            mean_mid = (all_sub[0][0] + all_sub[0][1]) / 2.0
            mean_h = max(6.0, all_sub[0][1] - all_sub[0][0])
            cnt = 0
            for lt, lb, ci, txt in all_sub:
                mid = (lt + lb) / 2.0
                lh = max(6.0, lb - lt)
                if cnt == 0 or abs(mid - mean_mid) <= max(2.5, mean_h * 0.45):
                    cur_row[ci] = f"{cur_row[ci]} {txt}".strip() if cur_row[ci] else txt
                    cnt += 1
                    mean_mid = (mean_mid * (cnt - 1) + mid) / cnt if cnt > 1 else mid
                    mean_h = (mean_h * (cnt - 1) + lh) / cnt if cnt > 1 else lh
                else:
                    if any(cur_row):
                        sub_rows.append(cur_row)
                    cur_row = [""] * num_cols
                    cur_row[ci] = txt
                    mean_mid = mid
                    mean_h = lh
                    cnt = 1
            if any(cur_row):
                sub_rows.append(cur_row)
            matrix.extend(sub_rows)
        else:
            row_out = [
                " ".join(txt for _, _, txt in cl)
                for cl in cell_lines_per_col
            ]
            matrix.append(row_out)
    return matrix


def reconstruct_cells_inferred(glyphs: list[GlyphInstance]) -> list[list[str]]:
    """Fallback structure reconstruction when no orthogonal grid exists (e.g. rotated schedules)."""
    lines = reconstruct_text_lines(glyphs)
    if not lines:
        return []

    # Split each line into horizontal phrases separated by wide gaps
    row_phrases: list[list[tuple[float, float, str]]] = []
    for _, _, ln in lines:
        heights = [g.norm_bbox[3] - g.norm_bbox[1] for g in ln if g.norm_bbox[3] - g.norm_bbox[1] >= 4.0]
        med_h = sorted(heights)[len(heights) // 2] if heights else 8.0
        phrase_gap = max(8.0, med_h * 1.1)
        word_gap = max(2.0, med_h * 0.30)

        phrases: list[tuple[float, float, str]] = []
        px0 = ln[0].norm_bbox[0]
        px1 = ln[0].norm_bbox[2]
        buf = [ln[0].char]
        for g in ln[1:]:
            gap = g.norm_bbox[0] - px1
            out_ch = g.resolved_char or g.char
            if gap > phrase_gap:
                phrases.append((px0, px1, "".join(buf).strip()))
                px0, px1, buf = g.norm_bbox[0], g.norm_bbox[2], [out_ch]
            else:
                if gap > word_gap:
                    buf.append(" ")
                buf.append(out_ch)
                px1 = max(px1, g.norm_bbox[2])
        phrases.append((px0, px1, "".join(buf).strip()))
        row_phrases.append(phrases)

    # Infer column intervals from non-outlier phrases (ignore wide title/header spans >= 35 chars)
    intervals = sorted(
        (px0, px1)
        for phs in row_phrases
        for px0, px1, txt in phs
        if txt and len(txt) < 35
    )
    if not intervals:
        intervals = sorted((px0, px1) for phs in row_phrases for px0, px1, txt in phs if txt)
    if not intervals:
        return []
    cols: list[tuple[float, float]] = []
    for ix0, ix1 in intervals:
        placed = False
        for ci, (cx0, cx1) in enumerate(cols):
            if not (ix1 < cx0 - 4.0 or cx1 < ix0 - 4.0):
                cols[ci] = (min(cx0, ix0), max(cx1, ix1))
                placed = True
                break
        if not placed:
            cols.append((ix0, ix1))
    cols.sort(key=lambda c: c[0])
    if len(cols) < 2:
        return []
    # If too many narrow intervals were produced (e.g. wide rotated schedule), merge close columns
    while len(cols) > 20:
        min_gap_idx = min(range(len(cols) - 1), key=lambda k: cols[k + 1][0] - cols[k][1])
        merged_col = (cols[min_gap_idx][0], max(cols[min_gap_idx][1], cols[min_gap_idx + 1][1]))
        cols = cols[:min_gap_idx] + [merged_col] + cols[min_gap_idx + 2 :]

    matrix: list[list[str]] = []
    for phs in row_phrases:
        row_cells = [""] * len(cols)
        for px0, px1, txt in phs:
            pc = (px0 + px1) / 2.0
            ci = min(
                range(len(cols)),
                key=lambda k: 0.0 if cols[k][0] <= pc <= cols[k][1] else min(abs(pc - cols[k][0]), abs(pc - cols[k][1])),
            )
            row_cells[ci] = f"{row_cells[ci]} {txt}".strip() if row_cells[ci] else txt
        if any(row_cells):
            matrix.append(row_cells)
    return matrix


def reconstruct_vector_table_region(
    fpg: pymupdf.Page,
    page_number: int,
    table_bbox: tuple[float, float, float, float],
    templates: list[FontTemplate],
    grid_rows: list[list[tuple[float, float, float, float] | None]] | None = None,
) -> tuple[list[list[str]], VectorReconstructionDiagnostics, list[GlyphInstance]]:
    """Reconstruct a single vector-outlined table region from its PDF drawings."""
    t0 = time.perf_counter()
    refined_bbox = _refine_vector_table_bbox(fpg, table_bbox)
    drawings = extract_region_drawings(fpg, refined_bbox)
    degrees = detect_glyph_rotation(drawings, table_bbox=refined_bbox, templates=templates)
    glyphs = segment_vector_glyphs(drawings, refined_bbox, degrees=degrees)
    recognized, cluster_cnt = cluster_and_recognize_glyphs(glyphs, templates)

    hi_cnt = sum(1 for g in recognized if g.status == "high_confidence")
    amb_cnt = sum(1 for g in recognized if g.status == "ambiguous")
    unk_cnt = sum(1 for g in recognized if g.status == "unknown")

    rx0, ry0, rx1, ry1 = refined_bbox
    grid_drawings = [
        dr
        for dr in fpg.get_drawings()
        if dr.get("rect")
        and not (
            dr["rect"].x1 < rx0 - 1.0
            or rx1 < dr["rect"].x0 - 1.0
            or dr["rect"].y1 < ry0 - 1.0
            or ry1 < dr["rect"].y0 - 1.0
        )
    ]
    vec_grid = _build_vector_grid_from_drawings(grid_drawings, refined_bbox, degrees)
    ft_cols = max((len(r) for r in grid_rows), default=0) if grid_rows else 0
    vec_cols = max((len(r) for r in vec_grid), default=0) if vec_grid else 0

    if vec_grid and vec_cols >= 2 and (not grid_rows or ft_cols < 2 or vec_cols >= ft_cols):
        matrix = reconstruct_cells_from_vector_grid(recognized, vec_grid, refined_bbox, degrees=degrees, already_normalized=True)
    elif grid_rows and len(grid_rows) >= 2 and ft_cols >= 2:
        matrix = reconstruct_cells_from_vector_grid(recognized, grid_rows, refined_bbox, degrees=degrees)
    else:
        matrix = reconstruct_cells_inferred(recognized)

    elapsed = round(time.perf_counter() - t0, 3)
    if not matrix or len(matrix) < 2:
        status = "rejected_empty_structure"
    elif recognized and (unk_cnt / len(recognized)) > 0.35:
        status = "rejected_low_confidence"
    else:
        status = "reconstructed"

    diag = VectorReconstructionDiagnostics(
        page_number=page_number,
        bbox=refined_bbox,
        rotated_degrees=degrees,
        total_glyphs=len(recognized),
        cluster_count=cluster_cnt,
        high_confidence_count=hi_cnt,
        ambiguous_count=amb_cnt,
        unknown_count=unk_cnt,
        elapsed_seconds=elapsed,
        status=status,
    )
    return matrix, diag, recognized
