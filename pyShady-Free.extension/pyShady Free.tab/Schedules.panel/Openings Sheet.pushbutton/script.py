# -*- coding: utf-8 -*-
"""Openings Sheet: a legend table of every door / window type in a schedule.

Each cell = the type's elevation (top), its plan (middle) and its Type Mark
(bottom band), separated by detail lines, with optional dimensions (width +
height on the elevation, width on the plan). Cells are sorted by Type Mark,
fill rows left to right inside the drawing area picked on a sheet, and a new
legend + sheet is added when a page is full.

Update re-reads the schedule and re-flows the table: new types slot in,
removed types disappear, the others shift - and anything the user drew
inside a cell (leaders, extra dimensions, text) moves with its cell.

Revit can't create legend views or legend components from scratch: the tool
duplicates any existing Legend view and copies any existing legend component,
so the project needs one Legend with one component in it (one-time setup).

Sections option (schedule source): a legend can't cut, so each type also gets a
real section view across the middle of one placed door / window (auto-picked,
basic host wall; the pick is kept in settings["sec_inst"]). Only the opening and
its wall show, the markers are hidden elsewhere, and the view is placed as a
title-less viewport on the legend's sheet, in a column right of the elevation
(openings_layout "sect" part), opening bottom on the elevation base line.
Stamps: view "sect_view", viewport "sect_vp". Update refits / remakes the views
and re-places their viewports.

Every element the tool makes carries an ExtensibleStorage stamp
(PyShadyOpeningsItem: role + type UniqueId + set id); each legend carries
PyShadyOpeningsSet (JSON: set id, schedule, page, settings, cell rectangles).

Curtain walls (source "Curtain walls"): there is no legend for them, so each
ticked wall gets two model views - an elevation section facing the wall and a
horizontal section looking down at mid-height - in which everything except the
wall (panels, mullions, grid lines, doors in panels) is hidden, and whose
section markers are hidden in every other view. The table is drawn ON THE
SHEET: viewports without title at the cell centres, grid = detail lines on the
sheet, labels = text notes on the sheet. Stamps: views "cw_elev" / "cw_plan",
viewports "cw_vp", sheet items "cw_grid" / "cw_label", dims "cw_elev_dim" /
"cw_plan_dim" (TypeUid = the wall's UniqueId). The set JSON (kind "curtain",
wall list, settings, page) lives on each SHEET of the set, inside
{"cw_sets": {set id: info}} so several curtain sets can share a sheet.
"""
__title__ = "Openings\nSheet"
__author__ = "Shady"

import os
import json
import math
import traceback

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
import System
from System import Guid
from System.Collections.Generic import List
from System.Windows import Visibility
from System.Windows.Controls import CheckBox, ListBoxItem

from Autodesk.Revit.DB import (
    BoundingBoxXYZ, BuiltInCategory, BuiltInParameter, Category, CopyPasteOptions, DimensionStyleType,
    DimensionType, ElementCategoryFilter, ElementId, ElementTransformUtils, ElementType, ElementTypeGroup,
    FamilyInstance, FamilySymbol, FilteredElementCollector, GeometryInstance, Options, Solid, GraphicsStyleType,
    HorizontalTextAlignment, Level, Line, PlanViewPlane, ReferenceArray, StorageType, SubTransaction, TextNote,
    TextNoteOptions, TextNoteType, Transaction, TransactionGroup, TransactionStatus, Transform, View,
    ViewDetailLevel, ViewDuplicateOption, ViewFamily, ViewFamilyType, ViewPlan, ViewSchedule, ViewSection,
    ViewSheet, ViewType, Viewport, ViewportRotation, Wall, WallKind, XYZ,
)
from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel, Entity, ExtensibleStorageFilter, Schema, SchemaBuilder,
)
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import forms, revit, script

from superfilter import curtain_views as CV
from superfilter import openings_layout as OL
from superfilter import sheet_layout as SL
from superfilter.revit_ids import eid_int, element_name, eid_from_int as _eid
from superfilter.markup import QuietWarnings as _Quiet

XAML_FILE = os.path.join(os.path.dirname(__file__), "OpeningsSheetWindow.xaml")
TITLE = "Openings Sheet"

doc = revit.doc
uidoc = revit.uidoc
config = script.get_config()

ITEM_GUID = Guid("b19feac2-4483-42b7-a932-5f7df2de7bcd")    # PyShadyOpeningsItem
SET_GUID = Guid("eb11e987-3a2d-4627-8fd9-53b9b568e886")     # PyShadyOpeningsSet
F_ROLE, F_TYPE, F_SET, F_INFO = "Role", "TypeUid", "SetId", "Info"

SCALES = [20, 25, 50, 100]
SIDES = [(u"Front", "front"), (u"Back", "back")]
# LEGEND_COMPONENT_VIEW values are not documented: every candidate is tried and
# the component's box checked against the type's size (see DirFinder).
PLAN_CANDIDATES = [-8, -7, -6, -5, -9, -4, -3, -2, -1]
ELEV_CANDIDATES = [-7, -6, -5, -4, -3, -2, -1, -9, -8]
DEFAULT_DIR = {"plan": -8, "elev": -7}
HOST_EXTRA_MM = 300.0        # wall stub each side of the opening in plan (model mm)
DIM_OFFSET_MM = 5.0          # dimension line distance from the drawing (paper mm)
DIM_GAP_MM = 7.0             # curtain walls: gap between the mullion string and the overall string
OPENING_CATS = (int(BuiltInCategory.OST_Doors), int(BuiltInCategory.OST_Windows))

SEED_HELP = (u"One-time setup needed.\n\nRevit can't create legend views or legend components from a script, "
             u"so the tool copies existing ones.\n\nCreate any Legend view (View > Legends > Legend) and place one "
             u"legend component in it (Annotate > Component > Legend Component, any door), then run Openings Sheet "
             u"again. That legend is never changed.")

def _bip(name):
    return getattr(BuiltInParameter, name, None)


WIDTH_BIPS = [b for b in (_bip("FAMILY_WIDTH_PARAM"), _bip("DOOR_WIDTH"), _bip("WINDOW_WIDTH")) if b is not None]
HEIGHT_BIPS = [b for b in (_bip("FAMILY_HEIGHT_PARAM"), _bip("DOOR_HEIGHT"), _bip("WINDOW_HEIGHT")) if b is not None]


# ================================================================ small helpers

def _err(ex):
    try:
        return unicode(ex).strip().splitlines()[0]
    except Exception:
        return u"error"


def _bool(v):
    if isinstance(v, basestring):
        return v.strip().lower() in ("true", "1", "yes")
    return bool(v)


def _by_uid(uid):
    if not uid:
        return None
    try:
        return doc.GetElement(uid)
    except Exception:
        return None


def _ids(seq):
    out = List[ElementId]()
    for i in seq:
        out.Add(i)
    return out


def _alive(eid):
    try:
        return doc.GetElement(eid) is not None
    except Exception:
        return False


def _delete(ids):
    """Delete ids one by one (a dimension dies with its helper lines, so some
    ids may be gone already)."""
    n = 0
    for i in ids:
        if not _alive(i):
            continue
        try:
            doc.Delete(i)
            n += 1
        except Exception:
            pass
    return n


def _tx(name):
    t = Transaction(doc, name)
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(_Quiet())
    t.SetFailureHandlingOptions(opts)
    return t


def _end(t, ok):
    """Commit (ok) or roll back an open transaction; True when committed."""
    if not (t.HasStarted() and not t.HasEnded()):
        return False
    if ok:
        return t.Commit() == TransactionStatus.Committed
    t.RollBack()
    return False


# ================================================================ extensible storage

def _item_schema(create):
    s = Schema.Lookup(ITEM_GUID)
    if s is not None or not create:
        return s
    b = SchemaBuilder(ITEM_GUID)
    b.SetSchemaName("PyShadyOpeningsItem")
    b.SetReadAccessLevel(AccessLevel.Public)
    b.SetWriteAccessLevel(AccessLevel.Public)
    b.AddSimpleField(F_ROLE, clr.GetClrType(System.String))
    b.AddSimpleField(F_TYPE, clr.GetClrType(System.String))
    b.AddSimpleField(F_SET, clr.GetClrType(System.String))
    return b.Finish()


def stamp(el, role, type_uid, set_id):
    ent = Entity(_item_schema(True))
    ent.Set[System.String](F_ROLE, role)
    ent.Set[System.String](F_TYPE, type_uid or u"")
    ent.Set[System.String](F_SET, set_id)
    el.SetEntity(ent)


def read_stamp(el, schema):
    """(role, type uid, set id) or None."""
    if schema is None:
        return None
    try:
        ent = el.GetEntity(schema)
        if not ent.IsValid():
            return None
        return (ent.Get[System.String](F_ROLE), ent.Get[System.String](F_TYPE), ent.Get[System.String](F_SET))
    except Exception:
        return None


def _set_schema(create):
    s = Schema.Lookup(SET_GUID)
    if s is not None or not create:
        return s
    b = SchemaBuilder(SET_GUID)
    b.SetSchemaName("PyShadyOpeningsSet")
    b.SetReadAccessLevel(AccessLevel.Public)
    b.SetWriteAccessLevel(AccessLevel.Public)
    b.AddSimpleField(F_INFO, clr.GetClrType(System.String))
    return b.Finish()


def write_set(view, info):
    ent = Entity(_set_schema(True))
    ent.Set[System.String](F_INFO, json.dumps(info))
    view.SetEntity(ent)


def read_set(view, schema):
    if schema is None:
        return None
    try:
        ent = view.GetEntity(schema)
        if not ent.IsValid():
            return None
        return json.loads(ent.Get[System.String](F_INFO) or u"{}") or None
    except Exception:
        return None


def write_cw_set(sheet, info):
    """Curtain-wall set page info on its sheet; other curtain sets on the same sheet are kept."""
    cur = read_set(sheet, _set_schema(False)) or {}
    sets = cur.get("cw_sets") if isinstance(cur.get("cw_sets"), dict) else {}
    sets[info["set"]] = info
    write_set(sheet, {"cw_sets": sets})


def drop_cw_set(sheet, set_id):
    cur = read_set(sheet, _set_schema(False)) or {}
    sets = cur.get("cw_sets") if isinstance(cur.get("cw_sets"), dict) else {}
    if set_id in sets:
        del sets[set_id]
        write_set(sheet, {"cw_sets": sets})


def find_sets():
    """{set id: [(page, legend view, info)] sorted by page}"""
    schema = _set_schema(False)
    out = {}
    if schema is None:
        return out
    for v in FilteredElementCollector(doc).WherePasses(ExtensibleStorageFilter(SET_GUID)):
        if not isinstance(v, View):
            continue
        info = read_set(v, schema)
        if info and info.get("set"):
            out.setdefault(info["set"], []).append((int(info.get("page", 0)), v, info))
        elif info and isinstance(info.get("cw_sets"), dict):          # a sheet carrying curtain-wall sets
            for sid, sinfo in info["cw_sets"].items():
                if sinfo and sid:
                    out.setdefault(sid, []).append((int(sinfo.get("page", 0)), v, sinfo))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return out


# ================================================================ model data

def opening_schedules():
    out = []
    for s in FilteredElementCollector(doc).OfClass(ViewSchedule):
        try:
            if s.IsTemplate or s.IsTitleblockRevisionSchedule:
                continue
            if getattr(s, "IsInternalKeynoteSchedule", False):
                continue
            d = s.Definition
            if d.IsKeySchedule or eid_int(d.CategoryId) not in OPENING_CATS:
                continue
            out.append(s)
        except Exception:
            pass
    out.sort(key=lambda s: OL.natural_key(s.Name))
    return out


def _length(el, bips, names):
    if el is None:
        return 0.0
    for bip in bips:
        try:
            p = el.get_Parameter(bip)
            if p is not None and p.HasValue and p.StorageType == StorageType.Double and p.AsDouble() > 0:
                return p.AsDouble()
        except Exception:
            pass
    for n in names:
        try:
            p = el.LookupParameter(n)
            if p is not None and p.HasValue and p.StorageType == StorageType.Double and p.AsDouble() > 0:
                return p.AsDouble()
        except Exception:
            pass
    return 0.0


def schedule_types(sched):
    """Door / window types shown in the schedule (its filters apply), sorted by
    Type Mark. Each: dict(sym, uid, mark, name, label, w, h (feet), count)."""
    groups = {}
    for el in FilteredElementCollector(doc, sched.Id).WhereElementIsNotElementType():
        try:
            if el.Category is None or eid_int(el.Category.Id) not in OPENING_CATS:
                continue
            sym = doc.GetElement(el.GetTypeId())
        except Exception:
            continue
        if not isinstance(sym, FamilySymbol):
            continue
        g = groups.get(sym.UniqueId)
        if g is None:
            g = groups[sym.UniqueId] = {"sym": sym, "uid": sym.UniqueId, "inst": el, "count": 0, "insts": []}
        g["count"] += 1
        g["insts"].append(eid_int(el.Id))
    out = []
    for g in groups.values():
        sym = g["sym"]
        mark = u""
        try:
            p = sym.get_Parameter(BuiltInParameter.ALL_MODEL_TYPE_MARK)
            mark = (p.AsString() or u"").strip() if p is not None else u""
        except Exception:
            pass
        try:
            fam = sym.FamilyName
        except Exception:
            fam = u""
        g["mark"] = mark
        g["name"] = u"{0}: {1}".format(fam, element_name(sym)) if fam else element_name(sym)
        g["label"] = mark or element_name(sym)
        g["w"] = _length(sym, WIDTH_BIPS, (u"Width",)) or _length(g["inst"], WIDTH_BIPS, (u"Width",))
        g["h"] = _length(sym, HEIGHT_BIPS, (u"Height",)) or _length(g["inst"], HEIGHT_BIPS, (u"Height",))
        del g["inst"]
        out.append(g)
    return OL.sort_types(out)


def text_types():
    out = list(FilteredElementCollector(doc).OfClass(TextNoteType))
    out.sort(key=lambda t: OL.natural_key(element_name(t)))
    return out


def line_styles():
    out = []
    try:
        cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        for sub in cat.SubCategories:
            gs = sub.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs is not None:
                out.append(gs)
    except Exception:
        pass
    out.sort(key=lambda g: OL.natural_key(element_name(g)))
    return out


def invisible_style():
    try:     # <Invisible lines> is not always listed among the Lines sub-categories
        cat = Category.GetCategory(doc, BuiltInCategory.OST_InvisibleLines)
        gs = cat.GetGraphicsStyle(GraphicsStyleType.Projection) if cat is not None else None
        if gs is not None:
            return gs
    except Exception:
        pass
    styles = line_styles()
    try:
        inv = int(BuiltInCategory.OST_InvisibleLines)
        for g in styles:
            if g.GraphicsStyleCategory is not None and eid_int(g.GraphicsStyleCategory.Id) == inv:
                return g
    except Exception:
        pass
    for g in styles:
        if u"invisible" in element_name(g).lower():
            return g
    return None


def dim_types():
    out = []
    for d in FilteredElementCollector(doc).OfClass(DimensionType):
        try:
            if d.StyleType == DimensionStyleType.Linear and element_name(d):
                out.append(d)
        except Exception:
            pass
    out.sort(key=lambda d: OL.natural_key(element_name(d)))
    return out


def tb_types():
    out = list(FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks).WhereElementIsElementType())
    out.sort(key=lambda t: OL.natural_key(tb_label(t)))
    return out


def tb_label(t):
    try:
        return u"{0} : {1}".format(t.FamilyName, element_name(t))
    except Exception:
        return element_name(t)


def viewport_types():
    """Viewport (view title) types, read from a placed viewport's valid types;
    without any viewport, element types of the 'Viewport' family."""
    ids = {}
    for vp in FilteredElementCollector(doc).OfClass(Viewport):
        try:
            ids[eid_int(vp.GetTypeId())] = vp.GetTypeId()
            for tid in vp.GetValidTypes():
                ids[eid_int(tid)] = tid
            if len(ids) > 1:
                break
        except Exception:
            pass
    types = [doc.GetElement(i) for i in ids.values()]
    if not types:
        for et in FilteredElementCollector(doc).OfClass(ElementType):
            try:
                fam = et.FamilyName
            except Exception:
                fam = u""
            if fam in (u"Viewport", u"Viewports"):
                types.append(et)
    types = [t for t in types if t is not None]
    types.sort(key=lambda t: OL.natural_key(element_name(t)))
    return types


