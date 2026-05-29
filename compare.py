#!/usr/bin/env python3
"""
Side-by-side SQL diff renderer for CU0200 SQL files vs BBRA004 YML queries.

For each .sql file in SQL_DIR matching the SQL_PREFIX, find the YML file in
YML_DIR with the matching base name (strip prefix), extract its `query:` field,
and render a side-by-side colored diff as a PNG named after the .sql file.
"""

from __future__ import annotations

import difflib
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFont

# ----- Paths -----------------------------------------------------------------

ROOT = Path("/home/sid/ims")
SQL_DIR = ROOT / "bbng-support-tool" / "prisma" / "remote" / "sql"
YML_DIR = ROOT / "bbng-support_retool" / "apps" / "BBRA004"
OUT_DIR = ROOT / "sql-diff" / "images"
SQL_PREFIX = "CU0200_"
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

# ----- Visual constants ------------------------------------------------------

FONT_SIZE = 16
LINE_PAD = 6
PADDING = 24
GUTTER = 28          # space between left and right panes
LINE_NO_PAD = 12     # gap after line number
HEADER_HEIGHT = 64
LEGEND_HEIGHT = 38
PANE_LABEL_HEIGHT = 42

# Colors (R, G, B)
BG = (250, 250, 252)
HEADER_BG = (38, 50, 72)
HEADER_FG = (245, 248, 252)
SUBHEADER_FG = (180, 195, 215)
PANE_BG = (255, 255, 255)
PANE_BORDER = (215, 220, 230)
LINE_NO_BG = (240, 242, 248)
LINE_NO_FG = (140, 150, 165)
TEXT_FG = (30, 35, 45)

# Pane label colors
RETOOL_LABEL_BG = (108, 92, 231)   # purple — Retool brand-ish
NEXTJS_LABEL_BG = (24, 28, 36)     # near-black — Next.js brand-ish
LABEL_FG = (255, 255, 255)
LABEL_SUB_FG = (190, 195, 210)

# Line-level diff highlights
EQUAL_BG = None
ADD_BG = (220, 245, 220)         # right-side added
DEL_BG = (250, 220, 220)         # left-side removed
CHANGE_LEFT_BG = (252, 235, 215)   # changed line (left)
CHANGE_RIGHT_BG = (235, 245, 215)  # changed line (right)
EMPTY_BG = (245, 246, 250)       # filler line

# Intra-line highlights (overlay rectangles)
INTRA_DEL_BG = (248, 180, 180)
INTRA_ADD_BG = (180, 230, 180)

# ----- Data ------------------------------------------------------------------

@dataclass
class Pair:
    name: str            # e.g. "deleteBaItemAttributes"
    sql_path: Path
    yml_path: Path


def find_pairs() -> list[Pair]:
    pairs: list[Pair] = []
    for sql_path in sorted(SQL_DIR.glob(f"{SQL_PREFIX}*.sql")):
        base = sql_path.stem[len(SQL_PREFIX):]
        yml_path = YML_DIR / f"{base}.yml"
        if not yml_path.exists():
            print(f"  skip (no matching yml): {sql_path.name}")
            continue
        pairs.append(Pair(name=base, sql_path=sql_path, yml_path=yml_path))
    return pairs


def extract_query_from_yml(yml_path: Path) -> str:
    """Walk the Retool yml and return the value of the `query:` field."""
    data = yaml.safe_load(yml_path.read_text())
    ordered = data.get("template", {}).get("ordered", [])
    for entry in ordered:
        if isinstance(entry, dict) and "query" in entry:
            q = entry["query"]
            return q if isinstance(q, str) else str(q)
    raise ValueError(f"no `query:` field found in {yml_path}")


# ----- Diff computation ------------------------------------------------------

@dataclass
class DiffRow:
    left: str | None      # None means "filler"
    right: str | None
    left_tag: str         # 'equal' | 'delete' | 'change' | 'empty'
    right_tag: str        # 'equal' | 'insert' | 'change' | 'empty'
    intra: list[tuple[str, int, int, int, int]]  # (tag, l_start, l_end, r_start, r_end)


