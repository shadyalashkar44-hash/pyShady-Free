# -*- coding: UTF-8 -*-
"""Join Categories: join every element of one category with every touching
element of another (Walls + Floors, Wall finishes + Walls, Skirting + Wall
finishes...), with the cut order chosen per pair.

  * Wall finishes = basic walls up to a thickness (default 30 mm), Skirting =
    those up to a height (default 300 mm), Walls = the thicker ones.
  * Whole model or the active view, filtered by levels (both elements on a
    ticked level).
  * Already joined pairs are switched to the chosen cut order.
  * Worksharing: elements owned by someone else, or changed in the central
    model (need a sync), are skipped; the run goes on.
  * Progress with a percentage: "Stop now" ends the run and KEEPS what was
    joined; "Cancel" undoes the whole run.
"""
__title__ = "Join\nCategories"
__author__ = "Shady"

import os
import json
import traceback

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
from System.Collections.Generic import List
from System.Windows import Thickness, HorizontalAlignment, VerticalAlignment, Window, WindowStyle, \
    ResizeMode, SizeToContent, WindowStartupLocation, FontWeights, TextWrapping
from System.Windows.Controls import Button, CheckBox, ComboBox, Grid, ColumnDefinition, \
    StackPanel, TextBlock, ProgressBar, Orientation
from System.Windows.Media import BrushConverter
from System.Windows import GridLength, GridUnitType

from Autodesk.Revit.DB import (
    BoundingBoxIntersectsFilter, BuiltInCategory, BuiltInParameter, CheckoutStatus, ElementId,
    ElementIntersectsElementFilter, ElementIntersectsSolidFilter, FailureProcessingResult, FailureSeverity,
    FilteredElementCollector, GeometryInstance, IFailuresPreprocessor, JoinGeometryUtils, Level,
    ModelUpdatesStatus, Options, Outline, Solid, SolidUtils, Transaction, TransactionGroup, TransactionStatus,
    Transform, Wall, WallKind, WorksharingUtils, XYZ,
)

from pyrevit import forms, revit, script

from superfilter import join_core as JC
from superfilter.revit_ids import eid_int, eid_from_int, element_name

XAML_FILE = os.path.join(os.path.dirname(__file__), "JoinCategoriesWindow.xaml")
TITLE = "Join Categories"
NO_LEVEL_LABEL = u"<no level>"
TOUCH = 2.0 / 304.8          # 2 mm: elements this close count as touching
BATCH = 25                   # joins per transaction (Stop / Cancel are checked between batches)

doc = revit.doc
uidoc = revit.uidoc
config = script.get_config()
BRUSH = BrushConverter()


def _opt(name, default):
    try:
        return config.get_option(name, default)
    except Exception:
        return default


def do_events():
    """Let the progress window repaint and take clicks."""
    from System.Windows.Threading import Dispatcher, DispatcherFrame, DispatcherOperationCallback, DispatcherPriority
    frame = DispatcherFrame()

    def _stop(f):
        f.Continue = False
        return None
    Dispatcher.CurrentDispatcher.BeginInvoke(DispatcherPriority.Background, DispatcherOperationCallback(_stop), frame)
    Dispatcher.PushFrame(frame)


# ================================================================ elements

LEVEL_PARAMS = []
for _n in ("WALL_BASE_CONSTRAINT", "FAMILY_LEVEL_PARAM", "FAMILY_BASE_LEVEL_PARAM", "INSTANCE_REFERENCE_LEVEL_PARAM",
           "SCHEDULE_LEVEL_PARAM", "LEVEL_PARAM", "ROOF_BASE_LEVEL_PARAM", "STAIRS_BASE_LEVEL_PARAM"):
    try:
        LEVEL_PARAMS.append(getattr(BuiltInParameter, _n))
    except Exception:
        pass


def level_of(el):
    """Level id (int) of an element, or None."""
    try:
        lid = el.LevelId
        if lid is not None and eid_int(lid) > 0:
            return eid_int(lid)
    except Exception:
        pass
    for bip in LEVEL_PARAMS:
        try:
            p = el.get_Parameter(bip)
            if p is not None:
                v = p.AsElementId()
                if v is not None and eid_int(v) > 0:
                    return eid_int(v)
        except Exception:
            continue
    return None


def _collector(view_id):
    return FilteredElementCollector(doc, view_id) if view_id is not None else FilteredElementCollector(doc)