def all_sheets():
    out = [s for s in FilteredElementCollector(doc).OfClass(ViewSheet) if not s.IsPlaceholder]
    out.sort(key=lambda s: OL.natural_key(s.SheetNumber))
    return out


def title_block_of(sheet):
    for tb in FilteredElementCollector(doc, sheet.Id).OfCategory(BuiltInCategory.OST_TitleBlocks) \
            .WhereElementIsNotElementType():
        return tb
    return None


def tb_origin(sheet):
    tb = title_block_of(sheet)
    try:
        p = tb.Location.Point
        return XYZ(p.X, p.Y, 0)
    except Exception:
        return XYZ(0, 0, 0)


def owned(view):
    """Elements drawn in (owned by) a view."""
    out = []
    for el in FilteredElementCollector(doc).OwnedByView(view.Id).WhereElementIsNotElementType():
        try:
            if el.Category is None or isinstance(el, (View, Viewport)):
                continue
        except Exception:
            continue
        out.append(el)
    return out


def find_seed():
    """(legend view to duplicate, legend view holding a component, the component)
    or None. Legends made by this tool are used only when nothing else exists."""
    sset = _set_schema(False)
    legends = [v for v in FilteredElementCollector(doc).OfClass(View)
               if v.ViewType == ViewType.Legend and not v.IsTemplate]
    if not legends:
        return None
    legends.sort(key=lambda v: 1 if read_set(v, sset) else 0)
    for v in legends:
        comp = FilteredElementCollector(doc, v.Id).OfCategory(BuiltInCategory.OST_LegendComponents) \
            .WhereElementIsNotElementType().FirstElement()
        if comp is not None:
            return legends[0], v, comp
    return None


# ================================================================ drawing area (per title block type)

def _areas():
    try:
        return json.loads(config.get_option("areas", "") or "{}")
    except Exception:
        return {}


def save_area(tb_uid, area, sheet_label):
    d = _areas()
    entry = {"area": list(area), "sheet": sheet_label}
    if tb_uid:
        d[tb_uid] = entry
    d["_last"] = entry
    config.areas = json.dumps(d)
    script.save_config()


def area_for(tb_uid):
    """(area, picked on sheet, exact) - exact False when the area was picked on
    another title block type (the last one picked is used then)."""
    d = _areas()
    if tb_uid and tb_uid in d:
        return tuple(d[tb_uid]["area"]), d[tb_uid].get("sheet", u""), True
    if "_last" in d:
        return tuple(d["_last"]["area"]), d["_last"].get("sheet", u""), False
    return None, u"", False


def pick_area(tb_type_id, sheet_id=None):
    """Close-pick-reopen: two clicks on a sheet (bottom-left, top-right),
    stored relative to the title block origin for that title block type."""
    sheet = doc.ActiveView if isinstance(doc.ActiveView, ViewSheet) else None
    if sheet is not None and tb_type_id is not None:
        tb = title_block_of(sheet)
        if tb is None or eid_int(tb.GetTypeId()) != tb_type_id:
            sheet = None
    if sheet is None and sheet_id is not None:
        sheet = doc.GetElement(_eid(sheet_id))
    if sheet is None and tb_type_id is not None:
        for tb in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks).WhereElementIsNotElementType():
            if eid_int(tb.GetTypeId()) == tb_type_id:
                sheet = doc.GetElement(tb.OwnerViewId)
                if sheet is not None:
                    break
    if sheet is None and isinstance(doc.ActiveView, ViewSheet):
        sheet = doc.ActiveView
    if sheet is None:
        sheets = all_sheets()
        sheet = sheets[0] if sheets else None
    if sheet is None:
        forms.alert(u"There is no sheet to pick the drawing area on. Create one sheet with the title block first.",
                    title=TITLE)
        return u"No sheet to pick on."
    if doc.ActiveView.Id != sheet.Id:
        uidoc.ActiveView = sheet
    try:
        with forms.WarningBar(title=u"Sheet {0}: click the BOTTOM-LEFT corner of the drawing area. Esc = cancel".format(
                sheet.SheetNumber)):
            p = uidoc.Selection.PickPoint(u"Bottom-left corner of the drawing area")
        with forms.WarningBar(title=u"Now click the TOP-RIGHT corner of the drawing area. Esc = cancel"):
            q = uidoc.Selection.PickPoint(u"Top-right corner of the drawing area")
    except OperationCanceledException:
        return u"Drawing area not changed."
    o = tb_origin(sheet)
    area = SL.normalise((p.X - o.X, p.Y - o.Y), (q.X - o.X, q.Y - o.Y))
    tb = title_block_of(sheet)
    tb_type = doc.GetElement(tb.GetTypeId()) if tb is not None else None
    save_area(tb_type.UniqueId if tb_type is not None else None, area, sheet.SheetNumber)
    return u"Drawing area picked on sheet {0}: {1:.0f} x {2:.0f} mm.".format(
        sheet.SheetNumber, (area[2] - area[0]) * 304.8, (area[3] - area[1]) * 304.8)


# ================================================================ legend geometry

class Frame(object):
    """A legend's 2D frame: x along RightDirection, y along UpDirection, in feet;
    paper mm <-> feet with the set's scale. origin (curtain walls: a section view's
    Origin, or the table's top-left corner on a sheet) is (0, 0) of the frame;
    legends use the model origin, as before."""

    def __init__(self, view, scale, origin=None):
        self.view = view
        self.scale = scale
        self.r = view.RightDirection
        self.u = view.UpDirection
        self.o = origin if origin is not None else XYZ.Zero
        self.ox = self.o.DotProduct(self.r)
        self.oy = self.o.DotProduct(self.u)

    def xyz(self, x, y):
        return self.o.Add(self.r.Multiply(x)).Add(self.u.Multiply(y))

    def vec(self, x, y):
        """A displacement (no origin)."""
        return self.r.Multiply(x).Add(self.u.Multiply(y))

    def ft(self, mm):
        return OL.mm_to_model(mm, self.scale)

    def mm(self, ft):
        return OL.model_to_mm(ft, self.scale)

    def pt(self, xy_mm):
        return self.xyz(self.ft(xy_mm[0]), self.ft(xy_mm[1]))

    def box(self, el):
        """(x0, y0, x1, y1) in feet, or None."""
        try:
            bb = el.get_BoundingBox(self.view)
        except Exception:
            bb = None
        if bb is None:
            return None
        t = bb.Transform
        xs, ys = [], []
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                for z in (bb.Min.Z, bb.Max.Z):
                    p = t.OfPoint(XYZ(x, y, z))
                    xs.append(p.DotProduct(self.r) - self.ox)
                    ys.append(p.DotProduct(self.u) - self.oy)
        return (min(xs), min(ys), max(xs), max(ys))

    def centre_mm(self, el):
        b = self.box(el)
        if b is not None:
            return (self.mm((b[0] + b[2]) / 2.0), self.mm((b[1] + b[3]) / 2.0))
        for attr in ("Coord", "Origin"):
            try:
                p = getattr(el, attr)
                return (self.mm(p.DotProduct(self.r) - self.ox), self.mm(p.DotProduct(self.u) - self.oy))
            except Exception:
                pass
        return None


def _set_param(el, bip, value):
    try:
        p = el.get_Parameter(bip)
        if p is None or p.IsReadOnly:
            return False
        return bool(p.Set(value))
    except Exception:
        return False


class DirFinder(object):
    """Finds the LEGEND_COMPONENT_VIEW integers for plan and elevation by
    trying candidates and checking the component's box against the type's
    width / height. Cached for the run; defaults after 3 types without an answer."""

    def __init__(self, side, notes):
        self.side = side
        self.notes = notes
        self.cache = {}
        self.fails = {"plan": 0, "elev": 0}
        self.bad = set()             # view values Revit crashed on (SEHException...) - never tried again this run

    def _probe(self, comp, fr, c):
        """Box of the component shown with view value c, or None. Each try runs in its own
        sub-transaction that is rolled back, so a value Revit can't draw (it may even throw
        an SEHException from inside Revit) only loses that value, not the type."""
        st = SubTransaction(doc)
        st.Start()
        try:
            if not _set_param(comp, BuiltInParameter.LEGEND_COMPONENT_VIEW, c):
                return None
            doc.Regenerate()
            return fr.box(comp)
        except Exception:
            self.bad.add(c)
            return None
        finally:
            if st.HasStarted() and not st.HasEnded():
                st.RollBack()

    def _try(self, comp, fr, cands, test, w, h, skip, nth):
        hits = 0
        for c in cands:
            if c in skip or c in self.bad:
                continue
            b = self._probe(comp, fr, c)
            if b is not None and test(b[2] - b[0], b[3] - b[1], w, h):
                if hits == nth:
                    return c
                hits += 1
        return None

    def get(self, role, comp, fr, w, h):
        if role in self.cache:
            return self.cache[role]
        found = None
        if w and h:
            if role == "plan":
                found = self._try(comp, fr, PLAN_CANDIDATES, OL.looks_like_plan, w, h, (), 0)
            else:
                skip = (self.cache["plan"],) if "plan" in self.cache else ()
                found = self._try(comp, fr, ELEV_CANDIDATES, OL.looks_like_elevation, w, h, skip,
                                  1 if self.side == "back" else 0)
        if found is not None:
            self.cache[role] = found
            return found
        self.fails[role] += 1
        if self.fails[role] >= 3:
            self.cache[role] = DEFAULT_DIR[role]
            self.notes.append(u"Couldn't confirm which legend view direction is the {0} - used Revit's usual value "
                              u"({1}). Check the drawings.".format(u"plan" if role == "plan" else u"elevation",
                                                                   DEFAULT_DIR[role]))
        return DEFAULT_DIR[role]


# ================================================================ run context

class Ctx(object):
    def __init__(self, st, set_id, rep):
        self.st = st
        self.set_id = set_id
        self.rep = rep
        self.scale = int(st.get("scale") or 50)
        self.text_type = _by_uid(st.get("text_type"))
        if self.text_type is None:
            self.text_type = doc.GetElement(doc.GetDefaultElementTypeId(ElementTypeGroup.TextNoteType))
        self.line_style = _by_uid(st.get("line_style"))
        self.dims = _bool(st.get("dims", True))
        self.dim_type = _by_uid(st.get("dim_type"))
        self.invisible = invisible_style() if self.dims else None
        if self.dims and self.invisible is None:
            rep["notes"].append(u"No <Invisible lines> style found - dimension helper lines use the grid style.")
        self.vp_type = _by_uid(st.get("vp_type"))
        self.seed = None
        self.vft = None              # curtain walls / door-window sections: section view type
        self.sections = False        # door / window sections option (sec_init)
        self.nt = None               # curtain walls: viewport type without title (False = none)
        self.finder = DirFinder(st.get("side", "front"), rep["notes"])
        self.opts = {"pad": 4.0, "dims": 12.0 if self.dims else 0.0, "label": 10.0, "min_w": 20.0}

    def need_seed(self):
        if self.seed is None:
            self.seed = find_seed()
            if self.seed is None:
                raise SeedMissing()
        return self.seed


class SeedMissing(Exception):
    def __init__(self, msg=u"no Legend view with a legend component to copy (one-time setup)"):
        Exception.__init__(self, msg)


def new_report():
    return {"placed": 0, "pages": 0, "sheets_new": 0, "skipped": [], "notes": [], "sets": []}


def new_legend(ctx, schedule_name, n):
    src = ctx.need_seed()[0]
    v = doc.GetElement(src.Duplicate(ViewDuplicateOption.Duplicate))
    _delete([e.Id for e in owned(v)])          # should be empty already
    used = [x.Name for x in FilteredElementCollector(doc).OfClass(View) if x.Id != v.Id]
    v.Name = OL.unique_name(OL.fill_pattern(ctx.st.get("name_pattern"), schedule_name, n), used)
    v.Scale = ctx.scale
    return v


def new_component(ctx, view, sym):
    _dup_view, seed_view, seed_comp = ctx.need_seed()
    new = ElementTransformUtils.CopyElements(seed_view, _ids([seed_comp.Id]), view, Transform.Identity,
                                             CopyPasteOptions())
    comp = doc.GetElement(list(new)[0])
    if not _set_param(comp, BuiltInParameter.LEGEND_COMPONENT, sym.Id):
        doc.Delete(comp.Id)
        raise Exception(u"Revit refused this type as a legend component")
    return comp


ROLE_TXT = {"plan": u"plan", "elev": u"elevation"}


def _make_component(ctx, fr, t, role, host, probe):
    """One legend component of the type for the role. probe=False: no direction search, the value
    already found for the role (or Revit's usual one) is used."""
    step = u"copying the legend component"
    try:
        comp = new_component(ctx, fr.view, t["sym"])
        step = u"setting its length"
        if host:
            _set_param(comp, BuiltInParameter.LEGEND_COMPONENT_LENGTH, host)
        step = u"finding the {0} view direction".format(ROLE_TXT[role])
        if probe:
            d = ctx.finder.get(role, comp, fr, t["w"], t["h"])
        else:
            d = ctx.finder.cache.get(role, DEFAULT_DIR[role])
        step = u"showing the {0} view".format(ROLE_TXT[role])
        if not _set_param(comp, BuiltInParameter.LEGEND_COMPONENT_VIEW, d):
            raise Exception(u"Revit refused the {0} view of this type".format(ROLE_TXT[role]))
        doc.Regenerate()
        stamp(comp, role, t["uid"], ctx.set_id)
        return comp
    except SeedMissing:
        raise
    except Exception as ex:
        raise Exception(u"{0} ({1}): {2}".format(ROLE_TXT[role], step, _err(ex)))


def ensure_components(ctx, fr, t, have):
    """have: {"elev"|"plan": (element, page)}. Missing ones are made in fr's
    legend (page 0); plan components get the host length (width + 2 x 300 mm).
    Each component is made in its own sub-transaction; when Revit fails (it can throw an
    SEHException from inside Revit while a view direction is tried), it is made once more
    without the direction search."""
    host = t["w"] + 2 * HOST_EXTRA_MM / 304.8 if t["w"] else 0.0
    for role in ("plan", "elev"):          # plan first: elevation candidates skip the plan value
        if role in have:
            if host:
                _set_param(have[role][0], BuiltInParameter.LEGEND_COMPONENT_LENGTH, host)
            continue
        first = None
        for probe in (True, False):
            st = SubTransaction(doc)
            st.Start()
            try:
                comp = _make_component(ctx, fr, t, role, host, probe)
                st.Commit()
                have[role] = (comp, 0)
                if first is not None:
                    ctx.rep["notes"].append(u"{0}: the first try failed ({1}) - drawn with the usual {2} "
                                            u"view direction. Check it.".format(t["label"], first, ROLE_TXT[role]))
                break
            except SeedMissing:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
                raise
            except Exception as ex:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
                if first is not None:
                    raise Exception(u"{0}; second try: {1}".format(first, _err(ex)))
                first = _err(ex)


def _comp_ids(have):
    out = []
    for el, _p in have.values():
        try:
            out.append(el.Id)
        except Exception:
            pass                     # rolled back with its SubTransaction
    return out


def move_to_view(ids, src, dst, vec):
    """Move ids by vec; to another legend = copy there (+ vec) and delete the originals."""
    if not ids:
        return []
    if eid_int(src.Id) == eid_int(dst.Id):
        if vec.GetLength() > 1e-9:
            ElementTransformUtils.MoveElements(doc, _ids(ids), vec)
        return list(ids)
    new = ElementTransformUtils.CopyElements(src, _ids(ids), dst, Transform.CreateTranslation(vec),
                                             CopyPasteOptions())
    _delete(ids)
    return list(new)


