# -*- coding: UTF-8 -*-
"""Parameter discovery, value reading and AND-condition matching.

Lookups check the element's own (instance) parameter first, then its
type's -- so a condition on a type parameter (e.g. a wall type's Fire
Rating) works the same as one on an instance parameter (e.g. Mark).
Built-in, project and shared parameters are all found by name, as long
as they're bound to the category.

Values are compared as the text Revit shows in the Properties palette
(AsValueString), so units, Yes/No and element names match what you see.
"""

from Autodesk.Revit.DB import StorageType

from superfilter.revit_ids import eid_int, is_valid_id, element_name

NONE_VALUE = u"<no value>"
EMPTY_VALUE = u"<empty>"


class TypeCache(object):
    """element id -> its type element, so each type is fetched once."""

    def __init__(self, doc):
        self.doc = doc
        self._cache = {}

    def get(self, element):
        # Hosts of tags can live in a linked model, where element ids can
        # collide with ids in this model -- key by document as well.
        src = self.doc
        try:
            if element.Document is not None and not element.Document.Equals(self.doc):
                src = element.Document
        except Exception:
            src = self.doc
        key = eid_int(element.Id) if src is self.doc else (src.GetHashCode(), eid_int(element.Id))
        if key in self._cache:
            return self._cache[key]
        etype = None
        try:
            tid = element.GetTypeId()
            if is_valid_id(tid):
                etype = src.GetElement(tid)
        except Exception:
            etype = None
        self._cache[key] = etype
        return etype


def get_parameter(element, name, type_cache):
    """Instance parameter first, then the element's type parameter."""
    try:
        p = element.LookupParameter(name)
    except Exception:
        p = None
    if p is not None:
        return p
    etype = type_cache.get(element)
    if etype is not None:
        try:
            return etype.LookupParameter(name)
        except Exception:
            return None
    return None


def display_value(doc, param):
    """Text for a parameter's value, as Revit displays it."""
    if param is None:
        return NONE_VALUE
    try:
        if not param.HasValue:
            return NONE_VALUE
    except Exception:
        pass

    try:
        st = param.StorageType
    except Exception:
        return NONE_VALUE

    if st == StorageType.String:
        try:
            s = param.AsString()
        except Exception:
            s = None
        return s if s else EMPTY_VALUE

    try:
        vs = param.AsValueString()
        if vs:
            return vs
    except Exception:
        pass

    try:
        if st == StorageType.Integer:
            return unicode(param.AsInteger())
        if st == StorageType.Double:
            return unicode(round(param.AsDouble(), 6))
        if st == StorageType.ElementId:
            eid = param.AsElementId()
            if not is_valid_id(eid):
                return NONE_VALUE
            src = doc
            try:  # a linked host's Level/Phase ids point into the link
                if param.Element is not None and param.Element.Document is not None:
                    src = param.Element.Document
            except Exception:
                src = doc
            name = element_name(src.GetElement(eid))
            return name if name else unicode(eid_int(eid))
    except Exception:
        pass
    return NONE_VALUE


def _param_name(p):
    try:
        d = p.Definition
        return d.Name if d is not None else None
    except Exception:
        return None


def _is_shared(p):
    try:
        return bool(p.IsShared)
    except Exception:
        return False


def _sample(elements, size):
    if len(elements) <= size:
        return elements
    step = max(1, len(elements) // size)
    return elements[::step][:size]


def collect_parameters(elements, type_cache, sample_size=300):
    """Parameters found on (a spread sample of) the elements and their types.

    Returns [{"name", "display", "shared", "level"}] sorted by name.
    Only used to fill the pickers -- matching always uses every element.
    """
    found = {}
    for el in _sample(elements, sample_size):
        try:
            params = list(el.Parameters)
        except Exception:
            params = []
        for p in params:
            _register(found, p, u"Instance")
        etype = type_cache.get(el)
        if etype is not None:
            try:
                tparams = list(etype.Parameters)
            except Exception:
                tparams = []
            for p in tparams:
                _register(found, p, u"Type")

    results = []
    for name, info in found.items():
        tags = [info["level"]]
        if info["shared"]:
            tags.append(u"Shared")
        results.append({
            "name": name,
            "display": u"{0}   [{1}]".format(name, u", ".join(tags)),
            "shared": info["shared"],
            "level": info["level"],
        })
    results.sort(key=lambda d: d["name"].lower())
    return results


def _register(found, p, level):
    name = _param_name(p)
    if not name:
        return
    shared = _is_shared(p)
    info = found.get(name)
    if info is None:
        found[name] = {"shared": shared, "level": level}
    else:
        if shared:
            info["shared"] = True
        # instance wins over type, matching get_parameter()'s lookup order
        if level == u"Instance":
            info["level"] = u"Instance"


def distinct_values(doc, elements, name, type_cache):
    """{display value: count} for one parameter across the elements."""
    counts = {}
    for el in elements:
        val = display_value(doc, get_parameter(el, name, type_cache))
        counts[val] = counts.get(val, 0) + 1
    return counts


def elements_matching(doc, elements, name, accepted, type_cache):
    """Elements whose value for `name` is in the `accepted` set."""
    out = []
    for el in elements:
        if display_value(doc, get_parameter(el, name, type_cache)) in accepted:
            out.append(el)
    return out


EDITABLE_STORAGE = (StorageType.String, StorageType.Integer, StorageType.Double)


def writable_parameters(elements, type_cache, sample_size=300):
    """Parameters that can be bulk-edited on these elements.

    Text / number / Yes-No parameters that aren't read-only on the sampled
    elements. Element-reference parameters (e.g. Level, Type) are left
    out: Type is changed with the Replace action instead.
    """
    candidates = collect_parameters(elements, type_cache, sample_size)
    sample = _sample(elements, sample_size)
    writable = []
    for info in candidates:
        seen, ok = False, True
        for el in sample:
            p = get_parameter(el, info["name"], type_cache)
            if p is None:
                continue
            seen = True
            try:
                if p.IsReadOnly or p.StorageType not in EDITABLE_STORAGE:
                    ok = False
                    break
            except Exception:
                ok = False
                break
        if seen and ok:
            writable.append(info)
    return writable