def build_rows(left_lines: list[str], right_lines: list[str]) -> list[DiffRow]:
    """Pair-up lines using difflib opcodes; produce filler rows for unbalanced blocks."""
    sm = difflib.SequenceMatcher(a=left_lines, b=right_lines, autojunk=False)
    rows: list[DiffRow] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append(DiffRow(left_lines[i1 + k], right_lines[j1 + k],
                                     "equal", "equal", []))
        elif tag == "replace":
            ln = max(i2 - i1, j2 - j1)
            for k in range(ln):
                li = i1 + k
                rj = j1 + k
                lval = left_lines[li] if li < i2 else None
                rval = right_lines[rj] if rj < j2 else None
                if lval is not None and rval is not None:
                    intra = intra_line_diff(lval, rval)
                    rows.append(DiffRow(lval, rval, "change", "change", intra))
                elif lval is not None:
                    rows.append(DiffRow(lval, None, "delete", "empty", []))
                else:
                    rows.append(DiffRow(None, rval, "empty", "insert", []))
        elif tag == "delete":
            for k in range(i2 - i1):
                rows.append(DiffRow(left_lines[i1 + k], None, "delete", "empty", []))
        elif tag == "insert":
            for k in range(j2 - j1):
                rows.append(DiffRow(None, right_lines[j1 + k], "empty", "insert", []))
    return rows


def intra_line_diff(a: str, b: str):
    """Return list of (tag, a_start, a_end, b_start, b_end) for char-level changes."""
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            out.append((tag, i1, i2, j1, j2))
    return out


# ----- Rendering -------------------------------------------------------------

def line_bg(tag: str):
    return {
        "equal": None,
        "delete": DEL_BG,
        "insert": ADD_BG,
        "change": CHANGE_LEFT_BG,   # overwritten for right side below
        "empty": EMPTY_BG,
    }[tag]