def sizes_mm(frames, t, comps):
    """Component box sizes in paper mm for the layout."""
    out = {"key": t["uid"], "ew": 0.0, "eh": 0.0, "pw": 0.0, "ph": 0.0}
    for role, kw, kh in (("elev", "ew", "eh"), ("plan", "pw", "ph")):
        el, pi = comps[role]
        fr = frames[pi]
        b = fr.box(el)
        if b is None:                       # fall back on the nominal size
            w = t["w"] + (2 * HOST_EXTRA_MM / 304.8 if role == "plan" and t["w"] else 0.0)
            b = (0, 0, w, t["h"] if role == "elev" else t["w"])
        out[kw], out[kh] = fr.mm(b[2] - b[0]), fr.mm(b[3] - b[1])
        if role == "plan" and fr.box(el) is not None:
            # every plan component is a fresh copy of the same seed, so their wall lines all lie on one
            # line in legend coordinates: measure each plan above / below y = 0 so the layout can put
            # every plan of a row on ONE wall line
            out["pt"], out["pb"] = fr.mm(b[3]), fr.mm(-b[1])
    return out


def _anchor(fr, el, anchor_mm, bottom):
    b = fr.box(el)
    if b is None:
        return
    ax, ay = fr.ft(anchor_mm[0]), fr.ft(anchor_mm[1])
    cx = (b[0] + b[2]) / 2.0
    cy = b[1] if bottom else (b[1] + b[3]) / 2.0
    v = fr.xyz(ax - cx, ay - cy)
    if v.GetLength() > 1e-9:
        ElementTransformUtils.MoveElement(doc, el.Id, v)


def _anchor_wall(fr, el, anchor_mm):
    """Plan: centred across the cell, and moved so legend y = 0 (the reference every plan was
    measured from) lands on the row's wall line - all plans of the row share the move in y."""
    b = fr.box(el)
    if b is None:
        return
    v = fr.xyz(fr.ft(anchor_mm[0]) - (b[0] + b[2]) / 2.0, fr.ft(anchor_mm[1]))
    if v.GetLength() > 1e-9:
        ElementTransformUtils.MoveElement(doc, el.Id, v)


def _detail_line(ctx, fr, a, b, style, role, uid):
    dc = doc.Create.NewDetailCurve(fr.view, Line.CreateBound(fr.xyz(a[0], a[1]), fr.xyz(b[0], b[1])))
    if style is not None:
        try:
            dc.LineStyle = style
        except Exception:
            pass
    stamp(dc, role, uid, ctx.set_id)
    return dc


def make_label(ctx, fr, t, cell, role="label"):
    opts = TextNoteOptions(ctx.text_type.Id)
    opts.HorizontalAlignment = HorizontalTextAlignment.Center
    try:
        from Autodesk.Revit.DB import VerticalTextAlignment
        opts.VerticalAlignment = VerticalTextAlignment.Middle
    except Exception:
        pass
    tn = TextNote.Create(doc, fr.view.Id, fr.pt(cell["label_anchor"]), t["label"], opts)
    stamp(tn, role, t["uid"], ctx.set_id)
    return tn


def centre_labels(fr, labels):
    """Centre each text in its label band (measured): labels = [(text note, cell)]."""
    for tn, cell in labels:
        b = fr.box(tn)
        if b is None:
            continue
        ax, ay = fr.ft(cell["label_anchor"][0]), fr.ft(cell["label_anchor"][1])
        v = fr.vec(ax - (b[0] + b[2]) / 2.0, ay - (b[1] + b[3]) / 2.0)
        if v.GetLength() > 1e-9:
            ElementTransformUtils.MoveElement(doc, tn.Id, v)


def make_dims(ctx, fr, t, comps):
    """Helper detail lines (<Invisible lines>) at the measured edges + one
    dimension between each pair. Returns the number made."""
    eb = fr.box(comps["elev"][0])
    pb = fr.box(comps["plan"][0])
    return dims_from_specs(ctx, fr, OL.dim_specs(eb, pb, t["w"], t["h"], fr.ft(DIM_OFFSET_MM)), t, u"")


def dims_from_specs(ctx, fr, specs, t, prefix):
    made = 0
    style = ctx.invisible or ctx.line_style
    for role, ra, rb, dl in specs:
        role = prefix + role
        sub = SubTransaction(doc)
        sub.Start()
        try:
            la = _detail_line(ctx, fr, ra[0], ra[1], style, role, t["uid"])
            lb = _detail_line(ctx, fr, rb[0], rb[1], style, role, t["uid"])
            refs = ReferenceArray()
            refs.Append(la.GeometryCurve.Reference)
            refs.Append(lb.GeometryCurve.Reference)
            line = Line.CreateBound(fr.xyz(dl[0][0], dl[0][1]), fr.xyz(dl[1][0], dl[1][1]))
            if ctx.dim_type is not None:
                dim = doc.Create.NewDimension(fr.view, line, refs, ctx.dim_type)
            else:
                dim = doc.Create.NewDimension(fr.view, line, refs)
            stamp(dim, role, t["uid"], ctx.set_id)
            sub.Commit()
            made += 1
        except Exception as ex:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            ctx.rep["notes"].append(u"{0}: a dimension was not made ({1})".format(t["label"], _err(ex)))
    return made


def chain_dims(ctx, fr, specs, t, prefix):
    """specs: [(role, [helper line], dimension line)] - one dimension string per spec."""
    made = 0
    style = ctx.invisible or ctx.line_style
    for role, ref_lines, dl in specs:
        role = prefix + role
        sub = SubTransaction(doc)
        sub.Start()
        try:
            refs = ReferenceArray()
            for a, b in ref_lines:
                ln = _detail_line(ctx, fr, a, b, style, role, t["uid"])
                refs.Append(ln.GeometryCurve.Reference)
            line = Line.CreateBound(fr.xyz(dl[0][0], dl[0][1]), fr.xyz(dl[1][0], dl[1][1]))
            if ctx.dim_type is not None:
                dim = doc.Create.NewDimension(fr.view, line, refs, ctx.dim_type)
            else:
                dim = doc.Create.NewDimension(fr.view, line, refs)
            stamp(dim, role, t["uid"], ctx.set_id)
            sub.Commit()
            made += 1
        except Exception as ex:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            ctx.rep["notes"].append(u"{0}: a dimension was not made ({1})".format(t["label"], _err(ex)))
    return made


def place_types(ctx, frames, res, tmap, comps):
    """Bring each type's components to its page, onto the cell anchors, then
    add the Type Mark text and the dimensions."""
    for pi, page in enumerate(res["pages"]):
        fr = frames[pi]
        ok = []
        for uid in page["order"]:
            t, c = tmap[uid], comps[uid]
            sub = SubTransaction(doc)
            sub.Start()
            try:
                for role in ("elev", "plan"):
                    el, src = c[role]
                    if src != pi:
                        new = move_to_view([el.Id], frames[src].view, fr.view, XYZ.Zero)
                        el = doc.GetElement(new[0])
                        stamp(el, role, uid, ctx.set_id)
                        c[role] = (el, pi)
                sub.Commit()
                ok.append(uid)
            except Exception as ex:
                if sub.HasStarted() and not sub.HasEnded():
                    sub.RollBack()
                ctx.rep["skipped"].append((t["label"], u"couldn't move it to page {0}: {1}".format(pi + 1, _err(ex))))
        doc.Regenerate()
        for uid in ok:
            cell = page["cells"][uid]
            _anchor(fr, comps[uid]["elev"][0], cell["elev_anchor"], True)
            if cell.get("plan_wall"):
                _anchor_wall(fr, comps[uid]["plan"][0], cell["plan_anchor"])
            else:
                _anchor(fr, comps[uid]["plan"][0], cell["plan_anchor"], False)
        doc.Regenerate()
        labels = []
        for uid in ok:
            t = tmap[uid]
            try:
                labels.append((make_label(ctx, fr, t, page["cells"][uid]), page["cells"][uid]))
            except Exception as ex:
                ctx.rep["notes"].append(u"{0}: Type Mark text not made ({1})".format(t["label"], _err(ex)))
            if ctx.dims:
                make_dims(ctx, fr, t, comps[uid])
            ctx.rep["placed"] += 1
        doc.Regenerate()
        centre_labels(fr, labels)          # centre the text in its band (measured)


def draw_grid(ctx, fr, page, role="grid"):
    for a, b in page["lines"]:
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 1e-6:
            continue
        try:
            _detail_line(ctx, fr, (fr.ft(a[0]), fr.ft(a[1])), (fr.ft(b[0]), fr.ft(b[1])), ctx.line_style, role, u"")
        except Exception as ex:
            ctx.rep["notes"].append(u"A grid line was not drawn ({0})".format(_err(ex)))


def set_info(ctx, schedule, page_index, cells):
    return {"set": ctx.set_id, "schedule": schedule.UniqueId, "schedule_name": schedule.Name,
            "page": page_index, "settings": ctx.st, "cells": cells}


# ================================================================ sheets / viewports

def area_abs(sheet, area):
    o = tb_origin(sheet)
    return (o.X + area[0], o.Y + area[1], o.X + area[2], o.Y + area[3])


def align_viewport(vp, rect):
    """Viewport box top-left -> the drawing area's top-left; title under the table."""
    doc.Regenerate()
    ol = vp.GetBoxOutline()
    dx = rect[0] - ol.MinimumPoint.X
    dy = rect[3] - ol.MaximumPoint.Y
    c = vp.GetBoxCenter()
    vp.SetBoxCenter(XYZ(c.X + dx, c.Y + dy, c.Z))
    title_under(vp)


TITLE_GAP_MM = 4.0      # paper gap between the table and its viewport title


def title_under(vp):
    """Put the viewport title just below the table, left-aligned, with its line as long as
    the table is wide (it used to sit across the plans with a short line)."""
    try:
        doc.Regenerate()
        box = vp.GetBoxOutline()
        lab = vp.GetLabelOutline()
        if lab is None or lab.IsEmpty:
            return                                   # viewport type without a title
        gap = TITLE_GAP_MM / 304.8
        dx = box.MinimumPoint.X - lab.MinimumPoint.X
        dy = (box.MinimumPoint.Y - gap) - lab.MaximumPoint.Y
        off = vp.LabelOffset
        vp.LabelOffset = XYZ(off.X + dx, off.Y + dy, off.Z)
        vp.LabelLineLength = box.MaximumPoint.X - box.MinimumPoint.X
    except Exception:
        pass                                         # older Revit / no title: leave it


def new_sheets(ctx, count, schedule_name, first_page, tb_type):
    if count <= 0:
        return []
    if tb_type is None:
        ctx.rep["notes"].append(u"No title block chosen - {0} legend(s) not placed on sheets.".format(count))
        return [None] * count
    used = [s.SheetNumber for s in FilteredElementCollector(doc).OfClass(ViewSheet)]
    nums = SL.next_numbers((ctx.st.get("first") or u"A-101").strip(), count, used)
    out = []
    for k, num in enumerate(nums):
        s = ViewSheet.Create(doc, tb_type.Id)
        s.SheetNumber = num
        s.Name = OL.fill_pattern(ctx.st.get("sheet_name") or u"Openings {n}", schedule_name, first_page + k + 1)
        out.append(s)
        ctx.rep["sheets_new"] += 1
    return out


def place_on_sheet(ctx, sheet, view, area):
    if sheet is None:
        return None
    if not Viewport.CanAddViewToSheet(doc, sheet.Id, view.Id):
        ctx.rep["notes"].append(u"{0} can't be placed on sheet {1}.".format(view.Name, sheet.SheetNumber))
        return None
    rect = area_abs(sheet, area)
    vp = Viewport.Create(doc, sheet.Id, view.Id, XYZ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0, 0))
    if ctx.vp_type is not None:
        try:
            vp.ChangeTypeId(ctx.vp_type.Id)
        except Exception as ex:
            ctx.rep["notes"].append(u"Viewport type not applied ({0})".format(_err(ex)))
    align_viewport(vp, rect)
    return vp


def viewports_of(view):
    return [vp for vp in FilteredElementCollector(doc).OfClass(Viewport) if eid_int(vp.ViewId) == eid_int(view.Id)]


def area_mm(area):
    return (area[2] - area[0]) * 304.8, (area[3] - area[1]) * 304.8


# ================================================================ create

def run_create(st):
    rep = new_report()
    sched = _by_uid(st.get("schedule"))
    if sched is None:
        return u"The schedule no longer exists."
    types = schedule_types(sched)
    if not types:
        return u"The schedule shows no doors / windows."
    if find_seed() is None:
        forms.alert(SEED_HELP, title=TITLE)
        return u"One-time setup needed: a Legend view with one legend component."
    area = st.get("area")
    if not area:
        return u"Pick the drawing area first."
    aw, ah = area_mm(area)
    set_id = Guid.NewGuid().ToString()
    ctx = Ctx(st, set_id, rep)
    tmap = dict((t["uid"], t) for t in types)

    tg = TransactionGroup(doc, u"Openings Sheet - create")
    tg.Start()
    try:
        t = _tx(u"Openings Sheet - create")
        t.Start()
        ok = False
        try:
            frames = [Frame(new_legend(ctx, sched.Name, 1), ctx.scale)]
            comps, usable = {}, []
            for ty in types:
                sub = SubTransaction(doc)
                sub.Start()
                have = {}
                try:
                    ensure_components(ctx, frames[0], ty, have)
                    sub.Commit()
                    comps[ty["uid"]] = have
                    usable.append(ty)
                except Exception as ex:
                    if sub.HasStarted() and not sub.HasEnded():
                        sub.RollBack()
                    rep["skipped"].append((ty["label"], _err(ex)))
            if not usable:
                raise Exception(u"no type could be drawn as a legend component")
            doc.Regenerate()
            secs = sec_build(ctx, usable, {}) if sec_init(ctx) else {}
            res = OL.layout(with_sections([sizes_mm(frames, ty, comps[ty["uid"]]) for ty in usable], secs,
                                          ctx.scale), aw, ah, ctx.opts)
            _layout_notes(rep, res, tmap)
            for k in range(1, len(res["pages"])):
                frames.append(Frame(new_legend(ctx, sched.Name, k + 1), ctx.scale))
            place_types(ctx, frames, res, tmap, comps)
            for pi, page in enumerate(res["pages"]):
                draw_grid(ctx, frames[pi], page)
                write_set(frames[pi].view, set_info(ctx, sched, pi, page["cells"]))
            rep["pages"] = len(res["pages"])

            # sheets
            sheets = []
            if st.get("sheet_mode") == "existing":
                sheets = [s for s in (_by_uid(u) for u in st.get("sheets", [])) if s is not None][:rep["pages"]]
            tb_type = _by_uid(st.get("tb"))
            if tb_type is None and sheets:
                tb = title_block_of(sheets[0])
                tb_type = doc.GetElement(tb.GetTypeId()) if tb is not None else None
            sheets += new_sheets(ctx, rep["pages"] - len(sheets), sched.Name, len(sheets), tb_type)
            numbers = []
            for fr, sheet in zip(frames, sheets):
                if place_on_sheet(ctx, sheet, fr.view, area) is not None:
                    numbers.append(sheet.SheetNumber)
            place_sections(ctx, frames, res, secs)
            ok = True
        finally:
            committed = _end(t, ok)
        if not committed:
            raise Exception(u"Revit did not accept the changes")
        tg.Assimilate()
    except SeedMissing:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        forms.alert(SEED_HELP, title=TITLE)
        return u"One-time setup needed."
    finally:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()

    msg = u"{0} type(s) placed on {1} legend page(s) of '{2}'{3}.".format(
        rep["placed"], rep["pages"], sched.Name,
        u", sheets " + u", ".join(numbers) if numbers else u"")
    return _summary(msg, rep)


def _layout_notes(rep, res, tmap):
    for k in res["too_wide"]:
        rep["notes"].append(u"{0} is wider than the drawing area.".format(tmap[k]["label"]))
    if res["too_tall"]:
        rep["notes"].append(u"A row is taller than the drawing area ({0}...) - try a smaller scale.".format(
            tmap[res["too_tall"][0]]["label"]))


def _summary(msg, rep):
    lines = [msg]
    if rep["sheets_new"]:
        lines.append(u"{0} new sheet(s) created.".format(rep["sheets_new"]))
    lines.extend(rep["sets"])
    if rep["skipped"]:
        lines.append(u"\nSkipped ({0}):".format(len(rep["skipped"])))
        lines.extend(u"  {0}: {1}".format(a, b) for a, b in rep["skipped"][:15])
    if rep["notes"]:
        lines.append(u"\nNotes:")
        seen = []
        for n in rep["notes"]:
            if n not in seen:
                seen.append(n)
        lines.extend(u"  " + n for n in seen[:15])
    forms.alert(u"\n".join(lines), title=TITLE)
    return msg


