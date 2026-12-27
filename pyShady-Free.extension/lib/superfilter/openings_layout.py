# -*- coding: utf-8 -*-
"""Pure layout maths for the Openings Sheet tool (no Revit imports, tested
by sim/test_openings.py).

Everything here is in PAPER millimetres, in the legend's own 2D frame:
x to the right, y up, the table's top-left corner at (0, 0) - so every
y is <= 0. A rectangle is (x0, y0, x1, y1) with x0 < x1 and y0 < y1.

A cell (one door / window type):

    +---------------------------+  <- row top
    | dims |  width dim         |
    |      |  [ elevation ]     |  elevation band (bottom aligned: doors
    |      |  [           ]     |  stand on the same line in a row)
    |---------------------------|
    |         width dim         |
    |       [   plan    ]       |  plan band (centred)
    |---------------------------|
    |         D01               |  label band
    +---------------------------+

The left "dims" strip of the elevation band holds the height dimension.
Row height = tallest elevation + tallest plan of that row + bands; cell
width = the type's own width, so every row has its own column lines.

Optional section across the opening ("sw" / "sa" / "sb" given): a column
right of the elevation, in the elevation band, split off by a line. The
section's opening bottom sits on the elevation's base line; the band grows
by the deepest part of the row's sections below that line ("sb").
"""

import re

PARTS = ("sect", "elev", "plan", "label")     # "sect" first: it lies inside the elevation band

# role stamped on a tool element -> part of the cell it lives in
ROLE_PART = {
    "elev": "elev", "elev_dim": "elev",
    "plan": "plan", "plan_dim": "plan",
    "label": "label",
    "sect": "sect",
}


# ---------------------------------------------------------------- sorting / names

def natural_key(text):
    """'D2' < 'D10'; case-insensitive."""
    out = []
    for i, p in enumerate(re.split(r"(\d+)", (text or u"").lower())):
        out.append((1, int(p), u"") if i % 2 else (0, 0, p))
    return out


def sort_types(items):
    """items: dicts with 'mark' and 'name'. Type Mark natural order, empty
    marks last (then by type name)."""
    def key(t):
        mark = (t.get("mark") or u"").strip()
        return (0 if mark else 1, natural_key(mark), natural_key(t.get("name") or u""))
    return sorted(items, key=key)


def fill_pattern(pattern, schedule, n):
    text = (pattern or u"{schedule} {n}")
    return text.replace(u"{schedule}", schedule or u"").replace(u"{n}", u"{0}".format(n)).strip()


def unique_name(name, used):
    """name, or 'name (2)', 'name (3)'... not in used (case-insensitive)."""
    low = set(u.lower() for u in used)
    if name.lower() not in low:
        return name
    k = 2
    while u"{0} ({1})".format(name, k).lower() in low:
        k += 1
    return u"{0} ({1})".format(name, k)


def type_diff(old_keys, new_keys):
    """-> (kept, removed, added), each in a stable order."""
    old_set, new_set = set(old_keys), set(new_keys)
    kept = [k for k in new_keys if k in old_set]
    removed = [k for k in old_keys if k not in new_set]
    added = [k for k in new_keys if k not in old_set]
    return kept, removed, added


# ---------------------------------------------------------------- units

def mm_to_model(mm, scale):
    """paper mm -> legend model feet."""
    return mm / 304.8 * scale


def model_to_mm(ft, scale):
    return ft * 304.8 / float(scale)


# ---------------------------------------------------------------- layout

DEFAULTS = {"pad": 4.0, "dims": 12.0, "label": 10.0, "min_w": 20.0}


def _opts(opts):
    o = dict(DEFAULTS)
    o.update(opts or {})
    return o


def _main_width(t, o):
    """Width of the elevation / plan part of a cell."""
    return max(t["ew"], t["pw"], o["min_w"]) + 2 * o["pad"] + o["dims"]


def _sect_width(t, o):
    """Width of the section column (0 = no section)."""
    sw = t.get("sw") or 0.0
    return sw + 2 * o["pad"] if sw > 0 else 0.0


def cell_width(t, opts=None):
    o = _opts(opts)
    return _main_width(t, o) + _sect_width(t, o)


def make_rows(types, area_w, opts=None):
    """Fill rows left to right. A cell wider than the area gets a row of its
    own (flagged by layout())."""
    rows, row, x = [], [], 0.0
    for t in types:
        w = cell_width(t, opts)
        if row and x + w > area_w + 1e-6:
            rows.append(row)
            row, x = [], 0.0
        row.append(t)
        x += w
    if row:
        rows.append(row)
    return rows