def collect_kinds(kinds, view_id, finish_ft, skirt_ft, levels):
    """{kind: [elements]} for the kinds needed, on the ticked levels."""
    out = dict((k, []) for k in kinds)
    if set(kinds) & set(JC.WALL_KINDS):
        for w in _collector(view_id).OfClass(Wall):
            try:
                if w.WallType.Kind != WallKind.Basic:
                    continue
                bb = w.get_BoundingBox(None)
                h = (bb.Max.Z - bb.Min.Z) if bb is not None else None
                k = JC.wall_kind(w.Width, h, finish_ft, skirt_ft)
            except Exception:
                continue
            if k in out and level_of(w) in levels:
                out[k].append(w)
    for label, bic in JC.CATEGORY_KINDS:
        if label not in out:
            continue
        try:
            cat = getattr(BuiltInCategory, bic)
        except Exception:
            continue
        for el in _collector(view_id).OfCategory(cat).WhereElementIsNotElementType():
            if level_of(el) in levels:
                out[label].append(el)
    return out


def _solids(el):
    opt = Options()
    out = []
    try:
        geo = el.get_Geometry(opt)
    except Exception:
        geo = None
    if geo is None:
        return out
    for g in geo:
        if isinstance(g, Solid) and g.Volume > 1e-9:
            out.append(g)
        elif isinstance(g, GeometryInstance):
            try:
                for gi in g.GetInstanceGeometry():
                    if isinstance(gi, Solid) and gi.Volume > 1e-9:
                        out.append(gi)
            except Exception:
                pass
    return out


SHIFTS = [XYZ(TOUCH, 0, 0), XYZ(-TOUCH, 0, 0), XYZ(0, TOUCH, 0), XYZ(0, -TOUCH, 0), XYZ(0, 0, TOUCH), XYZ(0, 0, -TOUCH)]


class Toucher(object):
    """Do two elements overlap or touch (faces within 2 mm)?"""

    def __init__(self):
        self._solids = {}

    def touching(self, a, b):
        try:
            if ElementIntersectsElementFilter(a).PassesFilter(b):
                return True
        except Exception:
            pass
        key = eid_int(a.Id)
        sol = self._solids.get(key)
        if sol is None:
            sol = _solids(a)
            self._solids[key] = sol
        for s in sol:
            for v in SHIFTS:
                try:
                    moved = SolidUtils.CreateTransformed(s, Transform.CreateTranslation(v))
                    if ElementIntersectsSolidFilter(moved).PassesFilter(b):
                        return True
                except Exception:
                    continue
        return False


# ================================================================ worksharing

class Ownership(object):
    """Elements that can't be edited now: owned by someone else, or changed in the central model."""

    def __init__(self):
        self.on = bool(doc.IsWorkshared)
        self._cache = {}

    def problem(self, el):
        if not self.on:
            return None
        key = eid_int(el.Id)
        if key in self._cache:
            return self._cache[key]
        why = None
        try:
            if WorksharingUtils.GetCheckoutStatus(doc, el.Id) == CheckoutStatus.OwnedByOtherUser:
                owner = u""
                try:
                    owner = WorksharingUtils.GetWorksharingTooltipInfo(doc, el.Id).Owner
                except Exception:
                    pass
                why = u"owned by {0}".format(owner or u"another user")
            else:
                st = WorksharingUtils.GetModelUpdatesStatus(doc, el.Id)
                if st in (ModelUpdatesStatus.UpdatedInCentral, ModelUpdatesStatus.DeletedInCentral):
                    why = u"changed in the central model (sync first)"
        except Exception:
            why = None
        self._cache[key] = why
        return why


class QuietFailures(IFailuresPreprocessor):
    """Warnings are dismissed; an error rolls the batch back (its pairs are then tried one by one)."""

    def PreprocessFailures(self, fa):
        error = False
        for f in list(fa.GetFailureMessages()):
            try:
                if f.GetSeverity() == FailureSeverity.Warning:
                    fa.DeleteWarning(f)
                else:
                    error = True
            except Exception:
                error = True
        return FailureProcessingResult.ProceedWithRollBack if error else FailureProcessingResult.Continue


# ================================================================ progress window