# ================================================================ update (re-sort + re-flow)

def update_set(set_id, pages, rep):
    info0 = pages[0][2]
    st = dict(info0.get("settings") or {})
    label = info0.get("schedule_name") or u"?"
    sched = _by_uid(info0.get("schedule"))
    if sched is None:
        rep["sets"].append(u"'{0}': the schedule was deleted - skipped.".format(label))
        return
    area = st.get("area")
    if not area:
        rep["sets"].append(u"'{0}': no drawing area stored with the set - skipped.".format(label))
        return
    ctx = Ctx(st, set_id, rep)
    frames = [Frame(v, ctx.scale) for _p, v, _i in pages]
    keep_vp = {}                       # viewport -> its box top-left before the update
    for fr in frames:
        for vp in viewports_of(fr.view):
            try:
                ol = vp.GetBoxOutline()
                keep_vp[eid_int(vp.Id)] = (ol.MinimumPoint.X, ol.MaximumPoint.Y)
            except Exception:
                pass
    old_cells = {}
    for pi, (_p, _v, info) in enumerate(pages):
        for uid, cell in (info.get("cells") or {}).items():
            old_cells[uid] = (pi, cell)
    types = schedule_types(sched)
    tmap = dict((t["uid"], t) for t in types)
    kept, removed, added = OL.type_diff(list(old_cells.keys()), [t["uid"] for t in types])

    # ---- 1. sort out what is in the legends (before anything moves)
    schema = _item_schema(False)
    comps, drop, groups = {}, [], {}
    for pi, fr in enumerate(frames):
        here = dict((u, c) for u, (p, c) in old_cells.items() if p == pi)
        for el in owned(fr.view):
            s = read_stamp(el, schema)
            if s is not None and s[2] == set_id:
                role, uid = s[0], s[1]
                if role == "elev" and uid in tmap and role not in comps.get(uid, {}):
                    comps.setdefault(uid, {})[role] = (el, pi)
                else:
                    drop.append(el.Id)          # grid, Type Mark texts, dims: redrawn; removed types
                continue
            c = fr.centre_mm(el)
            if c is None:
                continue
            uid, part = OL.find_cell(here, c)
            if uid is None:
                continue                         # outside the table: left alone
            if uid not in tmap:
                drop.append(el.Id)               # user items of a removed type
            else:
                groups.setdefault((uid, part, pi), []).append(el.Id)
    _delete(drop)

    # ---- 2. components for new types (and ones the user deleted)
    usable = []
    for t in types:
        have = comps.setdefault(t["uid"], {})
        sub = SubTransaction(doc)
        sub.Start()
        try:
            ensure_components(ctx, frames[0], t, have)
            sub.Commit()
            usable.append(t)
        except SeedMissing:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            rep["skipped"].append((t["label"], u"no legend component to copy (one-time setup: a Legend with one "
                                               u"legend component)"))
        except Exception as ex:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            rep["skipped"].append((t["label"], _err(ex)))
    # types that can't be drawn any more leave the table (their old content too)
    usable_ids = set(t["uid"] for t in usable)
    for t in types:
        if t["uid"] in usable_ids:
            continue
        _delete(_comp_ids(comps.get(t["uid"], {})))
        for key in [k for k in groups if k[0] == t["uid"]]:
            _delete(groups.pop(key))
    doc.Regenerate()

    # ---- 3. sections (option), new layout, more legends if needed
    secs = {}
    if sec_init(ctx):
        old_secs = sect_views_of(set_id)
        drop_section_vps(dict((u, {"view": v}) for u, v in old_secs.items()))
        secs = sec_build(ctx, usable, old_secs)
    aw, ah = area_mm(area)
    res = OL.layout(with_sections([sizes_mm(frames, t, comps[t["uid"]]) for t in usable], secs, ctx.scale),
                    aw, ah, ctx.opts)
    _layout_notes(rep, res, tmap)
    n_old = len(frames)
    for k in range(n_old, len(res["pages"])):
        frames.append(Frame(new_legend(ctx, sched.Name, k + 1), ctx.scale))

    # ---- 4. move what the user drew in each cell with the cell
    lost = 0
    for (uid, part, pi), ids in groups.items():
        new_pi = OL.page_of(res, uid)
        if new_pi is None:
            _delete(ids)
            continue
        dx, dy = OL.part_offset(old_cells[uid][1], res["pages"][new_pi]["cells"][uid], part)
        fr = frames[pi]
        sub = SubTransaction(doc)
        sub.Start()
        try:
            move_to_view([i for i in ids if _alive(i)], fr.view, frames[new_pi].view, fr.xyz(fr.ft(dx), fr.ft(dy)))
            sub.Commit()
        except Exception:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            lost += len(ids)
    if lost:
        rep["notes"].append(u"'{0}': {1} element(s) drawn in cells could not be moved with their cell "
                            u"(e.g. a dimension to a component on another page) - left where they were.".format(
                                label, lost))

    # ---- 5. tool content, grid, stamps
    place_types(ctx, frames, res, tmap, comps)
    for pi, fr in enumerate(frames):
        page = res["pages"][pi] if pi < len(res["pages"]) else None
        if page is not None:
            draw_grid(ctx, fr, page)
        write_set(fr.view, set_info(ctx, sched, pi, page["cells"] if page else {}))

    # ---- 6. sheets: new pages get new sheets; every viewport re-aligned
    numbers = []
    if len(frames) > n_old:
        tb_type = _by_uid(st.get("tb"))
        if tb_type is None:
            for vp in viewports_of(frames[0].view):
                tb = title_block_of(doc.GetElement(vp.SheetId))
                tb_type = doc.GetElement(tb.GetTypeId()) if tb is not None else None
                break
        sheets = new_sheets(ctx, len(frames) - n_old, sched.Name, n_old, tb_type)
        for fr, sheet in zip(frames[n_old:], sheets):
            if place_on_sheet(ctx, sheet, fr.view, area) is not None:
                numbers.append(sheet.SheetNumber)
    for fr in frames[:n_old]:
        for vp in viewports_of(fr.view):
            try:
                tl = keep_vp.get(eid_int(vp.Id))
                if tl is None:
                    align_viewport(vp, area_abs(doc.GetElement(vp.SheetId), area))
                else:                    # the table stays where the user left it (top-left kept)
                    doc.Regenerate()
                    ol = vp.GetBoxOutline()
                    c = vp.GetBoxCenter()
                    vp.SetBoxCenter(XYZ(c.X + tl[0] - ol.MinimumPoint.X, c.Y + tl[1] - ol.MaximumPoint.Y, c.Z))
                    title_under(vp)
            except Exception:
                pass
    place_sections(ctx, frames, res, secs)
    empty = [fr.view.Name for fr in frames[len(res["pages"]):]]
    text = u"'{0}': {1} kept, {2} added, {3} removed - {4} page(s).".format(
        label, len([k for k in kept if k in tmap]), len(added), len(removed), len(res["pages"]))
    if numbers:
        text += u" New sheet(s): " + u", ".join(numbers) + u"."
    if empty:
        text += u" Now empty (not deleted): " + u", ".join(empty) + u"."
    rep["sets"].append(text)
    rep["pages"] += len(res["pages"])


def run_update(set_ids):
    sets = find_sets()
    rep = new_report()
    todo = [s for s in set_ids if s in sets]
    if not todo:
        return u"Nothing to update."
    tg = TransactionGroup(doc, u"Openings Sheet - update")
    tg.Start()
    try:
        for set_id in todo:
            t = _tx(u"Openings Sheet - update")
            t.Start()
            ok = False
            try:
                if (sets[set_id][0][2] or {}).get("kind") == "curtain":
                    update_cw_set(set_id, sets[set_id], rep)
                else:
                    update_set(set_id, sets[set_id], rep)
                ok = True
            except Exception as ex:
                rep["sets"].append(u"A set could not be updated (rolled back): {0}".format(_err(ex)))
            finally:
                if not _end(t, ok) and ok:
                    rep["sets"].append(u"Revit did not accept the update of a set.")
        tg.Assimilate()
    finally:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
    return _summary(u"Updated {0} openings sheet set(s): {1} type(s) placed.".format(len(todo), rep["placed"]), rep)


def set_label(set_id, pages):
    info = pages[0][2]
    if info.get("kind") == "curtain":
        nums = [v.SheetNumber for _p, v, _i in pages if isinstance(v, ViewSheet)]
        n = len((info.get("settings") or {}).get("walls") or [])
        return u"Curtain walls   -   {0} wall(s)   -   {1} page(s)   -   sheets {2}".format(
            n, len(pages), u", ".join(nums) if nums else u"(none)")
    nums = []
    for _p, v, _i in pages:
        for vp in viewports_of(v):
            s = doc.GetElement(vp.SheetId)
            if s is not None and s.SheetNumber not in nums:
                nums.append(s.SheetNumber)
    sched = _by_uid(info.get("schedule"))
    name = sched.Name if sched is not None else u"{0} (schedule deleted)".format(info.get("schedule_name") or u"?")
    return u"{0}   -   {1} page(s)   -   sheets {2}".format(name, len(pages), u", ".join(nums) if nums else u"(none)")


# ================================================================ curtain walls

CW_MARGIN_MM = 300.0     # crop margin around the wall (model mm)
CW_CLIP_MM = 500.0       # near / far clip each side of the wall line (model mm)
CW_DEPTH_MM = 1500.0     # default plan crop depth each side of the wall line (model mm)
CW_NAME = u"Curtain walls"
NO_TITLE = u"pyShady - No Title"
CW_SHEET_ROLES = ("cw_vp", "cw_grid", "cw_label", "cw_elev_dim", "cw_plan_dim")
# categories hidden as a whole in the curtain-wall views (datums + other views' markers)
CW_HIDE_CATS = ("OST_Levels", "OST_Grids", "OST_CLines", "OST_Viewers", "OST_SectionBox", "OST_Elev",
                "OST_CalloutHeads", "OST_SectionHeads", "OST_ElevationMarks")
# views a section marker can show up in
MARKER_VIEW_TYPES = [getattr(ViewType, n) for n in ("FloorPlan", "CeilingPlan", "EngineeringPlan", "AreaPlan",
                                                    "Section", "Elevation", "Detail", "ThreeD")
                     if hasattr(ViewType, n)]


def _bic(name):
    return getattr(BuiltInCategory, name, None)


def _t3(p):
    return (p.X, p.Y, p.Z)


def _p3(t):
    return XYZ(t[0], t[1], t[2])


def is_curtain(w):
    try:
        return isinstance(w, Wall) and w.WallType is not None and w.WallType.Kind == WallKind.Curtain
    except Exception:
        return False


def _pstr(el, bip):
    try:
        p = el.get_Parameter(bip)
        return (p.AsString() or u"").strip() if p is not None else u""
    except Exception:
        return u""


def length_text(ft):
    try:
        from Autodesk.Revit.DB import SpecTypeId, UnitFormatUtils
        return UnitFormatUtils.Format(doc.GetUnits(), SpecTypeId.Length, ft, False)
    except Exception:
        return CV.metres(ft)


def wall_info(w, mode="mark"):
    wt = doc.GetElement(w.GetTypeId())
    mark = _pstr(w, BuiltInParameter.ALL_MODEL_MARK)
    tmark = _pstr(wt, BuiltInParameter.ALL_MODEL_TYPE_MARK) if wt is not None else u""
    tname = element_name(wt)
    lvl = doc.GetElement(w.LevelId)
    try:
        length = w.Location.Curve.Length
    except Exception:
        length = 0.0
    return {"wall": w, "uid": w.UniqueId, "mark": mark, "type_mark": tmark, "type_name": tname,
            "level": element_name(lvl) if lvl is not None else u"", "length": length,
            "label": CV.cell_label(mark, tmark, tname, mode)}


def curtain_walls():
    """Every curtain wall of the model (groups included), Mark order (no Mark last)."""
    out = []
    for w in FilteredElementCollector(doc).OfClass(Wall).WhereElementIsNotElementType():
        if is_curtain(w):
            try:
                out.append(wall_info(w))
            except Exception:
                pass
    out.sort(key=lambda d: (0 if d["mark"] else 1, OL.natural_key(d["mark"]), OL.natural_key(d["type_name"]),
                            OL.natural_key(d["level"])))
    return out


def section_types():
    out = [t for t in FilteredElementCollector(doc).OfClass(ViewFamilyType) if t.ViewFamily == ViewFamily.Section]
    out.sort(key=lambda t: OL.natural_key(element_name(t)))
    return out


def wall_geom(w, st):
    """Section boxes (curtain_views.frames) + the wall's line / heights, or None."""
    c = w.Location.Curve
    a, b = c.GetEndPoint(0), c.GetEndPoint(1)
    bulge = 0.0
    if not isinstance(c, Line):
        m = c.Evaluate(0.5, True)
        bulge = CV.sagitta((a.X, a.Y), (b.X, b.Y), (m.X, m.Y))
    bb = w.get_BoundingBox(None)
    if bb is None:
        return None
    o = w.Orientation
    depth = CV.parse_mm(u"{0}".format(st.get("depth_mm") or CW_DEPTH_MM), CW_DEPTH_MM)
    g = CV.frames((a.X, a.Y), (b.X, b.Y), bb.Min.Z, bb.Max.Z, (o.X, o.Y), st.get("look") or "inside",
                  CW_MARGIN_MM * CV.MM, CW_CLIP_MM * CV.MM, depth * CV.MM, bulge)
    if g is None:
        return None
    try:
        thick = w.Width
    except Exception:
        thick = 0.0
    g.update({"p0": (a.X, a.Y), "p1": (b.X, b.Y), "zb": bb.Min.Z, "zt": bb.Max.Z, "thick": thick, "bulge": bulge})
    return g


def section_box(box):
    tr = Transform.Identity
    tr.Origin = _p3(box["origin"])
    tr.BasisX = _p3(box["bx"])
    tr.BasisY = _p3(box["by"])
    tr.BasisZ = _p3(box["bz"])
    bb = BoundingBoxXYZ()
    bb.Transform = tr
    bb.Min = _p3(box["min"])
    bb.Max = _p3(box["max"])
    return bb


def _prep_view(ctx, v, name):
    try:
        v.ViewTemplateId = ElementId.InvalidElementId
    except Exception:
        pass
    v.Name = name
    v.Scale = ctx.scale
    v.CropBoxActive = True
    v.CropBoxVisible = False
    bip = _bip("VIEWER_ANNOTATION_CROP_ACTIVE")
    if bip is not None:
        _set_param(v, bip, 0)
    try:
        v.DetailLevel = ViewDetailLevel.Fine
    except Exception:
        pass


def make_elev_view(ctx, g, name):
    if ctx.vft is None:
        raise Exception(u"no section view type")
    v = ViewSection.CreateSection(doc, ctx.vft.Id, section_box(g["elev"]))
    _prep_view(ctx, v, name)
    return v


def make_plan_view(ctx, w, g, name):
    """A horizontal section looking down; if Revit refuses one, a floor plan with a crop
    rotated along the wall."""
    if ctx.vft is None:
        raise Exception(u"no section view type")
    v = None
    if getattr(ctx, "no_hsec", False):
        return _named(ctx, plan_fallback(ctx, w, g), name)
    sub = SubTransaction(doc)
    sub.Start()
    try:
        v = ViewSection.CreateSection(doc, ctx.vft.Id, section_box(g["plan"]))
        doc.Regenerate()
        if v.ViewDirection.Z < 0.99:          # ViewDirection points at the viewer: up for a plan
            raise Exception(u"the section did not come out horizontal")
        sub.Commit()
    except Exception as ex:
        if sub.HasStarted() and not sub.HasEnded():
            sub.RollBack()
        v = None
        ctx.no_hsec = True
        ctx.rep["notes"].append(u"Revit refused a horizontal section ({0}) - CW plans are floor plans with a "
                                u"crop rotated along the wall.".format(_err(ex)))
    if v is None:
        v = plan_fallback(ctx, w, g)
    return _named(ctx, v, name)


def _named(ctx, v, name):
    _prep_view(ctx, v, name)
    return v


