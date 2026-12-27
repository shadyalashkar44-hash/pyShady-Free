# -*- coding: UTF-8 -*-
"""Find any model element or annotation in the project (or the current
view) by parameter value -- built-in, project and shared parameters --
then Select, Delete, Replace (change type) or Edit a parameter on every
match. Stack several parameter conditions; all of them must match.
Conditions can also use the parameters of the element tagged by a tag
("Host"), or of the ROOM(s) an element is in ("Room", e.g. all floors in
rooms named Bedroom; rooms of linked models included).
"""
__title__ = "Super Filter"
__author__ = "Shady"

import os
import re
import traceback

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import Visibility
from System.Windows.Media import Brushes
from System.Windows.Input import Mouse, Cursors
from Autodesk.Revit.DB import CategoryType, FilteredElementCollector

from pyrevit import forms, revit, script

from superfilter import category_utils, param_utils, actions, host_utils, room_utils
from superfilter.param_utils import TypeCache
from superfilter.host_utils import HostCache
from superfilter.room_utils import RoomCache
from superfilter.revit_ids import eid_int, element_name

logger = script.get_logger()

XAML_FILE = os.path.join(os.path.dirname(__file__), "SuperFilterWindow.xaml")
PLACEHOLDER = u"Search categories..."
TITLE = "Super Filter"

# (mode key, label shown in the Action dropdown, verb for the Run button)
ACTIONS = [
    ("select", u"Select", u"Select"),
    ("delete", u"Delete", u"Delete"),
    ("replace", u"Replace (change type)", u"Replace"),
    ("edit", u"Edit parameter value", u"Update"),
]

# first entry of the parameter list for model categories: the NAME of the room(s) the element is in
ROOM_NAME_KEY = u"\u0001room-name"
ROOM_NAME_LABEL = u"\u2605 Room name  [room the element is in]"


def guarded(fn):
    """Event handlers: an error is shown (and the window stays usable) instead of being lost."""
    def wrapper(self, sender, args):
        try:
            return fn(self, sender, args)
        except Exception:
            Mouse.OverrideCursor = None
            forms.alert(u"Super Filter hit an error:\n\n{0}".format(traceback.format_exc()), title=TITLE)
    wrapper.__name__ = fn.__name__
    return wrapper


_NUM_SPLIT = re.compile(r"(\d+(?:\.\d+)?)")


def natural_key(text):
    """Sort '300 mm' before '1200 mm' (plain text sort would not)."""
    key = []
    for i, part in enumerate(_NUM_SPLIT.split(text.lower())):
        key.append((float(part),) if i % 2 else (part,))
    return key


def value_sort_key(text):
    is_placeholder = text in (param_utils.NONE_VALUE, param_utils.EMPTY_VALUE, host_utils.NO_HOST_VALUE,
                              room_utils.NO_ROOM_VALUE)
    return (is_placeholder, natural_key(text))


