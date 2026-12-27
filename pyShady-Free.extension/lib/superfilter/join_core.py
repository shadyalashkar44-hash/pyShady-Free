# -*- coding: UTF-8 -*-
"""Join Categories - pure logic (no Revit imports, tested in sim/test_join_categories.py).

Kinds: real Revit categories plus three kinds of walls:
  * Wall finishes = basic walls up to the finish thickness (default 30 mm)
  * Skirting      = those thin walls up to the skirting height (default 300 mm)
  * Walls         = every other basic wall (curtain walls are left out)
A pair = (first kind, second kind, cut order):
  "revit" = Revit decides, "a" = first cuts second, "b" = second cuts first.
"""

import json

WALLS, FINISHES, SKIRTING = u"Walls", u"Wall finishes", u"Skirting"
WALL_KINDS = [WALLS, FINISHES, SKIRTING]
# category kinds offered besides the wall kinds: label -> BuiltInCategory name
CATEGORY_KINDS = [
    (u"Floors", "OST_Floors"),
    (u"Ceilings", "OST_Ceilings"),
    (u"Roofs", "OST_Roofs"),
    (u"Structural Columns", "OST_StructuralColumns"),
    (u"Columns", "OST_Columns"),
    (u"Structural Framing", "OST_StructuralFraming"),
    (u"Structural Foundations", "OST_StructuralFoundation"),
    (u"Generic Models", "OST_GenericModel"),
]
ALL_KINDS = WALL_KINDS + [k for k, _b in CATEGORY_KINDS]

ORDERS = [("revit", u"Revit decides"), ("a", u"first cuts second"), ("b", u"second cuts first")]
ORDER_KEYS = [k for k, _l in ORDERS]

DEFAULT_PAIRS = [
    {"a": u"Floors", "b": FINISHES, "order": "a", "on": True},
    {"a": WALLS, "b": FINISHES, "order": "a", "on": True},
    {"a": SKIRTING, "b": FINISHES, "order": "a", "on": True},
    {"a": WALLS, "b": SKIRTING, "order": "a", "on": True},
    {"a": WALLS, "b": u"Floors", "order": "revit", "on": True},
]
DEFAULT_FINISH_MM = 30.0
DEFAULT_SKIRT_MM = 300.0
MM = 1.0 / 304.8
EPS = 1e-6
NO_LEVEL = None


def wall_kind(width_ft, height_ft, finish_max_ft, skirt_max_ft):
    """Kind of a basic wall from its thickness and height (feet)."""
    if width_ft <= finish_max_ft + EPS:
        if height_ft is not None and height_ft <= skirt_max_ft + EPS:
            return SKIRTING
        return FINISHES
    return WALLS


def order_label(pair):
    a, b, o = pair["a"], pair["b"], pair.get("order", "revit")
    if o == "a":
        return u"{0} cut {1}".format(a, b)
    if o == "b":
        return u"{0} cut {1}".format(b, a)
    return u"{0} + {1} (Revit decides)".format(a, b)


def needs_switch(order, first_cuts_second):
    """Should the join order of an already joined (first, second) be switched?"""
    if order == "a":
        return not first_cuts_second
    if order == "b":
        return bool(first_cuts_second)
    return False


def level_ok(level_a, level_b, ticked):
    """Both elements on ticked levels (ticked may contain NO_LEVEL for elements without a level)."""
    return level_a in ticked and level_b in ticked


def plan_pairs(candidates):
    """candidates: iterable of (id_a, id_b, pair index) in pair-list order.
    -> unique [(id_a, id_b, pair index)]: one element never pairs with itself, and a couple of
    elements is handled once (by the first pair in the list that found it)."""
    seen, out = set(), []
    for a, b, k in candidates:
        if a == b:
            continue
        key = (min(a, b), max(a, b))
        if key in seen:
            continue
        seen.add(key)
        out.append((a, b, k))
    return out


def batches(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


def percent(done, total):
    if total <= 0:
        return 100
    return int(round(100.0 * done / total))


def dump_pairs(pairs):
    return json.dumps([dict(a=p["a"], b=p["b"], order=p.get("order", "revit"), on=bool(p.get("on", True)))
                       for p in pairs])


def load_pairs(text):
    try:
        data = json.loads(text or u"")
        out = []
        for p in data:
            if p.get("a") in ALL_KINDS and p.get("b") in ALL_KINDS:
                out.append(dict(a=p["a"], b=p["b"], order=p.get("order") if p.get("order") in ORDER_KEYS
                                else "revit", on=bool(p.get("on", True))))
        return out if out else [dict(p) for p in DEFAULT_PAIRS]
    except Exception:
        return [dict(p) for p in DEFAULT_PAIRS]


def parse_mm(text, default=None):
    try:
        v = float(unicode(text).strip().replace(u",", u"."))
        return v if v > 0 else None
    except Exception:
        return None