def row_bands(row, opts=None):
    """(elevation band, plan band, label band) heights of a row."""
    o = _opts(opts)
    eh = max(max(t["eh"], t.get("sa") or 0.0) for t in row) + _below(row) + 2 * o["pad"] + o["dims"]
    if _aligned(row):     # plans share one wall line: the band holds the highest + the lowest part
        ph = max(t["pt"] for t in row) + max(t["pb"] for t in row) + 2 * o["pad"] + o["dims"]
    else:
        ph = max(t["ph"] for t in row) + 2 * o["pad"] + o["dims"]
    return eh, ph, o["label"]


def _below(row):
    """Deepest section part under the elevation base line in a row (paper mm)."""
    return max([t.get("sb") or 0.0 for t in row if (t.get("sw") or 0.0) > 0] or [0.0])


def _aligned(row):
    return all(t.get("pt") is not None and t.get("pb") is not None for t in row)


def wall_above(row):
    """How far the plans of a row reach above their common wall line (paper mm), or None."""
    return max(t["pt"] for t in row) if _aligned(row) else None


def _cell(key, x0, x1, top, bands, opts, above=None, xs=None, below=0.0):
    """xs: x where the section column starts (None = no section); below: the row's _below()."""
    o = _opts(opts)
    eh, ph, lh = bands
    xm = x1 if xs is None else xs                  # right edge of the elevation / plan part
    elev = (x0, top - eh, xm, top)
    plan = (x0, top - eh - ph, x1, top - eh)
    label = (x0, top - eh - ph - lh, x1, top - eh - ph)
    cx = (x0 + o["pad"] + o["dims"] + xm - o["pad"]) / 2.0
    base = elev[1] + o["pad"] + below              # elevation base line (door threshold / window bottom)
    cell = {
        "key": key,
        "rect": (x0, label[1], x1, top),
        "elev": elev, "plan": plan, "label": label,
        # where the component boxes go:
        "elev_anchor": (cx, base),                                                # box bottom-centre
        # plans: the y is the row's common WALL LINE when the plans are aligned, else the box centre
        "plan_anchor": (cx, plan[3] - o["pad"] - o["dims"] - above) if above is not None else
                       (cx, (plan[1] + o["pad"] + plan[3] - o["pad"] - o["dims"]) / 2.0),
        "plan_wall": above is not None,
        "label_anchor": ((x0 + x1) / 2.0, (label[1] + label[3]) / 2.0),          # text centre
    }
    if xs is not None:
        cell["sect"] = (xs, elev[1], x1, top)
        cell["sect_anchor"] = ((xs + x1) / 2.0, base)          # opening bottom, centre of the cut wall
    return cell


def layout(types, area_w, area_h, opts=None):
    """types: ordered dicts {key, ew, eh, pw, ph} (component box sizes, paper mm), plus
    optional pt / pb = how far each plan reaches above / below a reference line that is the
    same for all plans (their wall line) - then a row's plans are put on ONE wall line.
    -> {"pages": [{"cells": {key: cell}, "order": [keys], "lines": [((x, y), (x, y))],
                   "width", "height"}],
        "too_wide": [keys], "too_tall": [keys]}"""
    o = _opts(opts)
    rows = make_rows(types, area_w, o)
    pages, page, y = [], [], 0.0
    too_wide, too_tall = [], []
    for row in rows:
        bands = row_bands(row, o)
        h = sum(bands)
        if page and y + h > area_h + 1e-6:
            pages.append(page)
            page, y = [], 0.0
        if h > area_h + 1e-6:
            too_tall.extend(t["key"] for t in row)
        if len(row) == 1 and cell_width(row[0], o) > area_w + 1e-6:
            too_wide.append(row[0]["key"])
        page.append((row, bands, -y))
        y += h
    if page:
        pages.append(page)
    out = []
    for page in pages:
        cells, order, row_specs = {}, [], []
        for row, bands, top in page:
            x = 0.0
            xs = [0.0]
            seps = []
            below = _below(row)
            for t in row:
                w = cell_width(t, o)
                sx = x + _main_width(t, o) if _sect_width(t, o) else None
                cells[t["key"]] = _cell(t["key"], x, x + w, top, bands, o, wall_above(row), sx, below)
                order.append(t["key"])
                if sx is not None:
                    seps.append(sx)
                x += w
                xs.append(x)
            row_specs.append((top, top - sum(bands), xs, bands, seps))
        width = max(r[2][-1] for r in row_specs)
        height = -row_specs[-1][1]
        out.append({"cells": cells, "order": order, "lines": grid_lines(row_specs),
                    "width": width, "height": height})
    return {"pages": out, "too_wide": too_wide, "too_tall": too_tall}