class Progress(object):
    def __init__(self):
        w = Window()
        w.Title = TITLE
        w.Width = 480
        w.SizeToContent = SizeToContent.Height
        w.ResizeMode = ResizeMode.NoResize
        w.WindowStyle = WindowStyle.ToolWindow
        w.WindowStartupLocation = WindowStartupLocation.CenterScreen
        w.ShowInTaskbar = False
        sp = StackPanel()
        sp.Margin = Thickness(14)
        self.text = TextBlock()
        self.text.Margin = Thickness(0, 0, 0, 6)
        self.pct = TextBlock()
        self.pct.FontSize = 20
        self.pct.FontWeight = FontWeights.Bold
        self.pct.Foreground = BRUSH.ConvertFromString("#04649E")
        self.bar = ProgressBar()
        self.bar.Height = 18
        self.bar.Minimum, self.bar.Maximum = 0, 100
        self.info = TextBlock()
        self.info.Margin = Thickness(0, 6, 0, 0)
        self.info.Foreground = BRUSH.ConvertFromString("#63707D")
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        row.HorizontalAlignment = HorizontalAlignment.Right
        row.Margin = Thickness(0, 10, 0, 0)
        self.btnStop = Button()
        self.btnStop.Content = u"Stop now (keep what is joined)"
        self.btnStop.Padding = Thickness(12, 4, 12, 4)
        self.btnCancel = Button()
        self.btnCancel.Content = u"Cancel (undo all)"
        self.btnCancel.Padding = Thickness(12, 4, 12, 4)
        self.btnCancel.Margin = Thickness(8, 0, 0, 0)
        row.Children.Add(self.btnStop)
        row.Children.Add(self.btnCancel)
        for c in (self.text, self.pct, self.bar, self.info, row):
            sp.Children.Add(c)
        w.Content = sp
        self.stop = False
        self.cancel = False
        self.btnStop.Click += self._on_stop
        self.btnCancel.Click += self._on_cancel
        w.Closing += self._on_closing
        self._closing_ok = False
        try:
            from System.Windows.Interop import WindowInteropHelper
            WindowInteropHelper(w).Owner = __revit__.MainWindowHandle     # noqa: F821
        except Exception:
            pass
        self.win = w
        w.Show()
        do_events()

    def _on_stop(self, s, a):
        self.stop = True
        self.btnStop.IsEnabled = self.btnCancel.IsEnabled = False
        self.info.Text = u"Stopping after the current step..."

    def _on_cancel(self, s, a):
        self.cancel = True
        self.btnStop.IsEnabled = self.btnCancel.IsEnabled = False
        self.info.Text = u"Cancelling - undoing the run..."

    def _on_closing(self, s, a):
        if not self._closing_ok:          # closing the window = Stop now
            a.Cancel = True
            self._on_stop(None, None)

    def update(self, text, done, total, info=None):
        p = JC.percent(done, total)
        self.text.Text = text
        self.pct.Text = u"{0} %".format(p)
        self.bar.Value = p
        if info is not None and not (self.stop or self.cancel):
            self.info.Text = info
        do_events()

    @property
    def halted(self):
        return self.stop or self.cancel

    def close(self):
        self._closing_ok = True
        try:
            self.win.Close()
        except Exception:
            pass


# ================================================================ the run

def find_pairs(pairs, elems, prog):
    """-> unique [(a, b, pair index)] that touch (or are already joined); None when halted."""
    toucher = Toucher()
    work = [(k, p) for k, p in enumerate(pairs)]
    total = sum(len(elems.get(p["a"], [])) for _k, p in work) or 1
    done = 0
    cands = []
    for k, p in work:
        a_list, b_list = elems.get(p["a"], []), elems.get(p["b"], [])
        if not a_list or not b_list:
            done += len(a_list)
            continue
        b_ids = List[ElementId]([b.Id for b in b_list])
        for a in a_list:
            done += 1
            if done % 20 == 0:
                prog.update(u"Finding touching elements: {0}".format(JC.order_label(p)), done, total,
                            u"{0} pair(s) found so far".format(len(cands)))
                if prog.halted:
                    return None
            bb = a.get_BoundingBox(None)
            if bb is None:
                continue
            ol = Outline(XYZ(bb.Min.X - TOUCH, bb.Min.Y - TOUCH, bb.Min.Z - TOUCH),
                         XYZ(bb.Max.X + TOUCH, bb.Max.Y + TOUCH, bb.Max.Z + TOUCH))
            try:
                hits = FilteredElementCollector(doc, b_ids).WherePasses(BoundingBoxIntersectsFilter(ol))
            except Exception:
                continue
            for b in hits:
                if eid_int(b.Id) == eid_int(a.Id):
                    continue
                try:
                    joined = JoinGeometryUtils.AreElementsJoined(doc, a, b)
                except Exception:
                    joined = False
                if joined or toucher.touching(a, b):
                    cands.append((eid_int(a.Id), eid_int(b.Id), k))
    return JC.plan_pairs(cands)


