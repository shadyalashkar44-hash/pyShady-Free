# -*- coding: utf-8 -*-
"""Pure maths for the curtain-wall part of Openings Sheet (no Revit imports,
tested by sim/test_curtain.py).

Model units are FEET, points / vectors are (x, y, z) tuples, the wall is
described by its location-line end points (plan), its base / top z and its
exterior normal (Wall.Orientation).

Section boxes follow ViewSection.CreateSection: BasisX = right on paper,
BasisY = up on paper, BasisZ = towards the viewer (the view looks along
-BasisZ), right-handed (X x Y = Z). The cut plane is at Max.Z, the far clip
at Min.Z.

    elevation: origin = wall line mid-point at the wall base,
               x = along the wall, y = up, z = horizontal normal
               (+-clip around the wall line: nothing behind shows)
    plan:      origin = wall line mid-point at mid-height,
               x = the elevation's x (left / right match), z = +Z (looking
               down), y = Z x x = away from the elevation's viewer,
               crop SYMMETRIC around the wall line (the wall sits on the
               crop's centre line, so plans of a row share one wall line)
"""

import math
import re

MM = 1.0 / 304.8

LABEL_MODES = [("mark", u"Mark"), ("type_mark", u"Type Mark"), ("type_name", u"Type name")]
LOOK_FROM = [("inside", u"Inside"), ("outside", u"Outside")]


# ---------------------------------------------------------------- vectors

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    n = math.sqrt(dot(a, a))
    if n < 1e-12:
        return None
    return (a[0] / n, a[1] / n, a[2] / n)


UP = (0.0, 0.0, 1.0)


# ---------------------------------------------------------------- wall frames