def grid_lines(row_specs):
    """row_specs: [(top, bottom, column xs incl. 0 and the right edge, bands[, section xs])]
    -> [((xa, ya), (xb, yb))]: row boundaries (as long as the wider of the two
    rows they separate), the left border in one piece, each row's own column
    lines + right edge, the elevation/plan and plan/label separators, and a
    line between each elevation and its section (elevation band only)."""
    lines = []
    n = len(row_specs)
    for i in range(n + 1):
        if i == 0:
            y, w = row_specs[0][0], row_specs[0][2][-1]
        elif i == n:
            y, w = row_specs[-1][1], row_specs[-1][2][-1]
        else:
            y, w = row_specs[i][0], max(row_specs[i - 1][2][-1], row_specs[i][2][-1])
        lines.append(((0.0, y), (w, y)))
    lines.append(((0.0, row_specs[-1][1]), (0.0, row_specs[0][0])))
    for spec in row_specs:
        top, bottom, xs, bands = spec[:4]
        for x in xs[1:]:
            lines.append(((x, bottom), (x, top)))
        w = xs[-1]
        y1 = top - bands[0]
        y2 = y1 - bands[1]
        lines.append(((0.0, y1), (w, y1)))
        lines.append(((0.0, y2), (w, y2)))
        for x in (spec[4] if len(spec) > 4 else []):
            lines.append(((x, y1), (x, top)))
    return lines


# ---------------------------------------------------------------- update (re-flow)

def _inside(rect, pt, tol=0.0):
    return rect[0] - tol <= pt[0] <= rect[2] + tol and rect[1] - tol <= pt[1] <= rect[3] + tol


def part_at(cell, pt):
    """Which part of a cell a point (paper mm) lies in, or None."""
    for part in PARTS:
        rect = cell.get(part)
        if rect and _inside(rect, pt):
            return part
    return None


def find_cell(cells, pt):
    """(key, part) of the cell containing pt, or (None, None)."""
    for key, cell in cells.items():
        part = part_at(cell, pt)
        if part:
            return key, part
    return None, None


def part_offset(old_cell, new_cell, part):
    """How far the contents of `part` move when the cell is re-flowed
    (paper mm). Each part keeps its position relative to its own anchor, so
    an elevation stays on the row's base line even if the row got taller."""
    a = old_cell[part + "_anchor"]
    b = new_cell.get(part + "_anchor") or new_cell["elev_anchor"]     # section column gone: follow the elevation
    if part + "_anchor" not in new_cell:
        a = old_cell["elev_anchor"]
    return (b[0] - a[0], b[1] - a[1])


def page_of(result, key):
    for i, page in enumerate(result["pages"]):
        if key in page["cells"]:
            return i
    return None


# ---------------------------------------------------------------- dimension helpers

def dim_specs(elev_box, plan_box, width, height, offset):
    """Where the helper lines and dimension lines go (same units as input).
    boxes: (x0, y0, x1, y1) of the components; width / height: nominal type
    sizes; offset: distance of the dimension line from the box.
    Width dims are centred on the box centre; the height starts at the
    elevation box bottom (door threshold / window frame bottom).
    -> [(role, (ref a: ((x, y), (x, y))), (ref b), dim line ((x, y), (x, y)))]"""
    out = []
    tick = offset * 0.4
    if elev_box and width:
        cx = (elev_box[0] + elev_box[2]) / 2.0
        y = elev_box[3] + offset
        xa, xb = cx - width / 2.0, cx + width / 2.0
        out.append(("elev_dim", ((xa, y - tick), (xa, y + tick)), ((xb, y - tick), (xb, y + tick)),
                    ((xa, y), (xb, y))))
    if elev_box and height:
        x = elev_box[0] - offset
        ya, yb = elev_box[1], elev_box[1] + height
        out.append(("elev_dim", ((x - tick, ya), (x + tick, ya)), ((x - tick, yb), (x + tick, yb)),
                    ((x, ya), (x, yb))))
    if plan_box and width:
        cx = (plan_box[0] + plan_box[2]) / 2.0
        y = plan_box[3] + offset
        xa, xb = cx - width / 2.0, cx + width / 2.0
        out.append(("plan_dim", ((xa, y - tick), (xa, y + tick)), ((xb, y - tick), (xb, y + tick)),
                    ((xa, y), (xb, y))))
    return out


# ---------------------------------------------------------------- view direction check

def looks_like_elevation(box_w, box_h, width, height, tol=0.15):
    """Component box (model units) vs the type's nominal size."""
    if not (height and width) or box_h <= 0:
        return False
    return abs(box_h - height) <= tol * height and box_w >= 0.8 * width


def looks_like_plan(box_w, box_h, width, height):
    if not (height and width) or box_h <= 0:
        return False
    return box_h < 0.75 * height and box_w >= 0.9 * width