def _label(el):
    try:
        cat = el.Category.Name
    except Exception:
        cat = u""
    return u"{0} {1} (id {2})".format(cat, element_name(el), eid_int(el.Id))


def _do_pair(a, b, order, own, rep):
    """One pair inside an open transaction. Returns False if it was skipped."""
    for el in (a, b):
        why = own.problem(el)
        if why:
            rep["skipped"].append(u"{0}: {1}".format(_label(el), why))
            return False
    joined = JoinGeometryUtils.AreElementsJoined(doc, a, b)
    if not joined:
        JoinGeometryUtils.JoinGeometry(doc, a, b)
    if order != "revit":
        if JC.needs_switch(order, JoinGeometryUtils.IsCuttingElementInJoin(doc, a, b)):
            JoinGeometryUtils.SwitchJoinOrder(doc, a, b)
            if joined:
                rep["switched"] += 1
        elif joined:
            rep["ok"] += 1
    elif joined:
        rep["ok"] += 1
    if not joined:
        rep["joined"] += 1
    return True


def _run_batch(batch, pairs, own, rep, single=False):
    t = Transaction(doc, u"Join Categories")
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(QuietFailures())
    opts.SetClearAfterRollback(True)
    t.SetFailureHandlingOptions(opts)
    snapshot = dict((k, (list(v) if isinstance(v, list) else v)) for k, v in rep.items())
    t.Start()
    for ia, ib, k in batch:
        a, b = doc.GetElement(eid_from_int(ia)), doc.GetElement(eid_from_int(ib))
        if a is None or b is None:
            continue
        try:
            _do_pair(a, b, pairs[k]["order"], own, rep)
        except Exception as ex:
            rep["failed"].append(u"{0} + {1}: {2}".format(_label(a), _label(b), unicode(ex).split(u"\n")[0]))
    status = t.Commit()
    if status == TransactionStatus.Committed:
        return True
    # Revit refused the batch (e.g. an element can't be borrowed): undo its counts, retry one by one
    rep.clear()
    rep.update(snapshot)
    if single:
        a, b = doc.GetElement(eid_from_int(batch[0][0])), doc.GetElement(eid_from_int(batch[0][1]))
        rep["failed"].append(u"{0} + {1}: Revit refused the join (element not editable now - owned by "
                             u"someone else or needs a sync?)".format(_label(a), _label(b)))
        return False
    for item in batch:
        _run_batch([item], pairs, own, rep, single=True)
    return True


def run(job):
    pairs, view_id, finish_ft, skirt_ft, levels = job
    kinds = sorted(set([p["a"] for p in pairs] + [p["b"] for p in pairs]))
    rep = {"joined": 0, "switched": 0, "ok": 0, "skipped": [], "failed": []}
    prog = Progress()
    tg = TransactionGroup(doc, u"Join Categories")
    tg.Start()
    halted = None
    try:
        prog.update(u"Reading the model...", 0, 1)
        elems = collect_kinds(kinds, view_id, finish_ft, skirt_ft, levels)
        found = find_pairs(pairs, elems, prog)
        if found is None:
            halted = "cancel" if prog.cancel else "stop_search"
            found = []
        own = Ownership()
        total = len(found)
        done = 0
        for batch in JC.batches(found, BATCH):
            if prog.halted:
                halted = "cancel" if prog.cancel else "stop"
                break
            _run_batch(batch, pairs, own, rep)
            done += len(batch)
            prog.update(u"Joining: {0} of {1} pair(s)".format(done, total), done, total,
                        u"{0} joined, {1} switched, {2} skipped".format(rep["joined"], rep["switched"],
                                                                         len(rep["skipped"])))
        if prog.cancel:
            halted = "cancel"
        if halted == "cancel":
            tg.RollBack()
        else:
            tg.Assimilate()
    except Exception:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        prog.close()
        forms.alert(u"Join Categories failed - nothing was changed.\n\n{0}".format(traceback.format_exc()), title=TITLE)
        return
    prog.close()
    report(rep, halted, len(found), elems)