def frames(p0, p1, zb, zt, orient, look="inside", margin=300 * MM, clip=500 * MM, side=1500 * MM, bulge=0.0):
    """Section boxes for one wall.
    p0, p1: location line end points (x, y) (an arc: its chord; bulge = its sagitta);
    zb, zt: base / top z; orient: exterior normal (x, y); look: "inside" | "outside";
    margin: crop margin around the wall; clip: near / far clip each side of the wall line;
    side: plan crop depth each side of the wall line.
    -> {"length", "height", "elev": box, "plan": box} or None (zero-length / flat wall);
    box = {"origin", "bx", "by", "bz", "min", "max"} (min / max in the box's own frame)."""
    d = norm((p1[0] - p0[0], p1[1] - p0[1], 0.0))
    n = norm((orient[0], orient[1], 0.0))
    h = zt - zb
    if d is None or h <= 1e-6:
        return None
    if n is None or abs(dot(n, d)) > 0.5:                 # no usable normal: the left of the line
        n = (-d[1], d[0], 0.0)
    length = math.sqrt((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2)
    mid = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
    bz = _mul(n, -1.0) if look == "inside" else n          # towards the viewer
    bz = norm((bz[0], bz[1], 0.0))
    bx = cross(UP, bz)                                     # Y x Z = X
    depth = clip + abs(bulge)
    elev = {
        "origin": (mid[0], mid[1], zb), "bx": bx, "by": UP, "bz": bz,
        "min": (-length / 2.0 - margin, -margin, -depth),
        "max": (length / 2.0 + margin, h + margin, depth),
    }
    pby = cross(UP, bx)                                    # Z x X = Y
    plan = {
        "origin": (mid[0], mid[1], zb + h / 2.0), "bx": bx, "by": pby, "bz": UP,
        "min": (-length / 2.0 - margin, -side, -(h / 2.0 + margin)),
        "max": (length / 2.0 + margin, side, 0.0),
    }
    return {"length": length, "height": h, "elev": elev, "plan": plan}


# ---------------------------------------------------------------- door / window sections

def cut_frame(p, d, n, zb, zt, thick, half_w, margin=300 * MM, below=300 * MM, above=300 * MM, extra=50 * MM):
    """Section ACROSS an opening (Openings Sheet "Sections" option): the cut runs through the
    opening's centre, square to its wall, looking along the wall; the exterior is on the left.
    p: (x, y) of the opening centre on the wall's centre plane; d: wall direction there (x, y);
    n: exterior normal (x, y); zb / zt: bottom / top z of the door / window; thick: wall
    thickness; half_w: half the opening width (the far clip lies just past the jamb so the
    jamb shows beyond the cut); margin: wall shown each side; below / above: crop under the
    bottom / over the top.
    -> {"box", "w", "above", "below"} (feet; above / below measured from zb) or None."""
    d = norm((d[0], d[1], 0.0))
    n = norm((n[0], n[1], 0.0))
    h = zt - zb
    if d is None or h <= 1e-6:
        return None
    if n is None or abs(dot(n, d)) > 0.5:                 # no usable normal: the left of the wall
        n = (-d[1], d[0], 0.0)
    bx = _mul(n, -1.0)                                     # paper right = into the building
    bz = cross(bx, UP)                                     # X x Y = Z (towards the viewer)
    half = max(thick, 0.0) / 2.0 + margin
    depth = max(half_w + extra, 100 * MM)
    box = {
        "origin": (p[0], p[1], zb), "bx": bx, "by": UP, "bz": bz,
        "min": (-half, -below, -depth),
        "max": (half, h + above, 0.0),                     # cut plane through the opening centre
    }
    return {"box": box, "w": 2 * half, "above": h + above, "below": below}


def cut_sizes(cf, scale):
    """Paper mm of a cut_frame for the layout: width, above / below the opening bottom."""
    k = 304.8 / float(scale)
    return {"sw": cf["w"] * k, "sa": cf["above"] * k, "sb": cf["below"] * k}


def is_right_handed(box, tol=1e-9):
    c = cross(box["bx"], box["by"])
    return all(abs(c[i] - box["bz"][i]) < tol for i in range(3))


def to_world(box, local):
    o = box["origin"]
    return _add(_add(_add(o, _mul(box["bx"], local[0])), _mul(box["by"], local[1])), _mul(box["bz"], local[2]))


def box_corners(box):
    lo, hi = box["min"], box["max"]
    out = []
    for x in (lo[0], hi[0]):
        for y in (lo[1], hi[1]):
            for z in (lo[2], hi[2]):
                out.append(to_world(box, (x, y, z)))
    return out


def box_centre(box):
    lo, hi = box["min"], box["max"]
    return to_world(box, ((lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, (lo[2] + hi[2]) / 2.0))


def same_axes(a_bx, a_bz, b_bx, b_bz, tol=1e-4):
    """Two views look the same way (only the crop needs changing)."""
    return dot(a_bx, b_bx) > 1.0 - tol and dot(a_bz, b_bz) > 1.0 - tol


def local_extent(points, origin, bx, by, bz):
    """min / max of world points in a frame -> ((x0, y0, z0), (x1, y1, z1))."""
    xs, ys, zs = [], [], []
    for p in points:
        v = _sub(p, origin)
        xs.append(dot(v, bx))
        ys.append(dot(v, by))
        zs.append(dot(v, bz))
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def crop_mm(box, scale):
    """Crop width / height of a box on paper (mm)."""
    return ((box["max"][0] - box["min"][0]) / MM / float(scale),
            (box["max"][1] - box["min"][1]) / MM / float(scale))


def layout_item(key, fr, scale):
    """Sizes for openings_layout.layout(): elevation crop + plan crop, plan pt = pb = half
    the plan crop depth (every plan's wall line is its crop centre line)."""
    ew, eh = crop_mm(fr["elev"], scale)
    pw, ph = crop_mm(fr["plan"], scale)
    return {"key": key, "ew": ew, "eh": eh, "pw": pw, "ph": ph, "pt": ph / 2.0, "pb": ph / 2.0}


def cell_targets(cell, eh):
    """Where the crop CENTRES go in the table (paper mm): elevation = crop bottom on the row's
    base line, plan = crop centre (= wall line) on the row's wall line."""
    ex, ey = cell["elev_anchor"]
    return (ex, ey + eh / 2.0), tuple(cell["plan_anchor"])


def table_to_sheet(top_left, pt_mm):
    """Table mm (top-left = (0, 0), y up) -> sheet feet."""
    return (top_left[0] + pt_mm[0] * MM, top_left[1] + pt_mm[1] * MM)


def wall_boxes_2d(p0, p1, zb, zt, thick, origin, r, u):
    """The wall's extents in a view frame (feet): elevation box (along r / u from the
    location line, base to top) and plan box (thickness across). -> (x0, y0, x1, y1)."""
    d = norm((p1[0] - p0[0], p1[1] - p0[1], 0.0))
    if d is None:
        return None
    n = (-d[1], d[0], 0.0)
    pts = []
    for p in (p0, p1):
        for z in (zb, zt):
            for s in (-0.5, 0.5):
                pts.append((p[0] + n[0] * thick * s, p[1] + n[1] * thick * s, z))
    xs = [dot(_sub(p, origin), r) for p in pts]
    ys = [dot(_sub(p, origin), u) for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def sagitta(p0, p1, pm):
    """Distance of an arc's mid point pm from its chord p0-p1 (plan)."""
    d = norm((p1[0] - p0[0], p1[1] - p0[1], 0.0))
    if d is None:
        return 0.0
    v = (pm[0] - p0[0], pm[1] - p0[1], 0.0)
    return abs(v[0] * d[1] - v[1] * d[0])


# ---------------------------------------------------------------- labels / names / list

def cell_label(mark, type_mark, type_name, mode="mark"):
    mark, type_mark, type_name = (mark or u"").strip(), (type_mark or u"").strip(), (type_name or u"").strip()
    if mode == "type_name":
        chain = (type_name, type_mark, mark)
    elif mode == "type_mark":
        chain = (type_mark, type_name, mark)
    else:
        chain = (mark, type_mark, type_name)
    for c in chain:
        if c:
            return c
    return u"CW"


def list_row(mark, type_name, level, length_text):
    return u"{0}   |   {1}   |   {2}   |   {3}".format((mark or u"").strip() or u"-", type_name or u"?",
                                                     level or u"-", length_text)


def metres(ft):
    return u"{0:.2f} m".format(ft * 0.3048)


def matches(query, text):
    """Every word of the query is in the text (case-insensitive)."""
    t = (text or u"").lower()
    return all(w in t for w in (query or u"").lower().split())


def view_name(label, kind, used):
    """'{label} - CW Elevation' / '{label} - CW Plan' / '{label} - Section' (door / window
    section), unique (case-insensitive) in used."""
    base = u"{0} - {1}".format(label, {"elev": u"CW Elevation", "sect": u"Section"}.get(kind, u"CW Plan"))
    base = re.sub(r"[{}\[\]:\\|;<>?`~]", u"-", base)         # characters Revit refuses in view names
    low = set(x.lower() for x in used)
    if base.lower() not in low:
        return base
    k = 2
    while u"{0} ({1})".format(base, k).lower() in low:
        k += 1
    return u"{0} ({1})".format(base, k)


def wall_diff(old_uids, alive):
    """old_uids: the set's walls in order; alive: uids still curtain walls.
    -> (kept in order, removed)."""
    a = set(alive)
    return [u for u in old_uids if u in a], [u for u in old_uids if u not in a]


def parse_mm(text, default, lo=50.0, hi=100000.0):
    try:
        v = float((text or u"").replace(u",", u".").strip())
    except Exception:
        return default
    if v != v or v < lo or v > hi:
        return default
    return v


# ---------------------------------------------------------------- mullion dimensions

def uniq_sorted(values, tol=1.0 * MM):
    out = []
    for v in sorted(values):
        if not out or abs(v - out[-1]) > tol:
            out.append(v)
    return out


def chain_spec(role, positions, along, at, tick):
    """One dimension string. positions: where the references are, along x ('x': a horizontal
    string at y = at) or along y ('y': a vertical string at x = at).
    -> (role, [helper line ((x, y), (x, y))], dimension line) or None (fewer than 2 points)."""
    ps = uniq_sorted(positions)
    if len(ps) < 2:
        return None
    if along == "x":
        refs = [((p, at - tick), (p, at + tick)) for p in ps]
        line = ((ps[0], at), (ps[-1], at))
    else:
        refs = [((at - tick, p), (at + tick, p)) for p in ps]
        line = ((at, ps[0]), (at, ps[-1]))
    return (role, refs, line)


def curtain_dim_specs(box, xs, ys, off1, gap, plan):
    """Elevation: mullion string + overall above, mullion string + overall height on the left.
    Plan: mullion string + overall above (always the same side). box: wall extents (x0, y0, x1, y1);
    xs / ys: grid line positions inside the wall (frame units). The detailed string sits nearest the
    drawing, the overall one a gap further out, so they never overlap."""
    x0, y0, x1, y1 = box
    tick = off1 * 0.4
    off2 = off1 + gap
    inner_x = [x for x in xs if x0 + MM < x < x1 - MM]
    inner_y = [y for y in ys if y0 + MM < y < y1 - MM]
    role = "plan_dim" if plan else "elev_dim"
    out = []
    if inner_x:
        out.append(chain_spec(role, [x0, x1] + inner_x, "x", y1 + off1, tick))
        out.append(chain_spec(role, [x0, x1], "x", y1 + off2, tick))
    else:
        out.append(chain_spec(role, [x0, x1], "x", y1 + off1, tick))
    if not plan:
        if inner_y:
            out.append(chain_spec(role, [y0, y1] + inner_y, "y", x0 - off1, tick))
            out.append(chain_spec(role, [y0, y1], "y", x0 - off2, tick))
        else:
            out.append(chain_spec(role, [y0, y1], "y", x0 - off1, tick))
    return [s for s in out if s is not None]