def render_pair(pair: Pair, left_text: str, right_text: str, title: str) -> Image.Image:
    font = ImageFont.truetype(FONT_PATH, FONT_SIZE)
    header_font = ImageFont.truetype(FONT_PATH, FONT_SIZE + 6)
    sub_font = ImageFont.truetype(FONT_PATH, FONT_SIZE - 2)

    left_lines = left_text.splitlines() or [""]
    right_lines = right_text.splitlines() or [""]
    rows = build_rows(left_lines, right_lines)

    # Measure characters
    ascent, descent = font.getmetrics()
    line_h = ascent + descent + LINE_PAD
    char_w = font.getlength("M")  # monospace assumption

    # Width sizing: pick max content cols per side
    def max_cols(side: str) -> int:
        m = 0
        for r in rows:
            v = r.left if side == "L" else r.right
            if v is not None and len(v) > m:
                m = len(v)
        return max(m, 30)

    left_cols = max_cols("L")
    right_cols = max_cols("R")

    line_no_width = int(char_w * 5) + LINE_NO_PAD * 2
    left_pane_w = line_no_width + int(char_w * (left_cols + 2))
    right_pane_w = line_no_width + int(char_w * (right_cols + 2))

    img_w = PADDING * 2 + left_pane_w + GUTTER + right_pane_w
    img_w = max(img_w, 980)
    body_h = line_h * len(rows) + 24
    img_h = HEADER_HEIGHT + LEGEND_HEIGHT + PANE_LABEL_HEIGHT + body_h + PADDING

    img = Image.new("RGB", (img_w, img_h), BG)
    draw = ImageDraw.Draw(img)

    # Header
    draw.rectangle([(0, 0), (img_w, HEADER_HEIGHT)], fill=HEADER_BG)
    draw.text((PADDING, 12), title, fill=HEADER_FG, font=header_font)
    draw.text((PADDING, 12 + FONT_SIZE + 12),
              "comparing Retool YML query vs Next.js SQL file",
              fill=SUBHEADER_FG, font=sub_font)

    # Legend
    legend_y = HEADER_HEIGHT + 8
    legend_items = [
        ("equal",   (235, 238, 245), "unchanged"),
        ("change",  CHANGE_LEFT_BG,  "changed line"),
        ("intra",   INTRA_DEL_BG,    "removed in YML"),
        ("intra+",  INTRA_ADD_BG,    "added in SQL"),
        ("del",     DEL_BG,          "only in YML"),
        ("ins",     ADD_BG,          "only in SQL"),
    ]
    x = PADDING
    for _, color, label in legend_items:
        draw.rectangle([(x, legend_y), (x + 16, legend_y + 16)],
                       fill=color, outline=(180, 185, 195))
        draw.text((x + 22, legend_y + 1), label, fill=TEXT_FG, font=sub_font)
        x += 22 + int(sub_font.getlength(label)) + 22

    # Pane positions
    label_top = HEADER_HEIGHT + LEGEND_HEIGHT
    body_top = label_top + PANE_LABEL_HEIGHT
    left_pane_x = PADDING
    right_pane_x = PADDING + left_pane_w + GUTTER

    # Pane labels — Retool (left), Next.js (right)
    label_font = ImageFont.truetype(FONT_PATH, FONT_SIZE + 1)
    label_sub = ImageFont.truetype(FONT_PATH, FONT_SIZE - 3)

    def draw_pane_label(x, w, bg, source, filename):
        draw.rectangle([(x, label_top), (x + w, label_top + PANE_LABEL_HEIGHT)],
                       fill=bg)
        draw.text((x + LINE_NO_PAD, label_top + 6),
                  source, fill=LABEL_FG, font=label_font)
        src_w = int(label_font.getlength(source))
        draw.text((x + LINE_NO_PAD + src_w + 10, label_top + 11),
                  filename, fill=LABEL_SUB_FG, font=label_sub)

    draw_pane_label(left_pane_x, left_pane_w, RETOOL_LABEL_BG,
                    "Retool", pair.yml_path.name)
    draw_pane_label(right_pane_x, right_pane_w, NEXTJS_LABEL_BG,
                    "Next.js", pair.sql_path.name)

    # Draw panes background
    draw.rectangle([(left_pane_x, body_top),
                    (left_pane_x + left_pane_w, body_top + body_h)],
                   fill=PANE_BG, outline=PANE_BORDER)
    draw.rectangle([(right_pane_x, body_top),
                    (right_pane_x + right_pane_w, body_top + body_h)],
                   fill=PANE_BG, outline=PANE_BORDER)

    # Line-number gutters
    draw.rectangle([(left_pane_x, body_top),
                    (left_pane_x + line_no_width, body_top + body_h)],
                   fill=LINE_NO_BG)
    draw.rectangle([(right_pane_x, body_top),
                    (right_pane_x + line_no_width, body_top + body_h)],
                   fill=LINE_NO_BG)

    # Render rows
    y = body_top + 12
    left_no = 0
    right_no = 0
    for row in rows:
        # Background fills
        l_bg = line_bg(row.left_tag)
        r_bg = CHANGE_RIGHT_BG if row.right_tag == "change" else line_bg(row.right_tag)
        if l_bg:
            draw.rectangle([(left_pane_x + line_no_width, y),
                            (left_pane_x + left_pane_w, y + line_h)], fill=l_bg)
        if r_bg:
            draw.rectangle([(right_pane_x + line_no_width, y),
                            (right_pane_x + right_pane_w, y + line_h)], fill=r_bg)

        # Intra-line highlights
        if row.intra and row.left is not None and row.right is not None:
            for tag, l1, l2, r1, r2 in row.intra:
                if tag in ("delete", "replace") and l1 != l2:
                    px = left_pane_x + line_no_width + LINE_NO_PAD + int(char_w * l1)
                    pw = int(char_w * (l2 - l1))
                    draw.rectangle([(px, y + 2), (px + pw, y + line_h - 2)],
                                   fill=INTRA_DEL_BG)
                if tag in ("insert", "replace") and r1 != r2:
                    px = right_pane_x + line_no_width + LINE_NO_PAD + int(char_w * r1)
                    pw = int(char_w * (r2 - r1))
                    draw.rectangle([(px, y + 2), (px + pw, y + line_h - 2)],
                                   fill=INTRA_ADD_BG)

        # Line numbers + text
        if row.left is not None:
            left_no += 1
            draw.text((left_pane_x + LINE_NO_PAD, y + LINE_PAD // 2),
                      f"{left_no:>3}", fill=LINE_NO_FG, font=font)
            draw.text((left_pane_x + line_no_width + LINE_NO_PAD, y + LINE_PAD // 2),
                      row.left, fill=TEXT_FG, font=font)
        if row.right is not None:
            right_no += 1
            draw.text((right_pane_x + LINE_NO_PAD, y + LINE_PAD // 2),
                      f"{right_no:>3}", fill=LINE_NO_FG, font=font)
            draw.text((right_pane_x + line_no_width + LINE_NO_PAD, y + LINE_PAD // 2),
                      row.right, fill=TEXT_FG, font=font)

        y += line_h

    return img


# ----- Main ------------------------------------------------------------------

def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pairs = find_pairs()
    if not pairs:
        print("no pairs found")
        return 1

    for pair in pairs:
        sql_text = pair.sql_path.read_text().rstrip("\n")
        yml_query = extract_query_from_yml(pair.yml_path).rstrip("\n")

        title = pair.sql_path.stem  # e.g. CU0200_deleteBaItemAttributes
        img = render_pair(pair, yml_query, sql_text, title)
        out = OUT_DIR / f"{pair.sql_path.stem}.png"
        img.save(out, "PNG")
        print(f"  wrote {out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