def report(rep, halted, n_pairs, elems):
    if halted == "cancel":
        forms.alert(u"Cancelled - nothing was changed.", title=TITLE)
        return
    if halted == "stop_search":
        forms.alert(u"Stopped while searching - nothing was joined.", title=TITLE)
        return
    head = u"Stopped - what was joined stays joined." if halted == "stop" else u"Done."
    lines = [head, u"",
             u"{0} touching pair(s) found.".format(n_pairs),
             u"{0} newly joined.".format(rep["joined"]),
             u"{0} already joined, cut order switched.".format(rep["switched"]),
             u"{0} already joined correctly.".format(rep["ok"])]
    if rep["skipped"]:
        lines.append(u"{0} skipped (worksharing).".format(len(rep["skipped"])))
    if rep["failed"]:
        lines.append(u"{0} failed.".format(len(rep["failed"])))
    lines.append(u"")
    lines.append(u"Elements looked at: " + u", ".join(u"{0} {1}".format(len(v), k) for k, v in sorted(elems.items())))
    if rep["skipped"] or rep["failed"]:
        try:
            out = script.get_output()
            out.print_md(u"### Join Categories")
            if rep["skipped"]:
                out.print_md(u"**Skipped (worksharing)**")
                for s in sorted(set(rep["skipped"])):
                    out.print_md(u"- " + s)
            if rep["failed"]:
                out.print_md(u"**Failed**")
                for s in rep["failed"]:
                    out.print_md(u"- " + s)
            lines.append(u"The skipped / failed elements are listed in the output window.")
        except Exception:
            pass
    forms.alert(u"\n".join(lines), title=TITLE)


# ================================================================ window