def plan_fallback(ctx, w, g):
    vft = None
    for t in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if t.ViewFamily == ViewFamily.FloorPlan:
            vft = t
            break
    lvl = doc.GetElement(w.LevelId)
    if vft is None or not isinstance(lvl, Level):
        raise Exception(u"no floor plan type / wall level for the plan")
    v = ViewPlan.Create(doc, vft.Id, lvl.Id)
    try:
        v.ViewTemplateId = ElementId.InvalidElementId
    except Exception:
        pass
    set_plan_range(ctx, v, lvl, g)
    v.CropBoxActive = True
    doc.Regenerate()
    box = g["plan"]
    if not turn_plan(v, box):
        ctx.rep["notes"].append(u"'{0}': the view could not be turned along its wall - its viewport is turned on "
                                u"the sheet instead (exact for walls square to the project, else the nearest 90 "
                                u"degrees).".format(v.Name))
    return v


def _wall_across(v, bx):
    """|cos| between the view's right direction and the wall: 1 = the wall runs across."""
    r = v.RightDirection
    return abs(r.X * bx[0] + r.Y * bx[1])


def _crop_candidates(v):
    """Every way to get hold of a plan's crop region element (none is reliable on its own)."""
    out = []
    try:                               # 1. shown crop region = an element of the view itself
        bic = _bic("OST_CropBoundary")
        if bic is not None:
            for el in FilteredElementCollector(doc, v.Id).OfCategory(bic).WhereElementIsNotElementType():
                out.append(el.Id)
    except Exception:
        pass
    i = crop_element(v)                # 2. delete-and-roll-back, 3. dependent elements
    if i is not None:
        out.append(i)
    seen, uniq = set(), []
    for i in out:
        if eid_int(i) not in seen and eid_int(i) != eid_int(v.Id):
            seen.add(eid_int(i))
            uniq.append(i)
    return uniq


def turn_plan(v, box):
    """Rotate the plan's crop region (which turns the view) until the wall runs across the
    view, whatever its angle. -> True when the wall is horizontal in the view."""
    bx = box["bx"]
    if _wall_across(v, bx) > 0.9999:
        return True
    was = v.CropBoxVisible
    v.CropBoxVisible = True            # the crop region must be shown to be rotated
    doc.Regenerate()
    o = box["origin"]
    axis = Line.CreateBound(XYZ(o[0], o[1], 0), XYZ(o[0], o[1], 1))
    for cid in _crop_candidates(v):
        for _try in range(3):
            r = v.RightDirection
            rot = math.atan2(bx[1], bx[0]) - math.atan2(r.Y, r.X)
            rot = math.atan2(math.sin(rot), math.cos(rot))
            if rot > math.pi / 2:          # the smaller turn: the wall may run either way
                rot -= math.pi
            elif rot < -math.pi / 2:
                rot += math.pi
            sub = SubTransaction(doc)
            sub.Start()
            try:
                ElementTransformUtils.RotateElement(doc, cid, axis, rot)
                doc.Regenerate()
                sub.Commit()
            except Exception:
                if sub.HasStarted() and not sub.HasEnded():
                    sub.RollBack()
                break
            if _wall_across(v, bx) > 0.9999:
                v.CropBoxVisible = was
                return True
    v.CropBoxVisible = was
    return _wall_across(v, bx) > 0.9999


def set_plan_range(ctx, v, lvl, g):
    try:
        base = lvl.ProjectElevation
        cut = (g["zb"] + g["zt"]) / 2.0 - base
        low = g["zb"] - base - CW_MARGIN_MM * CV.MM
        vr = v.GetViewRange()
        for plane in (PlanViewPlane.TopClipPlane, PlanViewPlane.BottomClipPlane, PlanViewPlane.ViewDepthPlane):
            try:
                vr.SetLevelId(plane, lvl.Id)
            except Exception:
                pass
        vr.SetOffset(PlanViewPlane.TopClipPlane, max(cut + 1.0, g["zt"] - base))
        vr.SetOffset(PlanViewPlane.CutPlane, cut)
        vr.SetOffset(PlanViewPlane.BottomClipPlane, low)
        vr.SetOffset(PlanViewPlane.ViewDepthPlane, low)
        v.SetViewRange(vr)
    except Exception as ex:
        ctx.rep["notes"].append(u"A CW plan's view range was not set ({0}).".format(_err(ex)))


def crop_element(v):
    """The view's crop region element. Reliable way: delete the view inside a sub-transaction
    that is rolled back - Revit lists the crop region among the deleted elements."""
    cb = _bic("OST_CropBoundary")
    sub = SubTransaction(doc)
    sub.Start()
    try:
        gone = list(doc.Delete(v.Id))
    except Exception:
        gone = []
    finally:
        if sub.HasStarted() and not sub.HasEnded():
            sub.RollBack()
    for i in gone:
        el = doc.GetElement(i)
        try:
            if el is not None and eid_int(i) != eid_int(v.Id) and el.Category is not None and \
                    cb is not None and eid_int(el.Category.Id) == int(cb):
                return i
        except Exception:
            pass
    for name in ("OST_CropBoundary", "OST_Viewers"):
        bic = _bic(name)
        if bic is None:
            continue
        try:
            ids = [i for i in v.GetDependentElements(ElementCategoryFilter(bic)) if eid_int(i) != eid_int(v.Id)]
            if ids:
                return ids[0]
        except Exception:
            pass
    return None


def fit_view(v, box, keep_z=False):
    """Crop an existing view to box (curtain_views frame) in the view's own crop frame.
    False when the view looks another way or its cut plane is no longer in front of the
    wall (the caller recreates the view then)."""
    cb = v.CropBox
    t = cb.Transform
    if not CV.same_axes(_t3(t.BasisX), _t3(t.BasisZ), box["bx"], box["bz"]):
        return False
    inv = t.Inverse
    pts = [inv.OfPoint(_p3(p)) for p in CV.box_corners(box)]
    lo = XYZ(min(p.X for p in pts), min(p.Y for p in pts), min(p.Z for p in pts))
    hi = XYZ(max(p.X for p in pts), max(p.Y for p in pts), max(p.Z for p in pts))
    if keep_z or isinstance(v, ViewPlan):
        zmin, zmax = cb.Min.Z, cb.Max.Z
    else:
        # the cut plane (Max.Z) stays where Revit put it: only the far clip follows the wall
        if abs(hi.Z - cb.Max.Z) > 0.1:
            return False
        zmin, zmax = lo.Z, cb.Max.Z
    cb.Min = XYZ(lo.X, lo.Y, zmin)
    cb.Max = XYZ(hi.X, hi.Y, zmax)
    v.CropBox = cb
    return True


def _still_fits(v, kind, g):
    """An existing view can be kept (its crop is refitted later): a plan always; an elevation
    while it still looks square at the wall and the wall is still inside its clip depth."""
    if kind == "plan":
        return True
    try:
        n = v.ViewDirection
        d = XYZ(g["p1"][0] - g["p0"][0], g["p1"][1] - g["p0"][1], 0).Normalize()
        if abs(n.DotProduct(d)) > 0.02 or abs(n.Z) > 0.02:
            return False
        cb = v.CropBox
        mid = XYZ((g["p0"][0] + g["p1"][0]) / 2.0, (g["p0"][1] + g["p1"][1]) / 2.0, (g["zb"] + g["zt"]) / 2.0)
        z = cb.Transform.Inverse.OfPoint(mid).Z
        return cb.Min.Z <= z <= cb.Max.Z
    except Exception:
        return False


def ensure_cw_views(ctx, info, g, have, used):
    """have: {"elev": view, "plan": view} of the wall (may be empty / partial): existing views get
    the wall's current crop, views looking the wrong way (wall rotated / flipped) or missing ones
    are (re)made with their old name."""
    for kind in ("elev", "plan"):
        v = have.get(kind)
        name = None
        if v is not None:
            ok = False
            try:
                ok = _still_fits(v, kind, g) or fit_view(v, g[kind])
                if ok and kind == "plan" and isinstance(v, ViewPlan) and not turn_plan(v, g["plan"]):
                    ctx.rep["notes"].append(u"'{0}': still not turned along its wall - its viewport is turned "
                                            u"on the sheet instead.".format(v.Name))
                if ok and isinstance(v, ViewPlan):
                    lvl = doc.GetElement(info["wall"].LevelId)
                    if isinstance(lvl, Level):
                        set_plan_range(ctx, v, lvl, g)
                if ok:
                    v.Scale = ctx.scale
            except Exception:
                ok = False
            if ok:
                continue
            name = v.Name
            doc.Delete(v.Id)
            if name in used:
                used.remove(name)
        if name is None:
            name = CV.view_name(info["label"], kind, used)
        if kind == "elev":
            v = make_elev_view(ctx, g, name)
        else:
            v = make_plan_view(ctx, info["wall"], g, name)
        used.append(v.Name)
        stamp(v, "cw_" + kind, info["uid"], ctx.set_id)
        have[kind] = v


def wall_parts(w):
    """Ids (int) that stay visible: the wall, its panels, mullions, grid lines, inserts
    (doors in panels) and their nested parts."""
    ids = set([eid_int(w.Id)])
    cg = None
    try:
        cg = w.CurtainGrid
    except Exception:
        pass
    if cg is not None:
        for getter in ("GetPanelIds", "GetMullionIds", "GetUGridLineIds", "GetVGridLineIds"):
            try:
                for i in getattr(cg, getter)():
                    ids.add(eid_int(i))
            except Exception:
                pass
    try:
        for i in w.FindInserts(True, True, True, True):
            ids.add(eid_int(i))
    except Exception:
        pass
    for i in list(ids):
        el = doc.GetElement(_eid(i))
        if isinstance(el, FamilyInstance):
            try:
                for s in el.GetSubComponentIds():
                    ids.add(eid_int(s))
            except Exception:
                pass
    return ids


def _to_hide(el, v, keep, own):
    i = eid_int(el.Id)
    if i in keep or i in own or i == eid_int(v.Id):
        return False
    try:
        if el.Category is None:
            return False
        if eid_int(el.OwnerViewId) == eid_int(v.Id):
            return False                     # drawn in this view (dims, user annotations)
    except Exception:
        return False
    return True


def isolate(v, keep, own):
    """Hide everything in v except keep (+ v's own marker / annotations drawn in v).
    -> (number hidden, [elements still visible after a second pass])"""
    doc.Regenerate()
    back = [_eid(i) for i in keep]
    back = [i for i in back if _alive(i) and doc.GetElement(i).IsHidden(v)]
    if back:
        try:
            v.UnhideElements(_ids(back))
        except Exception:
            pass
    hide = []
    for el in FilteredElementCollector(doc, v.Id).WhereElementIsNotElementType():
        if not _to_hide(el, v, keep, own):
            continue
        try:
            if el.CanBeHidden(v):
                hide.append(el.Id)
        except Exception:
            pass
    n = 0
    if hide:
        try:
            v.HideElements(_ids(hide))
            n = len(hide)
        except Exception:
            for i in hide:
                try:
                    v.HideElements(_ids([i]))
                    n += 1
                except Exception:
                    pass
    for name in CW_HIDE_CATS:
        bic = _bic(name)
        if bic is None:
            continue
        try:
            cat = Category.GetCategory(doc, bic)
            if cat is not None and v.CanCategoryBeHidden(cat.Id):
                v.SetCategoryHidden(cat.Id, True)
        except Exception:
            pass
    doc.Regenerate()
    cams = _bic("OST_Cameras")
    stayed = [el for el in FilteredElementCollector(doc, v.Id).WhereElementIsNotElementType()
              if _to_hide(el, v, keep, own) and not (cams is not None and el.Category is not None and
                                                     eid_int(el.Category.Id) == int(cams))]
    return n, stayed


def viewer_names():
    """{name: [ElementId]} of every OST_Viewers element (section heads, callouts, crop boxes)."""
    out = {}
    for el in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Viewers).WhereElementIsNotElementType():
        out.setdefault(element_name(el), []).append(el.Id)
    return out


def view_markers(v, names):
    """{int id: ElementId} of the marker(s) of view v: its dependent OST_Viewers elements
    (Element.GetDependentElements) plus OST_Viewers elements carrying the view's name.
    The 'viewer id = view id - 1' shortcut is not used."""
    out = {}
    try:
        for i in v.GetDependentElements(ElementCategoryFilter(BuiltInCategory.OST_Viewers)):
            if eid_int(i) != eid_int(v.Id):
                out[eid_int(i)] = i
    except Exception:
        pass
    for i in names.get(v.Name, []):
        if eid_int(i) != eid_int(v.Id):
            out[eid_int(i)] = i
    return out


def hide_markers(markers):
    """markers: {int id: (ElementId, int id of the marker's own view)}. Hides them in every
    non-template plan / section / elevation / 3D view where they show. -> views touched."""
    if not markers:
        return 0
    touched = 0
    for v in FilteredElementCollector(doc).OfClass(View):
        try:
            if v.IsTemplate or v.ViewType not in MARKER_VIEW_TYPES:
                continue
            vid = eid_int(v.Id)
            ids = []
            for el in FilteredElementCollector(doc, v.Id).OfCategory(BuiltInCategory.OST_Viewers) \
                    .WhereElementIsNotElementType():
                m = markers.get(eid_int(el.Id))
                if m is not None and m[1] != vid and el.CanBeHidden(v):
                    ids.append(el.Id)
            if ids:
                v.HideElements(_ids(ids))
                touched += 1
        except Exception:
            pass
    return touched


CW_FIT_MM = 150.0       # crop margin around what is actually drawn (model mm)


def _geo_points(el):
    """Vertices of an element's solids (model coordinates), or its box corners."""
    pts = []
    try:
        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Fine
        geo = el.get_Geometry(opt)
    except Exception:
        geo = None
    stack = list(geo) if geo is not None else []
    while stack:
        g = stack.pop()
        if isinstance(g, GeometryInstance):
            try:
                stack.extend(list(g.GetInstanceGeometry()))
            except Exception:
                pass
            continue
        if isinstance(g, Solid) and g.Edges.Size > 0:
            for e in g.Edges:
                try:
                    for p in e.Tessellate():
                        pts.append((p.X, p.Y, p.Z))
                except Exception:
                    pass
    if not pts:
        bb = el.get_BoundingBox(None)
        if bb is not None:
            for x in (bb.Min.X, bb.Max.X):
                for y in (bb.Min.Y, bb.Max.Y):
                    for z in (bb.Min.Z, bb.Max.Z):
                        pts.append((x, y, z))
    return pts


def fit_crop(v, pts, wall, plan, scale):
    """Crop v tight around pts (model points of the wall that is really drawn) + CW_FIT_MM,
    working in the view's OWN crop frame (whatever way Revit oriented it). The plan stays
    symmetric about the wall line so the walls of a row stay on one line.
    wall = (point on the wall line, wall direction) as XYZ.
    -> (width mm, height mm on paper, True if the wall runs across the view) or None."""
    if not pts:
        return None
    cb = v.CropBox
    t = cb.Transform
    inv = t.Inverse
    loc = [inv.OfPoint(XYZ(p[0], p[1], p[2])) for p in pts]
    m = CW_FIT_MM * CV.MM
    x0, x1 = min(q.X for q in loc) - m, max(q.X for q in loc) + m
    y0, y1 = min(q.Y for q in loc) - m, max(q.Y for q in loc) + m
    d = inv.OfVector(wall[1])
    across = abs(d.X) >= abs(d.Y)              # wall along the view's x axis
    if plan:
        w = inv.OfPoint(wall[0])
        if across:
            half = max(abs(y0 - w.Y), abs(y1 - w.Y))
            y0, y1 = w.Y - half, w.Y + half
        else:
            half = max(abs(x0 - w.X), abs(x1 - w.X))
            x0, x1 = w.X - half, w.X + half
    if x1 - x0 < 2 * m or y1 - y0 < 2 * m:
        return None
    if not v.CropBoxActive:
        v.CropBoxActive = True
    cb.Min = XYZ(x0, y0, cb.Min.Z)
    cb.Max = XYZ(x1, y1, cb.Max.Z)
    v.CropBox = cb
    k = 304.8 / float(scale)
    return ((x1 - x0) * k, (y1 - y0) * k, across)


