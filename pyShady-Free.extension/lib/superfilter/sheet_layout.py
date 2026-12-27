# -*- coding: UTF-8 -*-
"""Pure layout maths for the Views Organizer (no Revit imports, so it can be
tested anywhere).

A drawing area is (x0, y0, x1, y1) with x0 < x1, y0 < y1 (sheet feet).
Cells are returned in fill order (reading order: top-left first).
"""

import re

# key, label, number of views
LAYOUTS = [
    ("1", u"1 view per sheet"),
    ("2h", u"2 views - side by side"),
    ("2v", u"2 views - stacked"),
    ("3L", u"3 views - 2 on the left + 1 on the right"),
    ("3R", u"3 views - 1 on the left + 2 on the right"),
    ("3T", u"3 views - 2 on top + 1 below"),
    ("3B", u"3 views - 1 on top + 2 below"),
    ("4", u"4 views - quarters"),
]
COUNT = {"1": 1, "2h": 2, "2v": 2, "3L": 3, "3R": 3, "3T": 3, "3B": 3, "4": 4}


def cells(key, area):
    x0, y0, x1, y1 = area
    xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    left, right = (x0, y0, xm, y1), (xm, y0, x1, y1)
    top, bottom = (x0, ym, x1, y1), (x0, y0, x1, ym)
    tl, tr, bl, br = (x0, ym, xm, y1), (xm, ym, x1, y1), (x0, y0, xm, ym), (xm, y0, x1, ym)
    return {
        "1": [area],
        "2h": [left, right],
        "2v": [top, bottom],
        "3L": [tl, bl, right],
        "3R": [left, tr, br],
        "3T": [tl, tr, bottom],
        "3B": [top, bl, br],
        "4": [tl, tr, bl, br],
    }[key]


def separators(key, area):
    """Thin lines between the view areas: [((xa, ya), (xb, yb))]."""
    x0, y0, x1, y1 = area
    xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    v_full = ((xm, y0), (xm, y1))
    h_full = ((x0, ym), (x1, ym))
    return {
        "1": [],
        "2h": [v_full],
        "2v": [h_full],
        "3L": [v_full, ((x0, ym), (xm, ym))],
        "3R": [v_full, ((xm, ym), (x1, ym))],
        "3T": [h_full, ((xm, ym), (xm, y1))],
        "3B": [h_full, ((xm, y0), (xm, ym))],
        "4": [v_full, h_full],
    }[key]


def center(cell):
    x0, y0, x1, y1 = cell
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def normalise(p, q):
    """Two picked corners (any order) -> (x0, y0, x1, y1)."""
    return (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))


def chunks(items, n):
    return [items[i:i + n] for i in range(0, len(items), n)]


_NUM = re.compile(r"^(.*?)(\d+)(\D*)$")


def next_numbers(first, count, used):
    """count sheet numbers starting at `first` (e.g. A-101 -> A-102...),
    skipping numbers in `used`. A number without digits gets -1, -2..."""
    used = set(u.lower() for u in used)
    m = _NUM.match(first or u"")
    if m:
        prefix, digits, suffix = m.group(1), m.group(2), m.group(3)
        n, width = int(digits), len(digits)
        make = lambda k: u"{0}{1}{2}".format(prefix, str(k).zfill(width), suffix)
    else:
        prefix, n = (first or u"S") + u"-", 1
        make = lambda k: u"{0}{1}".format(prefix, k)
    out = []
    while len(out) < count:
        num = make(n)
        if num.lower() not in used:
            out.append(num)
            used.add(num.lower())
        n += 1
    return out


def fits(outline_size, cell):
    """(fits, how much too wide, how much too tall) for a viewport box size."""
    w, h = outline_size
    cw, ch = cell[2] - cell[0], cell[3] - cell[1]
    return (w <= cw + 1e-6 and h <= ch + 1e-6, max(0.0, w - cw), max(0.0, h - ch))


def increment(number):
    """A-103 -> A-104, A099 -> A100, 12 -> 13, PLAN -> PLAN-1."""
    m = _NUM.match(number or u"")
    if not m:
        return (number or u"") + u"-1"
    prefix, digits, suffix = m.group(1), m.group(2), m.group(3)
    return u"{0}{1}{2}".format(prefix, str(int(digits) + 1).zfill(len(digits)), suffix)


def cascade(numbers, target, new):
    """Give `target` the number `new`. If another item already has it, that
    one takes the next number, and so on, until a free number is reached
    (the number `target` gave up counts as free).

    numbers: {id: number} (current, incl. pending edits)
    Returns {id: new number} for every item whose number changes."""
    eff = dict(numbers)
    eff[target] = new
    owner = lambda num, skip: [i for i, n in eff.items() if i not in skip and n.lower() == num.lower()]
    moving = owner(new, (target,))
    num = new
    moved = set([target])
    while moving:
        mover = moving[0]
        nxt = increment(num)
        moved.add(mover)
        eff[mover] = nxt
        moving = owner(nxt, moved)
        num = nxt
    return dict((i, n) for i, n in eff.items() if numbers.get(i) != n)


# ---------------------------------------------------------------- organise views already on a sheet
DEFAULT_LAYOUT = {1: "1", 2: "2h", 3: "3L", 4: "4"}


def layout_for(count, chosen):
    """Layout for a sheet holding `count` views (1-4): the chosen one when its
    count matches, otherwise the default for that count."""
    if COUNT.get(chosen) == count:
        return chosen
    return DEFAULT_LAYOUT.get(count)


def reading_order(boxes):
    """Indexes of boxes (x0, y0, x1, y1) in reading order: rows from the top,
    each row left to right. A box joins a row when it overlaps the height of the
    row's first (top-most) box by at least half of the lower of the two heights."""
    if not boxes:
        return []
    by_top = sorted(range(len(boxes)), key=lambda i: (-boxes[i][3], boxes[i][0]))
    rows = []
    for i in by_top:
        b = boxes[i]
        for row in rows:
            f = boxes[row[0]]
            overlap = min(b[3], f[3]) - max(b[1], f[1])
            if overlap > 0 and overlap >= 0.5 * min(b[3] - b[1], f[3] - f[1]) - 1e-9:
                row.append(i)
                break
        else:
            rows.append([i])
    out = []
    for row in rows:
        out.extend(sorted(row, key=lambda i: (boxes[i][0] + boxes[i][2]) / 2.0))
    return out


def arrange(view_boxes, key, area):
    """Pair views (their boxes, any order) with the cells of layout `key`, keeping
    their current arrangement: the n-th view in reading order goes to the n-th
    cell in reading order. -> list v where v[k] = index of the view for cells()[k]."""
    cs = cells(key, area)
    v_order = reading_order(view_boxes)
    c_order = reading_order(cs)
    out = [None] * len(cs)
    for vi, ci in zip(v_order, c_order):
        out[ci] = vi
    return out


def split_extra(order, per_sheet=4):
    """Views in reading order -> (kept on the sheet, [groups for the following new sheets])."""
    return order[:per_sheet], chunks(order[per_sheet:], per_sheet)
