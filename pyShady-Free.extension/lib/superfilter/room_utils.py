# -*- coding: UTF-8 -*-
"""Rooms an element is in, so Super Filter can filter by ROOM parameters
(e.g. all floors in rooms named "Bedroom").

Rules (decided with the user, 2026-10-07):
  * An element counts for EVERY room it is mostly in: a room counts when at
    least half of a group of sample points lies in it.
      - floors: points on the top face(s), just above it
      - ceilings: points on the bottom face(s), just below it (lower if the
        room's height stops under the ceiling)
      - walls: one group of points on EACH side, so a wall between two rooms
        counts for both
      - doors / windows: their From Room and To Room (+ one point each side
        for rooms in linked models)
      - other family instances: their location point
      - anything else: a grid over its bounding box, near its bottom
  * Rooms come from this model AND loaded linked models.
"""

from Autodesk.Revit.DB import (
    Ceiling, FamilyInstance, Floor, FilteredElementCollector, HostObjectUtils, LocationCurve, LocationPoint,
    RevitLinkInstance, UV, Wall, XYZ,
)

from superfilter.revit_ids import eid_int
from superfilter.param_utils import display_value, get_parameter, collect_parameters, _sample

NO_ROOM_VALUE = u"<no room>"
MOSTLY = 0.5          # share of a group's points that must be in a room
ABOVE = 0.3           # ft above a floor / below a ceiling / above an element's base
GRID = 4              # sample grid per face / bounding box (GRID x GRID)
CEILING_DROPS = (2.0, 4.0, 6.0, 8.0, 10.0)   # ft: retry lower when no room is found under a ceiling


def _key(room):
    try:
        return (room.Document.GetHashCode(), eid_int(room.Id))
    except Exception:
        return (0, eid_int(room.Id))


def _face_points(face, dz):
    out = []
    try:
        bb = face.GetBoundingBox()
    except Exception:
        return out
    u0, v0, u1, v1 = bb.Min.U, bb.Min.V, bb.Max.U, bb.Max.V
    for i in range(GRID):
        for j in range(GRID):
            uv = UV(u0 + (u1 - u0) * (i + 0.5) / GRID, v0 + (v1 - v0) * (j + 0.5) / GRID)
            try:
                if not face.IsInside(uv):
                    continue
                p = face.Evaluate(uv)
                out.append(XYZ(p.X, p.Y, p.Z + dz))
            except Exception:
                continue
    return out


def _faces(doc, el, top):
    pts = []
    try:
        refs = HostObjectUtils.GetTopFaces(el) if top else HostObjectUtils.GetBottomFaces(el)
    except Exception:
        refs = []
    for r in refs:
        try:
            face = el.GetGeometryObjectFromReference(r)
        except Exception:
            face = None
        if face is not None:
            pts += _face_points(face, ABOVE if top else -ABOVE)
    return pts


def _bbox_points(el):
    try:
        bb = el.get_BoundingBox(None)
    except Exception:
        bb = None
    if bb is None:
        return []
    h = bb.Max.Z - bb.Min.Z
    z = bb.Min.Z + (ABOVE if h > 2 * ABOVE else h / 2.0)
    n = GRID if (bb.Max.X - bb.Min.X) > 1.0 or (bb.Max.Y - bb.Min.Y) > 1.0 else 1
    out = []
    for i in range(n):
        for j in range(n):
            out.append(XYZ(bb.Min.X + (bb.Max.X - bb.Min.X) * (i + 0.5) / n,
                           bb.Min.Y + (bb.Max.Y - bb.Min.Y) * (j + 0.5) / n, z))
    return out


def _wall_groups(el):
    try:
        c = el.Location.Curve
        w = el.Width
        bb = el.get_BoundingBox(None)
        z = bb.Min.Z + 0.5
    except Exception:
        return [_bbox_points(el)]
    off = w / 2.0 + 0.15
    left, right = [], []
    for k in range(5):
        t = 0.1 + 0.2 * k
        try:
            p = c.Evaluate(t, True)
            d = c.ComputeDerivatives(t, True).BasisX.Normalize()
        except Exception:
            continue
        n = XYZ(-d.Y, d.X, 0)
        left.append(XYZ(p.X + n.X * off, p.Y + n.Y * off, z))
        right.append(XYZ(p.X - n.X * off, p.Y - n.Y * off, z))
    return [g for g in (left, right) if g]


def _door_groups(el):
    try:
        p = el.Location.Point
        f = el.FacingOrientation
    except Exception:
        return []
    z = p.Z + 0.5
    return [[XYZ(p.X + f.X, p.Y + f.Y, z)], [XYZ(p.X - f.X, p.Y - f.Y, z)]]


def _is_room(obj):
    """A real room (IronPython can hand back an 'indexer' object instead)."""
    try:
        return obj is not None and obj.Id is not None and obj.Document is not None and \
            obj.GetType().Name == "Room"
    except Exception:
        return False


def _last_phase(doc):
    try:
        phases = doc.Phases
        return phases[phases.Size - 1] if phases.Size else None
    except Exception:
        return None