def fit_to_content(v, keep, box, plan):
    """Crop the view tight around the curtain wall that is really drawn (wall, panels,
    mullions) + CW_FIT_MM. The plan stays symmetric about the wall line (y = 0 of its box)
    so the plans of a row keep their walls on one line. Updates box (used for the layout)."""
    pts = []
    for i in keep:
        el = doc.GetElement(_eid(i))
        if el is not None:
            pts.extend(_geo_points(el))
    if not pts:
        return False
    lo, hi = CV.local_extent(pts, box["origin"], box["bx"], box["by"], box["bz"])
    m = CW_FIT_MM * CV.MM
    x0, x1 = lo[0] - m, hi[0] + m
    if plan:
        half = max(abs(lo[1]), abs(hi[1])) + m
        y0, y1 = -half, half
    else:
        y0, y1 = lo[1] - m, hi[1] + m
    if x1 - x0 < 2 * m or y1 - y0 < 2 * m:
        return False
    old = (box["min"], box["max"])
    box["min"] = (x0, y0, box["min"][2])
    box["max"] = (x1, y1, box["max"][2])
    if not fit_view(v, box, keep_z=True):
        box["min"], box["max"] = old
        return False
    return True


def show_annotations(ctx, v):
    """The crop is tight around the wall, so the dimension strings sit OUTSIDE it: the
    annotation crop must be off - or, where Revit keeps it on, wide enough for both strings."""
    bip = _bip("VIEWER_ANNOTATION_CROP_ACTIVE")
    if bip is not None:
        _set_param(v, bip, 0)
    room = (DIM_OFFSET_MM + DIM_GAP_MM + 12.0) * ctx.scale / 304.8      # both strings + their text
    try:
        crm = v.GetCropRegionShapeManager()
        for side in ("Top", "Bottom", "Left", "Right"):
            name = side + "AnnotationCropOffset"
            try:
                if getattr(crm, name) < room:
                    setattr(crm, name, room)
            except Exception:
                pass
    except Exception:
        pass
    try:
        p = v.get_Parameter(bip) if bip is not None else None
        if p is not None and p.AsInteger() == 1:
            ctx.rep["notes"].append(u"'{0}': annotation crop is still on (widened for the dimensions).".format(v.Name))
    except Exception:
        pass


def cw_dims(ctx, v, kind, e):
    """Width + height on the elevation, width on the plan: invisible helper lines + dimension."""
    g = e["g"]
    fr = Frame(v, ctx.scale, v.Origin)
    if kind == "plan":
        # a plan whose wall runs UP the view is shown turned on the sheet (viewport turned
        # clockwise): measure in a frame along the wall so the width dimension follows the wall
        d = XYZ(g["p1"][0] - g["p0"][0], g["p1"][1] - g["p0"][1], 0).Normalize()
        if abs(d.DotProduct(fr.u)) > abs(d.DotProduct(fr.r)):
            fr.r, fr.u = fr.u, fr.r.Negate()
            fr.ox, fr.oy = fr.o.DotProduct(fr.r), fr.o.DotProduct(fr.u)
    b = CV.wall_boxes_2d(g["p0"], g["p1"], g["zb"], g["zt"], g["thick"], _t3(v.Origin), _t3(fr.r), _t3(fr.u))
    if b is None:
        return 0
    # mullion / grid line positions (frame units): vertical lines along the wall, horizontal
    # lines (elevation only) up the wall
    xs, ys = [], []
    try:
        cg = e["wall"].CurtainGrid
        ids = list(cg.GetVGridLineIds()) + list(cg.GetUGridLineIds())
    except Exception:
        ids = []
    for i in ids:
        gl = doc.GetElement(i)
        try:
            c = gl.FullCurve
            a, z = c.GetEndPoint(0), c.GetEndPoint(1)
        except Exception:
            continue
        m = XYZ((a.X + z.X) / 2.0, (a.Y + z.Y) / 2.0, (a.Z + z.Z) / 2.0).Subtract(fr.o)
        vertical = abs((z - a).Normalize().Z) > 0.9
        if vertical:
            xs.append(m.DotProduct(fr.r))
        elif kind == "elev":
            ys.append(m.DotProduct(fr.u))
    specs = CV.curtain_dim_specs(b, xs, ys, fr.ft(DIM_OFFSET_MM), fr.ft(DIM_GAP_MM), kind == "plan")
    return chain_dims(ctx, fr, specs, e, u"cw_")


def cw_build(ctx, walls, views):
    """walls: [Wall]; views: {wall uid: {"elev": view, "plan": view}} (update). Makes / fits the
    views, hides everything but the wall, dims, hides the views' markers everywhere.
    -> entries sorted by label: dict(wall_info + g, elev, plan)."""
    rep = ctx.rep
    used = [x.Name for x in FilteredElementCollector(doc).OfClass(View)]
    mode = ctx.st.get("label_mode") or "mark"
    entries = []
    for w in walls:
        info = wall_info(w, mode)
        sub = SubTransaction(doc)
        sub.Start()
        try:
            g = wall_geom(w, ctx.st)
            if g is None:
                raise Exception(u"no length / height")
            have = views.setdefault(info["uid"], {})
            ensure_cw_views(ctx, info, g, have, used)
            sub.Commit()
            info["g"] = g
            info["elev"], info["plan"] = have["elev"], have["plan"]
            entries.append(info)
        except Exception as ex:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            rep["skipped"].append((info["label"], _err(ex)))
    doc.Regenerate()
    names = viewer_names()
    markers = {}
    for e in entries:
        for kind in ("elev", "plan"):
            for i, eid in view_markers(e[kind], names).items():
                markers[i] = (eid, eid_int(e[kind].Id))
    hidden, stayed_all = 0, []
    for e in entries:
        keep = wall_parts(e["wall"])
        for kind in ("elev", "plan"):
            v = e[kind]
            own = set(i for i, m in markers.items() if m[1] == eid_int(v.Id))
            try:
                n, stayed = isolate(v, keep, own)
                hidden += n
                stayed_all.extend((v.Name, el) for el in stayed)
            except Exception as ex:
                rep["notes"].append(u"{0}: hiding failed ({1})".format(v.Name, _err(ex)))
            try:
                pts = []
                for i in keep:
                    el = doc.GetElement(_eid(i))
                    if el is not None:
                        pts.extend(_geo_points(el))
                g = e["g"]
                wall = (XYZ(g["p0"][0], g["p0"][1], (g["zb"] + g["zt"]) / 2.0),
                        XYZ(g["p1"][0] - g["p0"][0], g["p1"][1] - g["p0"][1], 0).Normalize())
                r = fit_crop(v, pts, wall, kind == "plan", ctx.scale)
                if r is None:
                    rep["notes"].append(u"{0}: crop not tightened to the curtain wall.".format(v.Name))
                else:
                    w_mm, h_mm, across = r
                    turn = kind == "plan" and not across      # wall runs up the view: turn the viewport
                    e.setdefault("size", {})[kind] = (h_mm, w_mm) if turn else (w_mm, h_mm)
                    e.setdefault("turn", {})[kind] = turn
            except Exception as ex:
                rep["notes"].append(u"{0}: crop not tightened ({1})".format(v.Name, _err(ex)))
            if ctx.dims:
                cw_dims(ctx, v, kind, e)
            show_annotations(ctx, v)
    if stayed_all:
        sample = u", ".join(u"{0} in '{1}'".format(
            el.Category.Name if el.Category is not None else element_name(el), vn) for vn, el in stayed_all[:6])
        rep["notes"].append(u"{0} element(s) could not be hidden in the curtain-wall views: {1}{2}.".format(
            len(stayed_all), sample, u"..." if len(stayed_all) > 6 else u""))
    touched = hide_markers(markers)
    rep["notes"].append(u"{0} element(s) hidden in {1} curtain-wall view(s); their {2} marker(s) hidden in "
                        u"{3} other view(s).".format(hidden, 2 * len(entries), len(markers), touched))
    entries.sort(key=lambda e: (OL.natural_key(e["label"]), OL.natural_key(e["type_name"])))
    return entries


def no_title_type(ctx, vp):
    """A viewport type that shows no title: the chosen one if it has none, any other one
    without title, else a duplicate named 'pyShady - No Title'."""
    if ctx.nt is not None:
        return ctx.nt or None
    bip = _bip("VIEWPORT_ATTR_SHOW_LABEL")
    if bip is None:
        ctx.nt = False
        return None

    def shows(t):
        try:
            p = t.get_Parameter(bip)
            return None if p is None else p.AsInteger()
        except Exception:
            return None
    cands = []
    try:
        cands = [doc.GetElement(i) for i in vp.GetValidTypes()]
    except Exception:
        pass
    cur = doc.GetElement(vp.GetTypeId())
    for t in [ctx.vp_type] + [c for c in cands if element_name(c) == NO_TITLE] + cands + [cur]:
        if t is not None and shows(t) == 0:
            ctx.nt = t
            return t
    base = ctx.vp_type or cur
    try:
        named = [c for c in cands if c is not None and element_name(c) == NO_TITLE]
        if not named:
            named = [et for et in FilteredElementCollector(doc).OfClass(ElementType)
                     if element_name(et) == NO_TITLE and et.get_Parameter(bip) is not None]
        t = named[0] if named else base.Duplicate(NO_TITLE)
        if not _set_param(t, bip, 0):
            raise Exception(u"title parameter is read-only")
        ctx.nt = t
    except Exception as ex:
        ctx.rep["notes"].append(u"No viewport type without title could be made ({0}) - the views keep "
                                u"their titles.".format(_err(ex)))
        ctx.nt = False
    return ctx.nt or None


def _model_to_sheet(v, vp, p):
    """Model point -> sheet point through the viewport (Revit 2022+), or None."""
    try:
        tws = v.GetModelToProjectionTransforms()
        if tws is None or tws.Count < 1:
            return None
        tp = tws[0].GetModelToProjectionTransform()
        return vp.GetProjectionToSheetTransform().OfPoint(tp.OfPoint(p))
    except Exception:
        return None


def place_cw_vp(ctx, sheet, v, target, uid, turn=False, role="cw_vp"):
    """Viewport of v on the sheet with v's CROP CENTRE exactly at target (sheet XYZ).
    turn: the wall runs up the view - the viewport is turned 90 degrees so it runs across."""
    if not Viewport.CanAddViewToSheet(doc, sheet.Id, v.Id):
        ctx.rep["notes"].append(u"{0} can't be placed on sheet {1} (already on a sheet?).".format(
            v.Name, sheet.SheetNumber))
        return None
    vp = Viewport.Create(doc, sheet.Id, v.Id, target)
    nt = no_title_type(ctx, vp)
    if nt is not None and eid_int(vp.GetTypeId()) != eid_int(nt.Id):
        try:
            vp.ChangeTypeId(nt.Id)
        except Exception:
            pass
    if turn:
        try:
            vp.Rotation = ViewportRotation.Clockwise
        except Exception as ex:
            ctx.rep["notes"].append(u"{0}: viewport not turned ({1})".format(v.Name, _err(ex)))
    doc.Regenerate()
    cb = v.CropBox
    centre = cb.Transform.OfPoint(cb.Min.Add(cb.Max).Multiply(0.5))
    p = _model_to_sheet(v, vp, centre)
    if p is not None:       # else: the box centre (= crop centre without title / outside annotations) stays
        c = vp.GetBoxCenter()
        vp.SetBoxCenter(XYZ(c.X + target.X - p.X, c.Y + target.Y - p.Y, c.Z))
    stamp(vp, role, uid, ctx.set_id)
    return vp


def _cw_item(e, scale):
    """Layout sizes: the measured crops (turned plans swapped), else the planned boxes."""
    it = CV.layout_item(e["uid"], e["g"], scale)
    size = e.get("size") or {}
    if "elev" in size:
        it["ew"], it["eh"] = size["elev"]
    if "plan" in size:
        it["pw"], it["ph"] = size["plan"]
        it["pt"] = it["pb"] = it["ph"] / 2.0
    return it


def cw_flow(ctx, entries, sheets, tb_type, area, keep_tl=None):
    """Layout on the sheets: viewports at the cell centres, grid lines + labels on the sheet,
    more sheets when needed. -> (layout result, sheets in page order, new sheet numbers)"""
    rep = ctx.rep
    aw, ah = area_mm(area)
    res = OL.layout([_cw_item(e, ctx.scale) for e in entries], aw, ah, ctx.opts)
    emap = dict((e["uid"], e) for e in entries)
    _layout_notes(rep, res, emap)
    sheets = list(sheets)
    numbers = []
    if len(res["pages"]) > len(sheets):
        if tb_type is None:
            raise Exception(u"no title block for the {0} extra sheet(s) needed".format(len(res["pages"]) - len(sheets)))
        new = new_sheets(ctx, len(res["pages"]) - len(sheets), CW_NAME, len(sheets), tb_type)
        numbers = [s.SheetNumber for s in new]
        sheets += new
    for pi, page in enumerate(res["pages"]):
        sheet = sheets[pi]
        rect = area_abs(sheet, area)
        tl = (keep_tl or {}).get(eid_int(sheet.Id)) or (rect[0], rect[3])   # table where the user left it
        sfr = Frame(sheet, 1, XYZ(tl[0], tl[1], 0))
        labels = []
        for uid in page["order"]:
            e, cell = emap[uid], page["cells"][uid]
            ew, eh = (e.get("size") or {}).get("elev") or CV.crop_mm(e["g"]["elev"], ctx.scale)
            te, tp = CV.cell_targets(cell, eh)
            turn = (e.get("turn") or {})
            sub = SubTransaction(doc)
            sub.Start()
            try:
                place_cw_vp(ctx, sheet, e["elev"], sfr.pt(te), uid, turn.get("elev"))
                place_cw_vp(ctx, sheet, e["plan"], sfr.pt(tp), uid, turn.get("plan"))
                sub.Commit()
            except Exception as ex:
                if sub.HasStarted() and not sub.HasEnded():
                    sub.RollBack()
                rep["notes"].append(u"{0}: views not placed on sheet {1} ({2})".format(
                    e["label"], sheet.SheetNumber, _err(ex)))
            try:
                labels.append((make_label(ctx, sfr, e, cell, "cw_label"), cell))
            except Exception as ex:
                rep["notes"].append(u"{0}: label not made ({1})".format(e["label"], _err(ex)))
            rep["placed"] += 1
        draw_grid(ctx, sfr, page, "cw_grid")
        doc.Regenerate()
        centre_labels(sfr, labels)
    return res, sheets, numbers


def cw_info(ctx, page_i, keys):
    return {"set": ctx.set_id, "kind": "curtain", "page": page_i, "settings": ctx.st, "keys": list(keys),
            "schedule_name": CW_NAME}


def set_items(set_id):
    """[(element, role, wall uid)] stamped for the set."""
    schema = _item_schema(False)
    out = []
    if schema is None:
        return out
    for el in FilteredElementCollector(doc).WherePasses(ExtensibleStorageFilter(ITEM_GUID)):
        s = read_stamp(el, schema)
        if s is not None and s[2] == set_id:
            out.append((el, s[0], s[1]))
    return out


def _cw_ctx(st, set_id, rep):
    ctx = Ctx(st, set_id, rep)
    if ctx.dims:             # mullion string + overall string + text: keep them clear of the grid
        ctx.opts["dims"] = DIM_OFFSET_MM + DIM_GAP_MM + 8.0
    ctx.vft = _by_uid(st.get("vft"))
    if not isinstance(ctx.vft, ViewFamilyType):
        types = section_types()
        ctx.vft = types[0] if types else None
    return ctx


