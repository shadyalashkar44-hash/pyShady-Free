# -*- coding: UTF-8 -*-
"""ElementId helpers that work on every Revit version.

Revit 2024 added ElementId.Value (Int64) and deprecated IntegerValue,
which later versions remove. Everything in pyShady goes through
eid_int() so the tool keeps working after a Revit upgrade.
"""

from Autodesk.Revit.DB import ElementId, Element, BuiltInParameter


def element_name(el):
    """Name of any element, including types.

    In IronPython, `some_type.Name` fails on ElementType subclasses
    (WallType, FamilySymbol...) because ElementType redeclares Name with
    only a setter. Reading it through the base Element property works.
    """
    if el is None:
        return u""
    try:
        return Element.Name.GetValue(el) or u""
    except Exception:
        pass
    try:
        return el.Name or u""
    except Exception:
        pass
    for bip in (BuiltInParameter.SYMBOL_NAME_PARAM, BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = el.get_Parameter(bip)
            if p is not None and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return u""


def eid_int(eid):
    if eid is None:
        return None
    try:
        return int(eid.Value)
    except AttributeError:
        return eid.IntegerValue


def eid_from_int(k):
    """ElementId from a stored number (Revit 2024+ ids are Int64; older ones Int32)."""
    try:
        from System import Int64
        return ElementId(Int64(k))
    except Exception:
        return ElementId(int(k))


def is_valid_id(eid):
    return eid is not None and eid != ElementId.InvalidElementId


def md_safe(value):
    """Text from the model, made safe for the pyRevit output window (print_md /
    print_table render raw HTML): < > & show as plain characters and a | can't
    split a table cell."""
    if value is None:
        return u""
    try:
        s = unicode(value)
    except NameError:               # CPython (tests)
        s = str(value)
    return (s.replace(u"&", u"&amp;").replace(u"<", u"&lt;").replace(u">", u"&gt;")
            .replace(u"|", u"&#124;"))


def md_rows(rows):
    """md_safe() on every cell of a print_table() table."""
    return [[md_safe(c) for c in r] for r in rows]