class JoinWindow(forms.WPFWindow):

    def __init__(self):
        forms.WPFWindow.__init__(self, XAML_FILE)
        self.job = None
        self.pairs = JC.load_pairs(_opt("pairs", u""))
        self.cmbA.ItemsSource = JC.ALL_KINDS
        self.cmbB.ItemsSource = JC.ALL_KINDS
        self.cmbA.SelectedIndex = 0
        self.cmbB.SelectedIndex = 1
        self.cmbOrder.ItemsSource = [l for _k, l in JC.ORDERS]
        self.cmbOrder.SelectedIndex = 0
        self.txtFinish.Text = u"{0:g}".format(float(_opt("finish_mm", JC.DEFAULT_FINISH_MM)))
        self.txtSkirt.Text = u"{0:g}".format(float(_opt("skirt_mm", JC.DEFAULT_SKIRT_MM)))
        (self.rbView if _opt("scope", "model") == "view" else self.rbModel).IsChecked = True
        self.levels = sorted(FilteredElementCollector(doc).OfClass(Level), key=lambda l: l.Elevation)
        self.level_labels = [l.Name for l in self.levels] + [NO_LEVEL_LABEL]
        self.lstLevels.ItemsSource = self.level_labels
        saved = _opt("levels", None)
        try:
            saved = json.loads(saved) if saved else None
        except Exception:
            saved = None
        for lab in self.level_labels:
            if saved is None or lab in saved:
                self.lstLevels.SelectedItems.Add(lab)
        self._fill_pairs()
        self.btnAdd.Click += self._on_add
        self.btnDefaults.Click += self._on_defaults
        self.btnLevelsAll.Click += lambda s, a: self.lstLevels.SelectAll()
        self.btnLevelsNone.Click += lambda s, a: self.lstLevels.UnselectAll()
        self.lstLevels.SelectionChanged += lambda s, a: self._status()
        self.txtFinish.TextChanged += lambda s, a: self._status()
        self.txtSkirt.TextChanged += lambda s, a: self._status()
        self.btnRun.Click += self._on_run
        self.btnClose.Click += lambda s, a: self.Close()
        self._status()

    # ---------------------------------------------------------------- pairs list
    def _fill_pairs(self):
        self.pnlPairs.Children.Clear()
        for i, p in enumerate(self.pairs):
            self.pnlPairs.Children.Add(self._pair_row(i, p))

    def _pair_row(self, i, p):
        g = Grid()
        g.Margin = Thickness(0, 0, 0, 6)
        for w in (GridLength(1, GridUnitType.Star), GridLength(190), GridLength(34)):
            cd = ColumnDefinition()
            cd.Width = w
            g.ColumnDefinitions.Add(cd)
        chk = CheckBox()
        chk.VerticalAlignment = VerticalAlignment.Center
        tb = TextBlock()
        tb.Text = u"{0}  +  {1}".format(p["a"], p["b"])
        tb.TextWrapping = TextWrapping.Wrap
        chk.Content = tb
        chk.IsChecked = bool(p.get("on", True))
        chk.Click += self._on_tick(i, chk)
        cmb = ComboBox()
        cmb.ItemsSource = [u"Revit decides", u"{0} cut {1}".format(p["a"], p["b"]), u"{0} cut {1}".format(p["b"], p["a"])]
        cmb.SelectedIndex = JC.ORDER_KEYS.index(p.get("order", "revit"))
        cmb.SelectionChanged += self._on_order(i, cmb)
        rm = Button()
        rm.Content = u"✕"
        rm.ToolTip = u"Remove this pair"
        rm.Margin = Thickness(6, 0, 0, 0)
        rm.Background = BRUSH.ConvertFromString("#FFFFFF")
        rm.Click += self._on_remove(i)
        Grid.SetColumn(chk, 0)
        Grid.SetColumn(cmb, 1)
        Grid.SetColumn(rm, 2)
        for c in (chk, cmb, rm):
            g.Children.Add(c)
        return g

    def _on_tick(self, i, chk):
        def h(s, a):
            self.pairs[i]["on"] = bool(chk.IsChecked)
            self._status()
        return h

    def _on_order(self, i, cmb):
        def h(s, a):
            if 0 <= cmb.SelectedIndex < len(JC.ORDER_KEYS):
                self.pairs[i]["order"] = JC.ORDER_KEYS[cmb.SelectedIndex]
        return h

    def _on_remove(self, i):
        def h(s, a):
            del self.pairs[i]
            self._fill_pairs()
            self._status()
        return h

    def _on_add(self, s, a):
        ka, kb = self.cmbA.SelectedItem, self.cmbB.SelectedItem
        if not ka or not kb:
            return
        for p in self.pairs:
            if set([p["a"], p["b"]]) == set([ka, kb]):
                self.lblStatus.Text = u"That pair is already in the list."
                return
        self.pairs.append({"a": ka, "b": kb, "order": JC.ORDER_KEYS[max(0, self.cmbOrder.SelectedIndex)], "on": True})
        self._fill_pairs()
        self._status()

    def _on_defaults(self, s, a):
        self.pairs = [dict(p) for p in JC.DEFAULT_PAIRS]
        self._fill_pairs()
        self._status()

    # ---------------------------------------------------------------- checks / run
    def _ticked_levels(self):
        out = set()
        for lab in list(self.lstLevels.SelectedItems):
            if lab == NO_LEVEL_LABEL:
                out.add(JC.NO_LEVEL)
            else:
                i = self.level_labels.index(lab)
                out.add(eid_int(self.levels[i].Id))
        return out

    def _status(self):
        problems = []
        on = [p for p in self.pairs if p.get("on")]
        if not on:
            problems.append(u"tick at least one pair")
        if JC.parse_mm(self.txtFinish.Text, None) is None or JC.parse_mm(self.txtSkirt.Text, None) is None:
            problems.append(u"thickness and height must be numbers (mm)")
        if not self.lstLevels.SelectedItems.Count:
            problems.append(u"tick at least one level")
        self.btnRun.IsEnabled = not problems
        self.lblStatus.Text = (u"To run: " + u"; ".join(problems) + u".") if problems else \
            u"Ready: {0} pair(s), {1} level(s).".format(len(on), self.lstLevels.SelectedItems.Count)

    def _on_run(self, s, a):
        fin = JC.parse_mm(self.txtFinish.Text, None)
        sk = JC.parse_mm(self.txtSkirt.Text, None)
        config.pairs = JC.dump_pairs(self.pairs)
        config.finish_mm = fin
        config.skirt_mm = sk
        config.scope = "view" if self.rbView.IsChecked else "model"
        config.levels = json.dumps(list(self.lstLevels.SelectedItems))
        script.save_config()
        view_id = doc.ActiveView.Id if self.rbView.IsChecked else None
        self.job = ([p for p in self.pairs if p.get("on")], view_id, fin * JC.MM, sk * JC.MM, self._ticked_levels())
        self.Close()


def main():
    if doc.IsFamilyDocument:
        forms.alert(u"Open a project (not a family).", title=TITLE)
        return
    w = JoinWindow()
    w.show_dialog()
    if w.job:
        run(w.job)


if __name__ == "__main__":
    main()