def run_create_cw(st):
    rep = new_report()
    area = st.get("area")
    if not area:
        return u"Pick the drawing area first."
    walls = [w for w in (_by_uid(u) for u in st.get("walls") or []) if is_curtain(w)]
    if not walls:
        return u"None of the ticked curtain walls exists any more."
    ctx = _cw_ctx(st, Guid.NewGuid().ToString(), rep)
    if ctx.vft is None:
        return u"There is no section view type in the project."
    numbers = []
    tg = TransactionGroup(doc, u"Openings Sheet - curtain walls")
    tg.Start()
    try:
        t = _tx(u"Openings Sheet - curtain walls")
        t.Start()
        ok = False
        try:
            entries = cw_build(ctx, walls, {})
            if not entries:
                raise Exception(u"no curtain-wall view could be made")
            ctx.st["walls"] = [e["uid"] for e in entries]
            sheets = []
            if st.get("sheet_mode") == "existing":
                sheets = [s for s in (_by_uid(u) for u in st.get("sheets", [])) if isinstance(s, ViewSheet)]
            tb_type = _by_uid(st.get("tb"))
            if tb_type is None and sheets:
                tb = title_block_of(sheets[0])
                tb_type = doc.GetElement(tb.GetTypeId()) if tb is not None else None
            res, sheets, numbers = cw_flow(ctx, entries, sheets, tb_type, area)
            for pi, page in enumerate(res["pages"]):
                write_cw_set(sheets[pi], cw_info(ctx, pi, page["order"]))
            rep["pages"] = len(res["pages"])
            numbers = [s.SheetNumber for s in sheets[:rep["pages"]]]
            ok = True
        finally:
            committed = _end(t, ok)
        if not committed:
            raise Exception(u"Revit did not accept the changes")
        tg.Assimilate()
    finally:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
    msg = u"{0} curtain wall(s) drawn (elevation + plan) on {1} page(s){2}.".format(
        rep["placed"], rep["pages"], u", sheets " + u", ".join(numbers) if numbers else u"")
    return _summary(msg, rep)


def update_cw_set(set_id, pages, rep):
    """Deleted walls: their views go; kept walls: crops follow the wall, hiding and marker hiding
    re-applied, dims redrawn; then the sheet table is re-laid out (viewports, grid, labels
    remade; extra pages get new sheets). The wall list itself is fixed at creation."""
    info0 = pages[0][2]
    st = dict(info0.get("settings") or {})
    area = st.get("area")
    if not area:
        rep["sets"].append(u"'{0}': no drawing area stored with the set - skipped.".format(CW_NAME))
        return
    ctx = _cw_ctx(st, set_id, rep)
    old = list(st.get("walls") or [])
    views, drop = {}, []
    for el, role, uid in set_items(set_id):
        if role in ("cw_elev", "cw_plan") and isinstance(el, View):
            views.setdefault(uid, {})[role[3:]] = el
        elif role in CW_SHEET_ROLES:
            drop.append(el.Id)
    kept, removed = CV.wall_diff(old, [u for u in old if is_curtain(_by_uid(u))])
    keep_tl = {}                                          # sheet -> current top-left of the table
    for el, role, uid in set_items(set_id):
        if role == "cw_grid":
            try:
                c = el.GeometryCurve
                k = eid_int(el.OwnerViewId)
                for p in (c.GetEndPoint(0), c.GetEndPoint(1)):
                    x, y = keep_tl.get(k, (p.X, p.Y))
                    keep_tl[k] = (min(x, p.X), max(y, p.Y))
            except Exception:
                pass
    _delete(drop)                                         # viewports, sheet grid / labels, dims
    for u in removed:
        _delete([v.Id for v in views.pop(u, {}).values()])
    doc.Regenerate()
    entries = cw_build(ctx, [_by_uid(u) for u in kept], views)
    ctx.st["walls"] = kept                                 # walls that failed now are retried next time
    sheets = [v for _p, v, _i in pages if isinstance(v, ViewSheet)]
    tb_type = _by_uid(st.get("tb"))
    if tb_type is None and sheets:
        tb = title_block_of(sheets[0])
        tb_type = doc.GetElement(tb.GetTypeId()) if tb is not None else None
    res, sheets, numbers = cw_flow(ctx, entries, sheets, tb_type, area, keep_tl)
    for pi, sheet in enumerate(sheets):
        page = res["pages"][pi] if pi < len(res["pages"]) else None
        write_cw_set(sheet, cw_info(ctx, pi, page["order"] if page else []))
    empty = [s.SheetNumber for s in sheets[len(res["pages"]):]]
    text = u"'{0}': {1} kept, {2} removed (views deleted) - {3} page(s).".format(
        CW_NAME, len(entries), len(removed), len(res["pages"]))
    if numbers:
        text += u" New sheet(s): " + u", ".join(numbers) + u"."
    if empty:
        text += u" Now empty (not deleted): sheet(s) " + u", ".join(empty) + u"."
    rep["sets"].append(text)
    rep["pages"] += len(res["pages"])


# ================================================================ door / window sections (option)

SEC_MARGIN_MM = 300.0     # wall shown each side of the wall faces (model mm)
SEC_BELOW_MM = 300.0      # crop under the door / window bottom (model mm)
SEC_ABOVE_MM = 300.0      # crop over its top (model mm)


def sec_init(ctx):
    """Section view type for the "Sections" option (the chosen one, else the first)."""
    ctx.sections = _bool(ctx.st.get("sections", False))
    if ctx.sections and ctx.vft is None:
        ctx.vft = _by_uid(ctx.st.get("sec_vft"))
        if ctx.vft is None:
            vfts = section_types()
            ctx.vft = vfts[0] if vfts else None
    return ctx.sections


def _wall_centre_shift(w):
    """How far (ft) the wall's centre plane lies from its location line, along Orientation
    (exterior). Location line: 0 wall centre, 1 core centre, 2 finish face exterior,
    3 finish face interior, 4 core face exterior, 5 core face interior."""
    try:
        key = w.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM).AsInteger()
    except Exception:
        key = 0
    width = w.Width
    d = None                              # distance of the location line from the exterior face
    if key == 2:
        d = 0.0
    elif key == 3:
        d = width
    elif key in (1, 4, 5):
        try:
            cs = w.WallType.GetCompoundStructure()
            widths = [layer.Width for layer in cs.GetLayers()]       # exterior -> interior
            ext = sum(widths[:cs.GetFirstCoreLayerIndex()])
            inn = sum(widths[:cs.GetLastCoreLayerIndex() + 1])
            d = {1: (ext + inn) / 2.0, 4: ext, 5: inn}[key]
        except Exception:
            d = None
    if d is None:
        return 0.0
    return d - width / 2.0


def opening_candidates(t):
    """Placed instances of type t (from the schedule) hosted by a basic wall; straight
    walls first, then the oldest element."""
    out = []
    for i in t.get("insts") or []:
        el = doc.GetElement(_eid(i))
        if not isinstance(el, FamilyInstance):
            continue
        try:
            host = el.Host
            if not isinstance(host, Wall) or host.WallType.Kind != WallKind.Basic:
                continue
            c = host.Location.Curve
            el.Location.Point
        except Exception:
            continue
        out.append((0 if isinstance(c, Line) else 1, i, el))
    out.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in out]


def opening_geom(inst, t):
    """CV.cut_frame through the middle of a placed door / window, or None."""
    w = inst.Host
    c = w.Location.Curve
    p = inst.Location.Point
    r = c.Project(p)
    if r is None:
        return None
    q = r.XYZPoint
    der = c.ComputeDerivatives(r.Parameter, False).BasisX
    d = XYZ(der.X, der.Y, 0)
    if d.GetLength() < 1e-9:
        return None
    d = d.Normalize()
    n = XYZ(-d.Y, d.X, 0)
    try:
        if n.DotProduct(w.Orientation) < 0:          # towards the exterior
            n = n.Negate()
    except Exception:
        pass
    centre = q.Add(n.Multiply(_wall_centre_shift(w)))
    bb = inst.get_BoundingBox(None)
    if bb is None:
        return None
    half_w = (t.get("w") or 0.0) / 2.0
    if half_w <= 0:                                   # no Width parameter: the box along the wall
        pts = [XYZ(x, y, 0) for x in (bb.Min.X, bb.Max.X) for y in (bb.Min.Y, bb.Max.Y)]
        along = [pt.DotProduct(d) for pt in pts]
        half_w = (max(along) - min(along)) / 2.0
    return CV.cut_frame((centre.X, centre.Y), (d.X, d.Y), (n.X, n.Y), bb.Min.Z, bb.Max.Z, w.Width, half_w,
                        SEC_MARGIN_MM * CV.MM, SEC_BELOW_MM * CV.MM, SEC_ABOVE_MM * CV.MM)


def sect_views_of(set_id):
    """{type uid: section view} made for the set (stamp "sect_view")."""
    schema = _item_schema(False)
    out = {}
    if schema is None:
        return out
    for v in FilteredElementCollector(doc).OfClass(ViewSection):
        s = read_stamp(v, schema)
        if s is not None and s[0] == "sect_view" and s[2] == set_id and s[1] not in out:
            out[s[1]] = v
    return out


def ensure_section(ctx, t, cf, v, used):
    """Refit an existing section to the opening, or (re)make it (same name) when it looks
    another way or its cut is no longer through the opening's middle."""
    name = None
    if v is not None:
        ok = False
        try:
            ok = fit_view(v, cf["box"])
            if ok:
                v.Scale = ctx.scale
        except Exception:
            ok = False
        if ok:
            return v
        name = v.Name
        doc.Delete(v.Id)
        if name in used:
            used.remove(name)
    if ctx.vft is None:
        raise Exception(u"no section view type in the project")
    if name is None:
        name = CV.view_name(t["label"], "sect", used)
    v = ViewSection.CreateSection(doc, ctx.vft.Id, section_box(cf["box"]))
    _prep_view(ctx, v, name)
    used.append(v.Name)
    stamp(v, "sect_view", t["uid"], ctx.set_id)
    return v


def sec_build(ctx, types, views):
    """types: the types drawn in the table; views: {type uid: existing section view}.
    One section across a placed door / window of each type, showing only it and its wall;
    the sections' markers are hidden in every other view. Views of types that are gone or
    can't be cut any more are deleted. -> {type uid: {"view", "cf", "inst"}}"""
    rep = ctx.rep
    used = [x.Name for x in FilteredElementCollector(doc).OfClass(View)]
    picks = ctx.st.get("sec_inst")
    if not isinstance(picks, dict):
        picks = ctx.st["sec_inst"] = {}
    out = {}
    for t in types:
        cands = opening_candidates(t)
        want = picks.get(t["uid"])
        cands.sort(key=lambda el: 0 if el.UniqueId == want else 1)      # keep the one used before
        if not cands:
            rep["notes"].append(u"{0}: no placed door / window in a basic wall - no section.".format(t["label"]))
            continue
        inst = cands[0]
        sub = SubTransaction(doc)
        sub.Start()
        try:
            cf = opening_geom(inst, t)
            if cf is None:
                raise Exception(u"its size / wall could not be read")
            v = ensure_section(ctx, t, cf, views.get(t["uid"]), used)
            sub.Commit()
            picks[t["uid"]] = inst.UniqueId
            out[t["uid"]] = {"view": v, "cf": cf, "inst": inst}
        except Exception as ex:
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
            rep["notes"].append(u"{0}: section not made ({1})".format(t["label"], _err(ex)))
    stale = []
    for uid, v in views.items():
        if uid in out:
            continue
        try:
            if _alive(v.Id):
                stale.append(v.Id)
        except Exception:
            pass                                  # already gone
    _delete(stale)
    for uid in [k for k in picks if k not in out]:
        del picks[uid]
    doc.Regenerate()
    names = viewer_names()
    markers = {}
    for sec in out.values():
        for i, eid in view_markers(sec["view"], names).items():
            markers[i] = (eid, eid_int(sec["view"].Id))
    stayed_n = 0
    for sec in out.values():
        v, inst = sec["view"], sec["inst"]
        keep = set([eid_int(inst.Id), eid_int(inst.Host.Id)])
        try:
            keep |= set(eid_int(i) for i in inst.GetSubComponentIds())
        except Exception:
            pass
        own = set(i for i, m in markers.items() if m[1] == eid_int(v.Id))
        try:
            _n, stayed = isolate(v, keep, own)
            stayed_n += len(stayed)
        except Exception as ex:
            rep["notes"].append(u"{0}: hiding failed ({1})".format(v.Name, _err(ex)))
    touched = hide_markers(markers)
    if out:
        rep["notes"].append(u"{0} door / window section(s): only the opening and its wall shown{1}; their markers "
                            u"hidden in {2} other view(s).".format(
                                len(out), u" ({0} element(s) could not be hidden)".format(stayed_n) if stayed_n
                                else u"", touched))
    return out


def _legend_to_sheet(fr, vp, xy_mm):
    """Point of a legend table (paper mm in the legend frame) -> sheet XYZ, or None."""
    p = _model_to_sheet(fr.view, vp, fr.pt(xy_mm))
    if p is not None:
        return p
    try:                     # fallback: the table's top-left = the viewport box's top-left
        ol = vp.GetBoxOutline()
        return XYZ(ol.MinimumPoint.X + xy_mm[0] / 304.8, ol.MaximumPoint.Y + xy_mm[1] / 304.8, 0)
    except Exception:
        return None


def drop_section_vps(secs):
    ids = set(eid_int(s["view"].Id) for s in secs.values())
    if ids:
        _delete([vp.Id for vp in FilteredElementCollector(doc).OfClass(Viewport) if eid_int(vp.ViewId) in ids])


def place_sections(ctx, frames, res, secs):
    """Each section as a viewport (no title) on its legend's sheet: the cut wall centred in the
    cell's section column, the opening bottom on the elevation base line."""
    if not secs:
        return
    doc.Regenerate()
    for pi, page in enumerate(res["pages"]):
        todo = [uid for uid in page["order"] if uid in secs and "sect_anchor" in page["cells"][uid]]
        if not todo:
            continue
        fr = frames[pi]
        vps = viewports_of(fr.view)
        if not vps:
            ctx.rep["notes"].append(u"{0} is not on a sheet - its sections are made but not placed.".format(
                fr.view.Name))
            continue
        lvp = vps[0]
        sheet = doc.GetElement(lvp.SheetId)
        for uid in todo:
            sec = secs[uid]
            a = _legend_to_sheet(fr, lvp, page["cells"][uid]["sect_anchor"])
            if a is None:
                ctx.rep["notes"].append(u"{0}: section not placed (sheet position unknown).".format(sec["view"].Name))
                continue
            sz = CV.cut_sizes(sec["cf"], ctx.scale)
            dy = (sz["sa"] - sz["sb"]) / 2.0 / 304.8          # crop centre above the opening bottom (sheet ft)
            try:
                place_cw_vp(ctx, sheet, sec["view"], XYZ(a.X, a.Y + dy, 0), uid, role="sect_vp")
            except Exception as ex:
                ctx.rep["notes"].append(u"{0}: section not placed ({1})".format(sec["view"].Name, _err(ex)))


def with_sections(items, secs, scale):
    """Layout items + the section sizes of the types that have one."""
    for it in items:
        sec = secs.get(it["key"])
        if sec is not None:
            it.update(CV.cut_sizes(sec["cf"], scale))
    return items


# ================================================================ window