class SuperFilterWindow(forms.WPFWindow):
    """Order matters here: load the XAML, THEN set initial state, THEN
    enable the event handlers. Every handler returns immediately while
    self._ready is False, so nothing runs against half-built UI."""

    def __init__(self, xaml_file):
        self._ready = False
        forms.WPFWindow.__init__(self, xaml_file)

        self.doc = revit.doc
        self.uidoc = revit.uidoc
        self.type_cache = TypeCache(self.doc)
        self.host_cache = HostCache(self.doc)
        self._host_capable = False     # selected category holds tags with hosts
        self._host_mode = False        # dropdown shows host parameters
        self.room_cache = RoomCache(self.doc)
        self._room_capable = False     # selected category is a model category
        self._room_mode = False        # dropdown shows the parameters of the element's room(s)

        self._view_only = False
        self._buckets = {}
        self._cat_label_to_id = {}

        self.selected_category = None
        self.base_elements = []
        self.conditions = []           # [{"name", "values", "display", "host"}]
        self.matched_elements = []

        self._param_label_to_name = {}
        self._value_label_to_raw = {}
        self._type_label_to_id = {}
        self._edit_label_to_name = {}

        # initial state -- set here, never in the XAML
        self.chkModelElements.IsChecked = True
        self.chkAnnotations.IsChecked = True
        self.chkNoGroups.IsChecked = False
        self.chkViewOnly.IsChecked = False
        self.chkEntireProject.IsChecked = True
        self.cmbActionMode.ItemsSource = [a[1] for a in ACTIONS]
        self.cmbActionMode.SelectedIndex = 0
        self.txtCategorySearch.Text = PLACEHOLDER
        self.txtCategorySearch.Foreground = Brushes.Gray
        self.chkHostParams.IsChecked = False
        self.chkHostParams.IsEnabled = False
        self.chkRoomParams.IsChecked = False
        self.chkRoomParams.IsEnabled = False

        self._ready = True
        self._rescan()
        self._apply_action_mode()

    # ==================================================================
    # small helpers
    # ==================================================================

    def _quiet(self, func, *args):
        """Run func with event handlers switched off (for programmatic
        changes that would otherwise fire SelectionChanged/Checked)."""
        prev = self._ready
        self._ready = False
        try:
            return func(*args)
        finally:
            self._ready = prev

    @staticmethod
    def _set_items(control, items):
        control.ItemsSource = items

    @staticmethod
    def _set_prop(control, name, value):
        setattr(control, name, value)

    @staticmethod
    def _busy(on):
        Mouse.OverrideCursor = Cursors.Wait if on else None

    def _mode(self):
        idx = self.cmbActionMode.SelectedIndex
        if idx is None or idx < 0 or idx >= len(ACTIONS):
            return ACTIONS[0]
        return ACTIONS[idx]

    # ==================================================================
    # scope: current view / entire project  (bottom-left box)
    # ==================================================================

    def OnScopeChanged(self, sender, args):
        if not self._ready:
            return
        if sender.Name == "chkViewOnly":
            view_only = bool(sender.IsChecked)
        else:
            view_only = not bool(sender.IsChecked)
        # behave like a pair of radio buttons: exactly one is always ticked
        self._quiet(self._sync_scope_boxes, view_only)
        if view_only == self._view_only:
            return
        self._view_only = view_only
        self._rescan()

    def _sync_scope_boxes(self, view_only):
        self.chkViewOnly.IsChecked = view_only
        self.chkEntireProject.IsChecked = not view_only

    def OnRefresh(self, sender, args):
        if not self._ready:
            return
        self._rescan()

    def _rescan(self):
        view = self.doc.ActiveView if self._view_only else None
        self._busy(True)
        try:
            try:
                self._buckets = category_utils.scan_elements(self.doc, view, self._no_groups())
            except Exception as ex:
                self._busy(False)
                forms.alert(
                    u"Can't list the elements of the current view ({0}).\n"
                    u"Searching the entire project instead.".format(ex),
                    title=TITLE)
                self._view_only = False
                view = None
                self._quiet(self._sync_scope_boxes, False)
                self._busy(True)
                self._buckets = category_utils.scan_elements(self.doc, None, self._no_groups())
            self.type_cache = TypeCache(self.doc)
            self.host_cache = HostCache(self.doc)
            self.room_cache = RoomCache(self.doc)
        finally:
            self._busy(False)

        total = sum(len(b["elements"]) for b in self._buckets.values())
        grp = u"\n(elements in groups left out)" if self._no_groups() else u""
        if view is not None:
            where = u"in current view"
            self.lblScanStatus.Text = u'Current view "{0}":\n{1} elements in {2} categories.'.format(
                view.Name, total, len(self._buckets)) + grp
        else:
            where = u"in entire project"
            self.lblScanStatus.Text = u"Entire project:\n{0} elements in {1} categories.".format(
                total, len(self._buckets)) + grp
        self.lblCategoryHeader.Text = u"Elements / Annotations " + where

        self._refresh_category_list(keep_selection=False)

    # ==================================================================
    # panel 1: show Model Elements / Annotations
    # ==================================================================

    def _no_groups(self):
        return bool(self.chkNoGroups.IsChecked)

    def OnGroupsChanged(self, sender, args):
        """Re-read the model with / without the members of groups."""
        if not self._ready:
            return
        self._rescan()

    def OnShowChanged(self, sender, args):
        if not self._ready:
            return
        if not self.chkModelElements.IsChecked and not self.chkAnnotations.IsChecked:
            # at least one must stay ticked -- undo the untick
            self._quiet(self._set_prop, sender, "IsChecked", True)
            return
        self._refresh_category_list(keep_selection=True)

    # ==================================================================
    # panel 2: element / annotation categories
    # ==================================================================

    def _search_text(self):
        text = self.txtCategorySearch.Text or u""
        if text == PLACEHOLDER:
            return u""
        return text.strip().lower()

    def _refresh_category_list(self, keep_selection):
        all_entries = category_utils.filter_categories(
            self._buckets,
            bool(self.chkModelElements.IsChecked),
            bool(self.chkAnnotations.IsChecked))

        search = self._search_text()
        shown = [e for e in all_entries if search in e[0].lower()] if search else all_entries

        self._cat_label_to_id = dict(shown)
        labels = [e[0] for e in shown]
        self._quiet(self._set_items, self.lstCategories, labels)

        if not labels:
            self.lblCategoryHint.Text = (
                u"No category matches the search." if search else
                u"Nothing here. Tick Model Elements / Annotations, or switch to entire project.")
        else:
            self.lblCategoryHint.Text = u"{0} categories. Click one to use it.".format(len(labels))

        current = eid_int(self.selected_category.Id) if self.selected_category is not None else None
        still_available = current is not None and any(cid == current for _, cid in all_entries)

        if keep_selection and still_available:
            # re-highlight it if the search still shows it; conditions stay as they are
            for label, cid in shown:
                if cid == current:
                    self._quiet(self._set_prop, self.lstCategories, "SelectedItem", label)
                    break
        else:
            self._start_over()

    def OnCategorySearchGotFocus(self, sender, args):
        if not self._ready:
            return
        if self.txtCategorySearch.Text == PLACEHOLDER:
            self._quiet(self._set_prop, self.txtCategorySearch, "Text", u"")
        self.txtCategorySearch.Foreground = Brushes.Black

    def OnCategorySearchLostFocus(self, sender, args):
        if not self._ready:
            return
        if not self.txtCategorySearch.Text:
            self._quiet(self._set_prop, self.txtCategorySearch, "Text", PLACEHOLDER)
            self.txtCategorySearch.Foreground = Brushes.Gray

    def OnCategorySearchChanged(self, sender, args):
        if not self._ready:
            return
        self._refresh_category_list(keep_selection=True)

    @guarded
    def OnCategorySelected(self, sender, args):
        if not self._ready:
            return
        label = self.lstCategories.SelectedItem
        if label is None:
            return
        cid = self._cat_label_to_id.get(label)
        bucket = self._buckets.get(cid)
        if bucket is None:
            return
        if self.selected_category is not None and eid_int(self.selected_category.Id) == cid:
            return
        self.selected_category = bucket["category"]
        self.base_elements = list(bucket["elements"])
        self.conditions = []
        self._set_host_capable(host_utils.any_host_tags(self.base_elements))
        self._set_room_capable(self._is_model(bucket["category"]))
        self._matches_changed()

    def _start_over(self):
        self.selected_category = None
        self.base_elements = []
        self.conditions = []
        self._set_host_capable(False)
        self._set_room_capable(False)
        self._matches_changed()

    # ==================================================================
    # host element parameters (tags -> the element they tag)
    # ==================================================================

    def _set_host_capable(self, capable):
        """Enable the host checkbox only for tag categories; a new
        category always starts on the tag's own parameters."""
        self._host_capable = bool(capable)
        self._host_mode = False
        self._quiet(self._set_prop, self.chkHostParams, "IsChecked", False)
        self.chkHostParams.IsEnabled = self._host_capable
        self._update_param_header()

    def _update_param_header(self):
        if self._host_mode:
            self.lblParamHeader.Text = u"Parameters of the tagged host element(s)"
        elif self._room_mode:
            self.lblParamHeader.Text = u"Room parameters (of the rooms they are in)"
        else:
            self.lblParamHeader.Text = u"Parameters of selected element(s)"

    @guarded
    def OnHostModeChanged(self, sender, args):
        if not self._ready:
            return
        self._host_mode = bool(self.chkHostParams.IsChecked) and self._host_capable
        if self._host_mode and self._room_mode:          # one or the other
            self._room_mode = False
            self._quiet(self._set_prop, self.chkRoomParams, "IsChecked", False)
        self._update_param_header()
        self._busy(True)
        try:
            self._refresh_parameter_list()
        finally:
            self._busy(False)
        self._update_buttons()

    # ==================================================================
    # room parameters (the room(s) each element is in)
    # ==================================================================

    @staticmethod
    def _is_model(cat):
        try:
            return cat.CategoryType == CategoryType.Model
        except Exception:
            return False

    def _set_room_capable(self, capable):
        """Room parameters for model categories; a new category starts on its own parameters."""
        self._room_capable = bool(capable)
        self._room_mode = False
        self._quiet(self._set_prop, self.chkRoomParams, "IsChecked", False)
        self.chkRoomParams.IsEnabled = self._room_capable
        self._update_param_header()

    @guarded
    def OnRoomModeChanged(self, sender, args):
        if not self._ready:
            return
        self._room_mode = bool(self.chkRoomParams.IsChecked) and self._room_capable
        if bool(self.chkRoomParams.IsChecked) and not self._room_capable:
            self._quiet(self._set_prop, self.chkRoomParams, "IsChecked", False)
        if self._room_mode and self._host_mode:          # one or the other
            self._host_mode = False
            self._quiet(self._set_prop, self.chkHostParams, "IsChecked", False)
        self._update_param_header()
        self._busy(True)
        try:
            self._refresh_parameter_list()
        finally:
            self._busy(False)
        if self._room_mode:
            self._pick_room_name()
        self._update_buttons()

    @staticmethod
    def _room_param(name):
        return u"Name" if name == ROOM_NAME_KEY else name

    def _pick_room_name(self):
        """Room mode starts on the room NAME: its values (one line per name, all rooms with that name
        together) are listed straight away - tick one or more, then Add condition."""
        for label, name in self._param_label_to_name.items():
            if name == u"Name":
                self.cmbParameters.SelectedItem = label      # fires OnParameterSelected -> lists the names
                return

    # ==================================================================
    # matching (the heart of it)
    # ==================================================================

    def _recompute_matches(self):
        matched = list(self.base_elements)
        for c in self.conditions:
            if c.get("host"):
                matched = host_utils.tags_matching_host(
                    self.doc, matched, c["name"], c["values"], self.host_cache, self.type_cache)
            elif c.get("room"):
                matched = room_utils.elements_matching_room(
                    self.doc, matched, c["name"], c["values"], self.room_cache, self.type_cache)
            else:
                matched = param_utils.elements_matching(
                    self.doc, matched, c["name"], c["values"], self.type_cache)
        self.matched_elements = matched

    def _matches_changed(self):
        """One place that refreshes everything that depends on the matches."""
        self._busy(True)
        try:
            self._recompute_matches()
            self._quiet(self._set_items, self.lstConditions, [c["display"] for c in self.conditions])
            self._refresh_parameter_list()
            self._update_match_label()
            self._refresh_action_inputs()
        finally:
            self._busy(False)
        self._update_buttons()

    def _update_match_label(self):
        if self.selected_category is None:
            self.lblMatchCount.Text = u"Pick an element / annotation category to begin."
            return
        n, total = len(self.matched_elements), len(self.base_elements)
        name = self.selected_category.Name
        if not self.conditions:
            self.lblMatchCount.Text = u"{0}: all {1} element(s) match (no conditions yet).".format(name, total)
        elif n == 0:
            self.lblMatchCount.Text = u"{0}: nothing matches all {1} condition(s). Remove one to widen the search.".format(
                name, len(self.conditions))
        else:
            self.lblMatchCount.Text = u"{0}: {1} of {2} element(s) match all {3} condition(s).".format(
                name, n, total, len(self.conditions))

    # ==================================================================
    # panel 3: parameters, values, conditions
    # ==================================================================

    def _refresh_parameter_list(self):
        params = []
        if self.matched_elements:
            if self._host_mode:
                params = host_utils.collect_host_parameters(
                    self.matched_elements, self.host_cache, self.type_cache)
            elif self._room_mode:
                params = room_utils.collect_room_parameters(
                    self.matched_elements, self.room_cache, self.type_cache)
            else:
                params = param_utils.collect_parameters(self.matched_elements, self.type_cache)
                if self._room_capable:      # quick way to filter by room name, without the tick box
                    params.insert(0, {"display": ROOM_NAME_LABEL, "name": ROOM_NAME_KEY})
        self._param_label_to_name = dict((p["display"], p["name"]) for p in params)
        labels = [p["display"] for p in params]
        self._quiet(self._set_items, self.cmbParameters, labels)
        self._quiet(self._set_prop, self.cmbParameters, "SelectedIndex", -1)
        self.cmbParameters.IsEnabled = bool(labels)

        if self.selected_category is None:
            hint = u"Pick an element / annotation category in the middle panel."
        elif not self.matched_elements:
            hint = u"No elements match the current conditions. Remove a condition to widen the search."
        elif self._host_mode and not labels:
            hint = u"None of these tags has a host that can be read (host deleted, or its link is unloaded)."
        elif self._room_mode and not labels:
            hint = (u"None of these elements is in a room (rooms of this model or of loaded links). "
                    u"Rooms must be placed and bounded.")
        elif self.conditions:
            hint = u"Pick another parameter above to narrow the matches further, or go to the Action below."
        else:
            hint = u"Pick a parameter above to list the values it has in the model."
        self._clear_values(hint)

    def _clear_values(self, hint):
        self._value_label_to_raw = {}
        self._quiet(self._set_items, self.lstValues, [])
        self.lstValues.Visibility = Visibility.Collapsed
        self.lblValuesHint.Text = hint
        self.lblValuesHint.Visibility = Visibility.Visible
        self.lblValuesCount.Text = u""

    def _current_param_name(self):
        label = self.cmbParameters.SelectedItem
        return self._param_label_to_name.get(label) if label is not None else None

    @guarded
    def OnParameterSelected(self, sender, args):
        if not self._ready:
            return
        name = self._current_param_name()
        if not name:
            return
        self._busy(True)
        try:
            if self._host_mode:
                counts = host_utils.distinct_host_values(
                    self.doc, self.matched_elements, name, self.host_cache, self.type_cache)
            elif self._room_mode or name == ROOM_NAME_KEY:
                counts = room_utils.distinct_room_values(
                    self.doc, self.matched_elements, self._room_param(name), self.room_cache, self.type_cache)
            else:
                counts = param_utils.distinct_values(self.doc, self.matched_elements, name, self.type_cache)
        finally:
            self._busy(False)

        self._value_label_to_raw = {}
        labels = []
        for value in sorted(counts.keys(), key=value_sort_key):
            label = u"{0}     ({1})".format(value, counts[value])
            self._value_label_to_raw[label] = value
            labels.append(label)

        self._quiet(self._set_items, self.lstValues, labels)
        self.lblValuesHint.Visibility = Visibility.Collapsed
        self.lstValues.Visibility = Visibility.Visible
        self.lblValuesCount.Text = u"{0} different value(s)".format(len(labels))
        self._update_buttons()

    def OnValuesSelectionChanged(self, sender, args):
        if not self._ready:
            return
        n = self.lstValues.SelectedItems.Count
        total = len(self._value_label_to_raw)
        self.lblValuesCount.Text = (
            u"{0} of {1} value(s) ticked".format(n, total) if n else
            u"{0} different value(s)".format(total))
        self._update_buttons()

    def OnValuesAll(self, sender, args):
        if not self._ready:
            return
        self.lstValues.SelectAll()

    def OnValuesNone(self, sender, args):
        if not self._ready:
            return
        self.lstValues.UnselectAll()

    @guarded
    def OnAddCondition(self, sender, args):
        if not self._ready:
            return
        name = self._current_param_name()
        accepted = set()
        for label in list(self.lstValues.SelectedItems):
            raw = self._value_label_to_raw.get(label)
            if raw is not None:
                accepted.add(raw)
        if not name or not accepted:
            return

        values = sorted(accepted, key=value_sort_key)
        shown = u"  or  ".join(values[:4])
        if len(values) > 4:
            shown += u"  (+{0} more)".format(len(values) - 4)
        host = self._host_mode
        room = (self._room_mode or name == ROOM_NAME_KEY) and not host
        name = self._room_param(name)
        prefix = u"Host \u203a " if host else (u"Room \u203a " if room else u"")
        display = u"{0}{1}  is  {2}".format(prefix, name, shown)

        self.conditions.append({"name": name, "values": accepted, "display": display, "host": host, "room": room})
        self._matches_changed()

    def OnRemoveCondition(self, sender, args):
        if not self._ready:
            return
        idx = self.lstConditions.SelectedIndex
        if idx is None or idx < 0 or idx >= len(self.conditions):
            forms.alert(u"Click a condition in the list first.", title=TITLE)
            return
        del self.conditions[idx]
        self._matches_changed()

    def OnClearConditions(self, sender, args):
        if not self._ready or not self.conditions:
            return
        self.conditions = []
        self._matches_changed()

    # ==================================================================
    # bottom bar: action
    # ==================================================================

    def OnActionModeChanged(self, sender, args):
        if not self._ready:
            return
        self._apply_action_mode()

    def _apply_action_mode(self):
        key = self._mode()[0]
        self.panelChangeType.Visibility = Visibility.Visible if key == "replace" else Visibility.Collapsed
        self.panelEditParam.Visibility = Visibility.Visible if key == "edit" else Visibility.Collapsed
        self.lblActionHint.Visibility = Visibility.Visible if key in ("select", "delete") else Visibility.Collapsed
        if key == "select":
            self.lblActionHint.Text = u"Selects every match in Revit and closes this window."
        elif key == "delete":
            self.lblActionHint.Text = u"Deletes every match (you'll be asked to confirm). One Ctrl+Z undoes it."
        self._refresh_action_inputs()
        self._update_buttons()

    def _refresh_action_inputs(self):
        key = self._mode()[0]
        if key == "replace":
            self._populate_target_types()
        elif key == "edit":
            self._populate_edit_params()

    def _populate_target_types(self):
        previous = self.cmbTargetType.SelectedItem
        found = {}
        # Types Revit itself allows each element to switch to (same as the
        # Properties palette type selector), from a sample of the matches.
        for el in self.matched_elements[:200]:
            try:
                for tid in el.GetValidTypes():
                    found[eid_int(tid)] = tid
            except Exception:
                pass
        if not found and self.selected_category is not None and self.matched_elements:
            for t in FilteredElementCollector(self.doc).OfCategoryId(
                    self.selected_category.Id).WhereElementIsElementType():
                found[eid_int(t.Id)] = t.Id

        items = []
        for tid in found.values():
            t = self.doc.GetElement(tid)
            if t is None:
                continue
            try:
                fam = t.FamilyName
            except Exception:
                fam = u""
            name = element_name(t)
            if not name:
                continue
            items.append((u"{0} : {1}".format(fam, name) if fam else name, tid))
        items.sort(key=lambda p: natural_key(p[0]))

        self._type_label_to_id = dict(items)
        labels = [i[0] for i in items]
        self._quiet(self._set_items, self.cmbTargetType, labels)
        if previous in self._type_label_to_id:
            self._quiet(self._set_prop, self.cmbTargetType, "SelectedItem", previous)

    def _populate_edit_params(self):
        previous = self.cmbEditParam.SelectedItem
        params = []
        if self.matched_elements:
            params = param_utils.writable_parameters(self.matched_elements, self.type_cache, sample_size=100)
        self._edit_label_to_name = dict((p["display"], p["name"]) for p in params)
        labels = [p["display"] for p in params]
        self._quiet(self._set_items, self.cmbEditParam, labels)
        if previous in self._edit_label_to_name:
            self._quiet(self._set_prop, self.cmbEditParam, "SelectedItem", previous)
        self._update_edit_hint()

    def OnEditParamChanged(self, sender, args):
        if not self._ready:
            return
        self._update_edit_hint()
        self._update_buttons()

    def _update_edit_hint(self):
        label = self.cmbEditParam.SelectedItem
        name = self._edit_label_to_name.get(label) if label is not None else None
        if not name:
            self.lblEditHint.Text = (
                u"Pick a text, number or Yes/No parameter. Type parameters change the whole type."
                if self.matched_elements else u"")
            return
        counts = param_utils.distinct_values(self.doc, self.matched_elements[:500], name, self.type_cache)
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:4]
        now = u", ".join(u"{0} ({1})".format(v, c) for v, c in top)
        if len(counts) > 4:
            now += u", ..."
        self.lblEditHint.Text = u"Now: {0}.   Type the value as Revit shows it, e.g. 1200 or 1200 mm, Yes / No.".format(now)

    def OnActionInputChanged(self, sender, args):
        if not self._ready:
            return
        self._update_buttons()

    def _update_buttons(self):
        has_values = self.lstValues.Visibility == Visibility.Visible and len(self._value_label_to_raw) > 0
        self.btnValuesAll.IsEnabled = has_values
        self.btnValuesNone.IsEnabled = has_values
        self.btnAddCondition.IsEnabled = bool(
            self._current_param_name()) and has_values and self.lstValues.SelectedItems.Count > 0
        self.btnRemoveCondition.IsEnabled = bool(self.conditions)
        self.btnClearConditions.IsEnabled = bool(self.conditions)

        key, _label, verb = self._mode()
        n = len(self.matched_elements)
        ready = n > 0
        if key == "replace":
            ready = ready and self.cmbTargetType.SelectedItem is not None
        elif key == "edit":
            ready = ready and self.cmbEditParam.SelectedItem is not None and bool(self.txtEditValue.Text)
        self.btnRun.IsEnabled = ready
        self.btnRun.Content = u"{0} {1}".format(verb, n) if n else u"Run Action"

    # ==================================================================
    # run
    # ==================================================================

    def OnRunAction(self, sender, args):
        if not self._ready or not self.matched_elements:
            return
        key = self._mode()[0]
        elements = list(self.matched_elements)
        n = len(elements)
        what = self.selected_category.Name if self.selected_category is not None else u"element"

        if key == "select":
            actions.select_elements(self.uidoc, elements)
            self.Close()
            return

        if key == "delete":
            if not forms.alert(
                    u"Delete {0} {1} element(s)?\n\nRevit will also delete anything that depends on "
                    u"them (e.g. hosted doors, tags). One Ctrl+Z undoes the whole delete.".format(n, what),
                    title=TITLE + u" - confirm delete", yes=True, no=True):
                return
            self._busy(True)
            try:
                result = actions.delete_elements(self.doc, elements)
            finally:
                self._busy(False)
            self._report(result, u"deleted")
            self.Close()
            return

        if key == "replace":
            label = self.cmbTargetType.SelectedItem
            type_id = self._type_label_to_id.get(label)
            if type_id is None:
                return
            if not forms.alert(
                    u"Replace {0} {1} element(s) with type:\n\n{2}".format(n, what, label),
                    title=TITLE + u" - confirm replace", yes=True, no=True):
                return
            self._busy(True)
            try:
                result = actions.change_type(self.doc, elements, type_id)
            finally:
                self._busy(False)
            self._report(result, u"replaced")
            self.Close()
            return

        if key == "edit":
            label = self.cmbEditParam.SelectedItem
            name = self._edit_label_to_name.get(label)
            value = self.txtEditValue.Text
            if not name or not value:
                return
            if not forms.alert(
                    u"Set '{0}' to '{1}' on {2} {3} element(s)?".format(name, value, n, what),
                    title=TITLE + u" - confirm edit", yes=True, no=True):
                return
            self._busy(True)
            try:
                result = actions.edit_parameter(self.doc, elements, name, value)
            finally:
                self._busy(False)
            self._report(result, u"updated")
            self.Close()
            return

    def _report(self, result, verb):
        ok_n = len(result.get("ok", []))
        failed = result.get("failed", [])
        msg = u"{0} element(s) {1}.".format(ok_n, verb)
        if failed:
            msg += u"\n\n{0} could not be {1}:".format(len(failed), verb)
            for eid, reason in failed[:12]:
                if eid is None:
                    msg += u"\n  - {0} (nothing was changed)".format(reason)
                else:
                    msg += u"\n  - id {0}: {1}".format(eid, reason)
            if len(failed) > 12:
                msg += u"\n  ... and {0} more.".format(len(failed) - 12)
        forms.alert(msg, title=TITLE + u" - result")

    def OnCancel(self, sender, args):
        self.Close()


if __name__ == "__main__":
    SuperFilterWindow(XAML_FILE).show_dialog()
