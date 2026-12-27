# -*- coding: UTF-8 -*-
"""What Super Filter can do with the matched elements.

Every action that changes the model runs in ONE transaction (one Ctrl+Z
undoes it) and rolls back completely on an unexpected error. Elements
that can't be changed (in a group, owned by someone else in a
workshared model, read-only parameter...) are skipped and reported back
instead of stopping the whole run.

Each function returns {"ok": [...], "failed": [(element_id_int, reason)]}.
"""

from Autodesk.Revit.DB import Transaction, ElementId, StorageType
from System.Collections.Generic import List

from superfilter.revit_ids import eid_int
from superfilter.param_utils import get_parameter, TypeCache


def _id_list(elements):
    return List[ElementId]([el.Id for el in elements])


def _err(ex):
    try:
        return unicode(ex).strip().splitlines()[0]
    except Exception:
        return u"error"


def select_elements(uidoc, elements):
    uidoc.Selection.SetElementIds(_id_list(elements))
    return {"ok": list(elements), "failed": []}


def delete_elements(doc, elements):
    """Try one batch delete; if Revit refuses the batch (e.g. one element
    is in a group), delete one by one and report the ones that fail."""
    ok, failed = [], []
    t = Transaction(doc, u"Super Filter: Delete {0} element(s)".format(len(elements)))
    t.Start()
    try:
        try:
            doc.Delete(_id_list(elements))
            ok = list(elements)
        except Exception:
            ids = [el.Id for el in elements]
            for eid in ids:
                if doc.GetElement(eid) is None:
                    ok.append(eid)  # already removed as a dependent
                    continue
                try:
                    doc.Delete(eid)
                    ok.append(eid)
                except Exception as ex:
                    failed.append((eid_int(eid), _err(ex)))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return {"ok": [], "failed": [(None, _err(ex))]}
    return {"ok": ok, "failed": failed}


def change_type(doc, elements, new_type_id):
    """Replace: swap every element to another type/family type."""
    ok, failed = [], []
    t = Transaction(doc, u"Super Filter: Replace type on {0} element(s)".format(len(elements)))
    t.Start()
    try:
        for el in elements:
            try:
                if el.GetTypeId() == new_type_id:
                    ok.append(el)
                    continue
                el.ChangeTypeId(new_type_id)
                ok.append(el)
            except Exception as ex:
                failed.append((eid_int(el.Id), _err(ex)))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return {"ok": [], "failed": [(None, _err(ex))]}
    return {"ok": ok, "failed": failed}


YES_WORDS = (u"yes", u"true", u"1", u"y")
NO_WORDS = (u"no", u"false", u"0", u"n")


def _looks_yes_no(p):
    """True for Yes/No parameters, on old and new Revit APIs."""
    definition = p.Definition
    try:  # Revit 2022+
        from Autodesk.Revit.DB import SpecTypeId
        return definition.GetDataType() == SpecTypeId.Boolean.YesNo
    except Exception:
        pass
    try:  # Revit 2021 and older
        from Autodesk.Revit.DB import ParameterType
        return definition.ParameterType == ParameterType.YesNo
    except Exception:
        pass
    try:
        return p.AsValueString() in (u"Yes", u"No")
    except Exception:
        return False


def set_parameter_value(p, value_str):
    """Set one parameter from text typed the way Revit displays it."""
    try:
        if p.IsReadOnly:
            return False, u"read-only"
    except Exception:
        pass

    st = p.StorageType
    text = value_str.strip()

    if st == StorageType.String:
        try:
            return bool(p.Set(value_str)), u"Revit rejected the value"
        except Exception as ex:
            return False, _err(ex)

    if st == StorageType.Integer and _looks_yes_no(p):
        low = text.lower()
        if low in YES_WORDS:
            return bool(p.Set(1)), u"Revit rejected the value"
        if low in NO_WORDS:
            return bool(p.Set(0)), u"Revit rejected the value"
        return False, u"Yes/No parameter: type Yes or No"

    # Numbers: SetValueString understands units ("1200", "1200 mm", "1.2 m")
    try:
        if p.SetValueString(text):
            return True, None
    except Exception:
        pass

    if st == StorageType.Integer:
        try:
            return bool(p.Set(int(text))), u"Revit rejected the value"
        except Exception:
            return False, u"expected a whole number"
    return False, u"could not read '{0}' as a value for this parameter".format(text)


def edit_parameter(doc, elements, param_name, value_str):
    """Set one parameter on every element. A type parameter is set once
    per type (not once per instance) and counts for all its instances."""
    ok, failed = [], []
    type_cache = TypeCache(doc)
    done_owner = {}  # owner element id -> (success, reason)

    t = Transaction(doc, u"Super Filter: Set '{0}' on {1} element(s)".format(param_name, len(elements)))
    t.Start()
    try:
        for el in elements:
            p = get_parameter(el, param_name, type_cache)
            if p is None:
                failed.append((eid_int(el.Id), u"parameter not on this element"))
                continue
            try:
                owner = eid_int(p.Element.Id)
            except Exception:
                owner = eid_int(el.Id)

            if owner in done_owner:
                success, reason = done_owner[owner]
            else:
                success, reason = set_parameter_value(p, value_str)
                done_owner[owner] = (success, reason)

            if success:
                ok.append(el)
            else:
                failed.append((eid_int(el.Id), reason))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return {"ok": [], "failed": [(None, _err(ex))]}
    return {"ok": ok, "failed": failed}