class OpeningsWindow(forms.WPFWindow):

    def __init__(self, st):
        self._ready = False
        forms.WPFWindow.__init__(self, XAML_FILE)
        self.st = st
        self.action = None
        self.settings = None
        self.update_ids = []
        self.pick_tb = None
        self.pick_sheet = None

        self.schedules = opening_schedules()
        self.texts = text_types()
        self.styles = line_styles()
        self.dtypes = dim_types()
        self.tbs = tb_types()
        self.vps = viewport_types()
        self.sheets = all_sheets()
        self.sets = find_sets()
        self._count_cache = {}
        self.walls = curtain_walls()
        self.vfts = section_types()
        self._bulk = False

        def pick(cmb, items, want, default_index=0):
            cmb.ItemsSource = items
            if want in items:
                cmb.SelectedIndex = items.index(want)
            elif items:
                cmb.SelectedIndex = min(default_index, len(items) - 1)

        def opt(key, default):
            return st.get(key, config.get_option(key, default))

        pick(self.cmbSchedule, [s.Name for s in self.schedules], opt("schedule", u""))
        pick(self.cmbScale, [u"1:{0}".format(s) for s in SCALES], u"1:{0}".format(opt("scale", 50)), 2)
        self.txtLegendName.Text = opt("name_pattern", u"{schedule} {n}")
        pick(self.cmbTextType, [element_name(t) for t in self.texts], opt("text_type", u""))
        names = [element_name(g) for g in self.styles]
        want = opt("line_style", u"")
        if want not in names:
            thin = [n for n in names if u"thin" in n.lower()]
            want = thin[0] if thin else want
        pick(self.cmbLineStyle, names, want)
        pick(self.cmbDimType, [element_name(d) for d in self.dtypes], opt("dim_type", u""))
        self.chkDims.IsChecked = _bool(opt("dims", True))
        pick(self.cmbSide, [s[0] for s in SIDES], opt("side_label", u"Front"))
        (self.rbExistingSheets if opt("sheet_mode", "new") == "existing" else self.rbNewSheets).IsChecked = True
        pick(self.cmbTitleBlock, [tb_label(t) for t in self.tbs], opt("tb", u""))
        self.txtFirstNumber.Text = opt("first", u"A-101")
        self.txtSheetName.Text = opt("sheet_name", u"Openings {n}")
        pick(self.cmbVpType, [element_name(t) for t in self.vps], opt("vp_type", u""))

        # curtain walls
        (self.rbSrcCurtain if opt("source", "schedule") == "curtain" else self.rbSrcSchedule).IsChecked = True
        pick(self.cmbCwLabel, [m[1] for m in CV.LABEL_MODES], opt("cw_label", CV.LABEL_MODES[0][1]))
        pick(self.cmbLookFrom, [m[1] for m in CV.LOOK_FROM], opt("cw_look", CV.LOOK_FROM[0][1]))
        self.txtPlanDepth.Text = u"{0}".format(opt("cw_depth", u"1500"))
        pick(self.cmbSectionType, [element_name(t) for t in self.vfts], opt("cw_vft", u""))
        pick(self.cmbOpSectionType, [element_name(t) for t in self.vfts], opt("op_vft", u""))
        self.chkSections.IsChecked = _bool(opt("sections", False))
        ticked = st.get("cw_ticked")
        if ticked is None:
            try:
                ticked = json.loads(config.get_option("cw_ticked", "[]") or "[]")
            except Exception:
                ticked = []
        ticked = set(ticked)
        for d in self.walls:
            cb = CheckBox()
            cb.Content = CV.list_row(d["mark"], d["type_name"], d["level"], length_text(d["length"]))
            cb.Tag = d["uid"]
            cb.IsChecked = d["uid"] in ticked
            cb.Checked += self._on_tick
            cb.Unchecked += self._on_tick
            self.lstWalls.Items.Add(cb)
        self.txtCwSearch.Text = st.get("cw_search", u"")
        self._filter_walls()

        want_sheets = set(st.get("sheet_ids", []))
        for s in self.sheets:
            item = ListBoxItem()
            item.Content = u"{0} - {1}".format(s.SheetNumber, s.Name)
            item.Tag = eid_int(s.Id)
            self.lstSheets.Items.Add(item)
            if eid_int(s.Id) in want_sheets:
                item.IsSelected = True
        for set_id in sorted(self.sets, key=lambda k: set_label(k, self.sets[k]).lower()):
            item = ListBoxItem()
            item.Content = set_label(set_id, self.sets[set_id])
            item.Tag = set_id
            self.lstSets.Items.Add(item)

        self.cmbSchedule.SelectionChanged += self._on_input
        self.cmbTitleBlock.SelectionChanged += self._on_input
        self.cmbTextType.SelectionChanged += self._on_input
        self.chkDims.Checked += self._on_input
        self.chkDims.Unchecked += self._on_input
        self.rbNewSheets.Checked += self._on_input
        self.rbExistingSheets.Checked += self._on_input
        self.lstSheets.SelectionChanged += self._on_input
        self.lstSets.SelectionChanged += self._on_input
        self.txtFirstNumber.TextChanged += self._on_input
        self.rbSrcSchedule.Checked += self._on_input
        self.rbSrcCurtain.Checked += self._on_input
        self.txtCwSearch.TextChanged += self._on_search
        self.btnCwAll.Click += self._on_cw_all
        self.btnCwNone.Click += self._on_cw_none
        self.txtPlanDepth.TextChanged += self._on_input
        self.cmbSectionType.SelectionChanged += self._on_input
        self.chkSections.Checked += self._on_input
        self.chkSections.Unchecked += self._on_input
        self.cmbOpSectionType.SelectionChanged += self._on_input
        self.btnPickArea.Click += self._on_pick_area
        self.btnCreate.Click += self._on_create
        self.btnUpdateSel.Click += self._on_update_sel
        self.btnUpdateAll.Click += self._on_update_all
        self.btnClose.Click += self._on_close

        self._ready = True
        self._validate()
        if st.get("msg"):
            self.lblStatus.Text = st["msg"]

    # -------------------------------------------------- helpers
    def _sel(self, cmb, items):
        i = cmb.SelectedIndex
        return items[i] if 0 <= i < len(items) else None

    def _selected_sheets(self):
        ids = [item.Tag for item in self.lstSheets.Items if item.IsSelected]
        return [s for s in self.sheets if eid_int(s.Id) in ids]

    def _tb_type(self):
        """Title block type the drawing area is looked up for."""
        if self.rbExistingSheets.IsChecked:
            for s in self._selected_sheets():
                tb = title_block_of(s)
                if tb is not None:
                    return doc.GetElement(tb.GetTypeId())
        return self._sel(self.cmbTitleBlock, self.tbs)

    def _curtain(self):
        return bool(self.rbSrcCurtain.IsChecked)

    def _ticked(self):
        return [cb.Tag for cb in self.lstWalls.Items if cb.IsChecked]

    def _filter_walls(self):
        q = self.txtCwSearch.Text or u""
        for cb in self.lstWalls.Items:
            cb.Visibility = Visibility.Visible if CV.matches(q, cb.Content) else Visibility.Collapsed

    def _type_count(self, sched):
        k = eid_int(sched.Id)
        if k not in self._count_cache:
            try:
                types = schedule_types(sched)
                self._count_cache[k] = (len(types), len([t for t in types if not t["mark"]]),
                                        len([t for t in types if not (t["w"] and t["h"])]))
            except Exception:
                self._count_cache[k] = (0, 0, 0)
        return self._count_cache[k]

    def _validate(self):
        if not self._ready:
            return
        problems = []
        cw = self._curtain()
        self.pnlSchedule.Visibility = Visibility.Collapsed if cw else Visibility.Visible
        self.pnlCurtain.Visibility = Visibility.Visible if cw else Visibility.Collapsed
        self.txtLegendName.IsEnabled = not cw
        self.cmbSide.IsEnabled = not cw
        sched = self._sel(self.cmbSchedule, self.schedules)
        if cw:
            n = len(self._ticked())
            shown = len([cb for cb in self.lstWalls.Items if cb.Visibility == Visibility.Visible])
            self.lblCwCount.Text = u"{0} of {1} curtain wall(s) ticked{2}.".format(
                n, len(self.walls), u" ({0} shown)".format(shown) if shown != len(self.walls) else u"")
            if not self.walls:
                self.lblCwCount.Text = u"No curtain walls in this project."
                problems.append(u"the project has no curtain walls")
            elif not n:
                problems.append(u"tick one or more curtain walls")
            if self._sel(self.cmbSectionType, self.vfts) is None:
                problems.append(u"no section view type in the project")
            if CV.parse_mm(self.txtPlanDepth.Text, None) is None:
                problems.append(u"type a plan depth of 50 mm or more")
        elif sched is None:
            self.lblTypes.Text = u"No door or window schedule in this project."
            problems.append(u"create a door / window schedule")
        else:
            n, no_mark, no_size = self._type_count(sched)
            text = u"{0} type(s) found".format(n)
            if no_mark:
                text += u", {0} without Type Mark (sorted last, labelled with the type name)".format(no_mark)
            if no_size:
                text += u", {0} without width / height (no dimensions)".format(no_size)
            self.lblTypes.Text = text + u"."
            if not n:
                problems.append(u"the schedule shows no doors / windows")
        self.cmbOpSectionType.IsEnabled = bool(self.chkSections.IsChecked)
        if not cw and self.chkSections.IsChecked and self._sel(self.cmbOpSectionType, self.vfts) is None:
            problems.append(u"no section view type in the project (untick Sections)")
        if self._sel(self.cmbTextType, self.texts) is None:
            problems.append(u"no text type in the project")
        self.cmbDimType.IsEnabled = bool(self.chkDims.IsChecked)
        existing = bool(self.rbExistingSheets.IsChecked)
        self.pnlExisting.IsEnabled = existing
        tb = self._tb_type()
        area, on, exact = area_for(tb.UniqueId if tb is not None else None)
        if area is None:
            self.lblArea.Text = u"Drawing area: not picked yet - click 'Pick drawing area on a sheet...'."
            problems.append(u"pick the drawing area")
        else:
            w, h = area_mm(area)
            self.lblArea.Text = u"Drawing area: {0:.0f} x {1:.0f} mm{2}{3}.".format(
                w, h, u", picked on sheet " + on if on else u"",
                u"" if exact else u" (another title block - pick again if it differs)")
        if existing:
            if not self._selected_sheets():
                problems.append(u"select one or more sheets")
        elif tb is None:
            problems.append(u"choose a title block (none loaded)")
        if not (self.txtFirstNumber.Text or u"").strip() and not existing:
            problems.append(u"type the first sheet number")
        self.btnCreate.IsEnabled = not problems
        n_sel = len([i for i in self.lstSets.Items if i.IsSelected])
        self.btnUpdateSel.IsEnabled = n_sel > 0
        self.btnUpdateAll.IsEnabled = bool(self.sets)
        self.lblSets.Text = (u"No openings sheets made by this tool yet." if not self.sets else
                             u"{0} set(s). Update re-reads the schedule (or the set's curtain walls) with the "
                             u"settings used when the set was made."
                             .format(len(self.sets)))
        self.lblStatus.Text = (u"To create: " + u";  ".join(problems) + u".") if problems else \
            (u"Ready: Create makes a wall-only elevation + plan per curtain wall and lays them out on sheets."
             if cw else u"Ready: Create makes the legend(s), places them on sheets and dimensions them{0}.".format(
                 u", with a section across each opening" if self.chkSections.IsChecked else u""))

    def read(self):
        s = self.st
        sched = self._sel(self.cmbSchedule, self.schedules)
        s["schedule"] = sched.Name if sched is not None else u""
        try:
            s["scale"] = SCALES[self.cmbScale.SelectedIndex]
        except Exception:
            s["scale"] = 50
        s["name_pattern"] = self.txtLegendName.Text or u"{schedule} {n}"
        s["text_type"] = self.cmbTextType.SelectedItem or u""
        s["line_style"] = self.cmbLineStyle.SelectedItem or u""
        s["dim_type"] = self.cmbDimType.SelectedItem or u""
        s["dims"] = bool(self.chkDims.IsChecked)
        s["side_label"] = self.cmbSide.SelectedItem or u"Front"
        s["sheet_mode"] = "existing" if self.rbExistingSheets.IsChecked else "new"
        s["tb"] = self.cmbTitleBlock.SelectedItem or u""
        s["first"] = (self.txtFirstNumber.Text or u"").strip()
        s["sheet_name"] = self.txtSheetName.Text or u"Openings {n}"
        s["vp_type"] = self.cmbVpType.SelectedItem or u""
        s["sheet_ids"] = [eid_int(x.Id) for x in self._selected_sheets()]
        s["source"] = "curtain" if self._curtain() else "schedule"
        s["cw_label"] = self.cmbCwLabel.SelectedItem or CV.LABEL_MODES[0][1]
        s["cw_look"] = self.cmbLookFrom.SelectedItem or CV.LOOK_FROM[0][1]
        s["cw_depth"] = (self.txtPlanDepth.Text or u"1500").strip()
        s["cw_vft"] = self.cmbSectionType.SelectedItem or u""
        s["cw_ticked"] = self._ticked()
        s["cw_search"] = self.txtCwSearch.Text or u""
        s["sections"] = bool(self.chkSections.IsChecked)
        s["op_vft"] = self.cmbOpSectionType.SelectedItem or u""
        return s

    def save(self):
        s = self.read()
        for k in ("schedule", "scale", "name_pattern", "text_type", "line_style", "dim_type", "dims", "side_label",
                  "sheet_mode", "tb", "first", "sheet_name", "vp_type", "source", "cw_label", "cw_look", "cw_depth",
                  "cw_vft", "sections", "op_vft"):
            setattr(config, k, s[k])
        config.cw_ticked = json.dumps(s["cw_ticked"])
        script.save_config()

    def run_settings(self):
        """Settings stored with the set (element UniqueIds, not names)."""
        def uid(el):
            return el.UniqueId if el is not None else u""
        s = self.read()
        tb = self._tb_type()
        area, _on, _exact = area_for(tb.UniqueId if tb is not None else None)
        side = SIDES[max(0, self.cmbSide.SelectedIndex)][1]
        out = {
            "schedule": uid(self._sel(self.cmbSchedule, self.schedules)),
            "scale": s["scale"], "name_pattern": s["name_pattern"],
            "text_type": uid(self._sel(self.cmbTextType, self.texts)),
            "line_style": uid(self._sel(self.cmbLineStyle, self.styles)),
            "dim_type": uid(self._sel(self.cmbDimType, self.dtypes)),
            "dims": s["dims"], "side": side,
            "sheet_mode": s["sheet_mode"],
            "sheets": [x.UniqueId for x in self._selected_sheets()],
            "tb": uid(self._sel(self.cmbTitleBlock, self.tbs)) if s["sheet_mode"] == "new" else uid(tb),
            "first": s["first"] or u"A-101", "sheet_name": s["sheet_name"],
            "vp_type": uid(self._sel(self.cmbVpType, self.vps)),
            "area": list(area) if area else None,
        }
        if not self._curtain():
            out["sections"] = s["sections"]
            out["sec_vft"] = uid(self._sel(self.cmbOpSectionType, self.vfts)) if s["sections"] else u""
            return out
        out.update({
            "kind": "curtain", "walls": s["cw_ticked"],
            "label_mode": CV.LABEL_MODES[max(0, self.cmbCwLabel.SelectedIndex)][0],
            "look": CV.LOOK_FROM[max(0, self.cmbLookFrom.SelectedIndex)][0],
            "depth_mm": CV.parse_mm(self.txtPlanDepth.Text, CW_DEPTH_MM),
            "vft": uid(self._sel(self.cmbSectionType, self.vfts)),
            "sheet_name": s["sheet_name"],
        })
        return out

    # -------------------------------------------------- events
    def _on_input(self, sender, args):
        self._validate()

    def _on_tick(self, sender, args):
        if not self._bulk:
            self._validate()

    def _on_search(self, sender, args):
        self._filter_walls()
        self._validate()

    def _set_shown(self, value):
        self._bulk = True
        try:
            for cb in self.lstWalls.Items:
                if cb.Visibility == Visibility.Visible:
                    cb.IsChecked = value
        finally:
            self._bulk = False
        self._validate()

    def _on_cw_all(self, sender, args):
        self._set_shown(True)

    def _on_cw_none(self, sender, args):
        self._set_shown(False)

    def _on_pick_area(self, sender, args):
        tb = self._tb_type()
        self.pick_tb = eid_int(tb.Id) if tb is not None else None
        sheets = self._selected_sheets() if self.rbExistingSheets.IsChecked else []
        self.pick_sheet = eid_int(sheets[0].Id) if sheets else None
        self.save()
        self.action = "pick_area"
        self.Close()

    def _on_create(self, sender, args):
        self.save()
        self.settings = self.run_settings()
        self.action = "create"
        self.Close()

    def _on_update_sel(self, sender, args):
        self.save()
        self.update_ids = [i.Tag for i in self.lstSets.Items if i.IsSelected]
        self.action = "update"
        self.Close()

    def _on_update_all(self, sender, args):
        self.save()
        self.update_ids = list(self.sets.keys())
        self.action = "update"
        self.Close()

    def _on_close(self, sender, args):
        self.save()
        self.Close()


# ================================================================ main

def main():
    state = {"msg": None}
    while True:
        win = OpeningsWindow(state)
        win.show_dialog()
        state = win.st
        action = win.action
        if action is None:
            return
        try:
            if action == "pick_area":
                state["msg"] = pick_area(win.pick_tb, win.pick_sheet)
            elif action == "create":
                if win.settings.get("kind") == "curtain":
                    state["msg"] = run_create_cw(win.settings)
                else:
                    state["msg"] = run_create(win.settings)
            elif action == "update":
                state["msg"] = run_update(win.update_ids)
        except Exception:
            forms.alert(u"Openings Sheet stopped - nothing was changed by the failed step.\n\n{0}".format(
                traceback.format_exc()), title=TITLE)
            state["msg"] = u"The last step failed (details were shown)."


if __name__ == "__main__":
    main()