def _instance_room(el, attr):
    """FamilyInstance.FromRoom / ToRoom / Room. In IronPython these come back as an INDEXER
    (Room[Phase]) because the API also has the phase overload - read them for the last phase,
    which is what the plain property returns."""
    try:
        v = getattr(el, attr)
    except Exception:
        return None
    if _is_room(v):
        return v
    phase = _last_phase(el.Document)
    if phase is None:
        return None
    try:
        v = v[phase]
    except Exception:
        try:
            v = getattr(el, "get_" + attr)(phase)
        except Exception:
            return None
    return v if _is_room(v) else None


class RoomCache(object):
    """element id -> [rooms it is in], each element resolved once."""

    def __init__(self, doc):
        self.doc = doc
        self._cache = {}
        self._links = None

    def _link_docs(self):
        if self._links is None:
            self._links = []
            for inst in FilteredElementCollector(self.doc).OfClass(RevitLinkInstance):
                try:
                    ld = inst.GetLinkDocument()
                    if ld is None:
                        continue
                    self._links.append((ld, inst.GetTotalTransform().Inverse))
                except Exception:
                    continue
        return self._links

    def rooms_at(self, p, host=True):
        out = []
        if host:
            try:
                r = self.doc.GetRoomAtPoint(p)
                if r is not None:
                    out.append(r)
            except Exception:
                pass
        for ld, inv in self._link_docs():
            try:
                r = ld.GetRoomAtPoint(inv.OfPoint(p))
                if r is not None:
                    out.append(r)
            except Exception:
                continue
        return out

    def _mostly(self, group, host=True):
        """Rooms holding at least half of the group's points."""
        hits, rooms = {}, {}
        for p in group:
            for r in self.rooms_at(p, host):
                k = _key(r)
                hits[k] = hits.get(k, 0) + 1
                rooms[k] = r
        need = MOSTLY * len(group)
        return [rooms[k] for k, n in hits.items() if n >= need - 1e-9]

    def _resolve(self, el):
        found = []
        if isinstance(el, FamilyInstance):
            direct = []
            for attr in ("FromRoom", "ToRoom", "Room"):
                r = _instance_room(el, attr)
                if r is not None:
                    direct.append(r)
            if direct:
                found += direct
                for g in _door_groups(el):            # rooms in linked models
                    found += self._mostly(g, host=False)
                return found
            try:
                lp = el.Location
                if isinstance(lp, LocationPoint):
                    p = lp.Point
                    return self.rooms_at(XYZ(p.X, p.Y, p.Z + ABOVE))
            except Exception:
                pass
            groups = [_bbox_points(el)]
        elif isinstance(el, Wall) and isinstance(el.Location, LocationCurve):
            groups = _wall_groups(el)
        elif isinstance(el, Floor):
            groups = [_faces(self.doc, el, True) or _bbox_points(el)]
        elif isinstance(el, Ceiling):
            pts = _faces(self.doc, el, False) or _bbox_points(el)
            rooms = self._mostly(pts) if pts else []
            for drop in CEILING_DROPS:            # the room's height may stop under the ceiling
                if rooms or not pts:
                    break
                rooms = self._mostly([XYZ(p.X, p.Y, p.Z - drop) for p in pts])
            return rooms
        else:
            groups = [_bbox_points(el)]
        for g in groups:
            if g:
                found += self._mostly(g)
        return found

    def get(self, el):
        key = eid_int(el.Id)
        rooms = self._cache.get(key)
        if rooms is None:
            try:
                raw = self._resolve(el)
            except Exception:
                raw = []
            rooms, seen = [], set()
            for r in raw:
                if not _is_room(r):
                    continue
                k = _key(r)
                if k not in seen:
                    seen.add(k)
                    rooms.append(r)
            self._cache[key] = rooms
        return rooms


def room_values(doc, el, name, room_cache, type_cache):
    """Set of display values of `name` over all rooms the element is in."""
    rooms = room_cache.get(el)
    if not rooms:
        return set([NO_ROOM_VALUE])
    return set(display_value(doc, get_parameter(r, name, type_cache)) for r in rooms)


def collect_room_parameters(elements, room_cache, type_cache, sample_size=150):
    rooms, seen = [], set()
    for el in _sample(elements, sample_size):
        for r in room_cache.get(el):
            k = _key(r)
            if k not in seen:
                seen.add(k)
                rooms.append(r)
    return collect_parameters(rooms, type_cache, sample_size)


def distinct_room_values(doc, elements, name, room_cache, type_cache):
    """{value: number of elements in a room with that value}."""
    counts = {}
    for el in elements:
        for val in room_values(doc, el, name, room_cache, type_cache):
            counts[val] = counts.get(val, 0) + 1
    return counts


def elements_matching_room(doc, elements, name, accepted, room_cache, type_cache):
    """Elements in at least one room whose value for `name` is accepted."""
    return [el for el in elements if room_values(doc, el, name, room_cache, type_cache) & accepted]
