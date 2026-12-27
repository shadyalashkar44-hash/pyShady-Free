# -*- coding: UTF-8 -*-
"""Host lookup for annotations, so tags can be filtered by the
parameters of the element they tag (their "host").

Supported (Revit 2024+ API):
  * Element / multi-category / material tags and keynotes (IndependentTag)
  * Room tags, Space tags, Area tags (SpatialElementTag)

Hosts in LINKED models are resolved through their RevitLinkInstance.
A tag can tag several elements (Revit 2022+ multi-reference tags); it
matches a host condition when ANY of its hosts matches.
"""

from Autodesk.Revit.DB import IndependentTag, AreaTag
from Autodesk.Revit.DB.Architecture import RoomTag
from Autodesk.Revit.DB.Mechanical import SpaceTag

from superfilter.revit_ids import eid_int, is_valid_id
from superfilter.param_utils import display_value, get_parameter, collect_parameters, _sample

NO_HOST_VALUE = u"<no host>"

HOST_TAG_TYPES = (IndependentTag, RoomTag, SpaceTag, AreaTag)


def is_host_tag(element):
    return isinstance(element, HOST_TAG_TYPES)


def any_host_tags(elements, sample_size=50):
    """True if the category holds tags whose host can be read."""
    for el in _sample(elements, sample_size):
        if is_host_tag(el):
            return True
    return False


def _resolve_link_element_id(doc, lid):
    """LinkElementId -> element (in the host model or a linked model)."""
    if lid is None:
        return None
    try:
        link_inst_id = lid.LinkInstanceId
    except Exception:
        link_inst_id = None
    if is_valid_id(link_inst_id):
        inst = doc.GetElement(link_inst_id)
        if inst is None:
            return None
        try:
            ldoc = inst.GetLinkDocument()
        except Exception:
            ldoc = None
        if ldoc is None:  # link unloaded
            return None
        try:
            return ldoc.GetElement(lid.LinkedElementId)
        except Exception:
            return None
    try:
        hid = lid.HostElementId
    except Exception:
        return None
    return doc.GetElement(hid) if is_valid_id(hid) else None


def _hosts_of(doc, tag):
    hosts = []
    if isinstance(tag, IndependentTag):
        try:
            for lid in tag.GetTaggedElementIds():
                h = _resolve_link_element_id(doc, lid)
                if h is not None:
                    hosts.append(h)
        except Exception:
            pass
    elif isinstance(tag, RoomTag):
        h = None
        try:
            h = _resolve_link_element_id(doc, tag.TaggedRoomId)
        except Exception:
            h = None
        if h is None:
            try:
                h = tag.Room
            except Exception:
                h = None
        if h is not None:
            hosts.append(h)
    elif isinstance(tag, SpaceTag):
        try:
            if tag.Space is not None:
                hosts.append(tag.Space)
        except Exception:
            pass
    elif isinstance(tag, AreaTag):
        try:
            if tag.Area is not None:
                hosts.append(tag.Area)
        except Exception:
            pass

    # the same host can be referenced twice by one multi-reference tag
    unique, seen = [], set()
    for h in hosts:
        try:
            key = (h.Document.GetHashCode(), eid_int(h.Id))
        except Exception:
            key = eid_int(h.Id)
        if key not in seen:
            seen.add(key)
            unique.append(h)
    return unique


class HostCache(object):
    """tag id -> [host elements], so each tag is resolved once."""

    def __init__(self, doc):
        self.doc = doc
        self._cache = {}

    def get(self, tag):
        key = eid_int(tag.Id)
        hosts = self._cache.get(key)
        if hosts is None:
            hosts = _hosts_of(self.doc, tag) if is_host_tag(tag) else []
            self._cache[key] = hosts
        return hosts


def host_values(doc, tag, name, host_cache, type_cache):
    """Set of display values of `name` over all hosts of one tag."""
    hosts = host_cache.get(tag)
    if not hosts:
        return set([NO_HOST_VALUE])
    return set(display_value(doc, get_parameter(h, name, type_cache)) for h in hosts)


def collect_host_parameters(tags, host_cache, type_cache, sample_size=300):
    """Parameters found on the hosts of (a sample of) the tags."""
    hosts, seen = [], set()
    for tag in _sample(tags, sample_size):
        for h in host_cache.get(tag):
            try:
                key = (h.Document.GetHashCode(), eid_int(h.Id))
            except Exception:
                key = eid_int(h.Id)
            if key not in seen:
                seen.add(key)
                hosts.append(h)
    return collect_parameters(hosts, type_cache, sample_size)


def distinct_host_values(doc, tags, name, host_cache, type_cache):
    """{value: number of tags whose host(s) have that value}."""
    counts = {}
    for tag in tags:
        for val in host_values(doc, tag, name, host_cache, type_cache):
            counts[val] = counts.get(val, 0) + 1
    return counts


def tags_matching_host(doc, tags, name, accepted, host_cache, type_cache):
    """Tags with at least one host whose value for `name` is accepted."""
    out = []
    for tag in tags:
        if host_values(doc, tag, name, host_cache, type_cache) & accepted:
            out.append(tag)
    return out
