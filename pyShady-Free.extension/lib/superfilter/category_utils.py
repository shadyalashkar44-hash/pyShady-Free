# -*- coding: UTF-8 -*-
"""Category + element scanning for pyShady (Super Filter and friends).

ONE pass over the document (or the active view) buckets every element by
category, instead of one collector per category, so "entire project"
stays fast on a large model.
"""

from Autodesk.Revit.DB import FilteredElementCollector, CategoryType, ElementId

from superfilter.revit_ids import eid_int

MODEL_TYPE = CategoryType.Model
ANNOTATION_TYPE = CategoryType.Annotation


def in_group(el):
    """True if the element is a member of a model / detail group."""
    try:
        gid = el.GroupId
        return gid is not None and gid != ElementId.InvalidElementId
    except Exception:
        return False


def scan_elements(doc, view=None, exclude_grouped=False):
    """Bucket non-type elements by category.

    exclude_grouped: leave out members of groups (the groups stay).
    Returns {category_id_int: {"category": Category, "elements": [...]}}.
    Raises if the view can't be collected from (e.g. some schedules).
    """
    if view is not None:
        collector = FilteredElementCollector(doc, view.Id)
    else:
        collector = FilteredElementCollector(doc)
    collector = collector.WhereElementIsNotElementType()

    buckets = {}
    for el in collector:
        try:
            cat = el.Category
        except Exception:
            cat = None
        if cat is None:
            continue
        try:
            ctype = cat.CategoryType
        except Exception:
            continue
        if ctype != MODEL_TYPE and ctype != ANNOTATION_TYPE:
            continue
        if exclude_grouped and in_group(el):
            continue

        cid = eid_int(cat.Id)
        bucket = buckets.get(cid)
        if bucket is None:
            bucket = {"category": cat, "elements": []}
            buckets[cid] = bucket
        bucket["elements"].append(el)

    return buckets


def filter_categories(buckets, show_model, show_annotation):
    """Sorted list of (label, category_id_int) -- label like "Walls  (128)"."""
    results = []
    for cid, bucket in buckets.items():
        cat = bucket["category"]
        ctype = cat.CategoryType
        if ctype == MODEL_TYPE and not show_model:
            continue
        if ctype == ANNOTATION_TYPE and not show_annotation:
            continue
        count = len(bucket["elements"])
        if count == 0:
            continue
        name = cat.Name
        # Revit's internal pseudo-categories show up as "<Sketch>" etc.
        # They are not something a person can filter or select.
        if not name or name.startswith(u"<"):
            continue
        results.append((u"{0}  ({1})".format(name, count), cid))

    results.sort(key=lambda t: t[0].lower())
    return results
