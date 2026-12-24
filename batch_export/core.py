# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""Export engine. No GUI import here: everything works under freecadcmd.

The source documents are never modified nor saved. What has to be remembered lives in
`<document>.export.json`, next to the `.FCStd`.
"""

import json
import math
import os
import re
import unicodedata

import FreeCAD as App
import Part

CONFIG_VERSION = 1
CONFIG_SUFFIX = ".export.json"
CONFIG_DEFAULTS = {
    "version": CONFIG_VERSION,
    "output_dir": "fabrication",
    "dxf_subdir": "laser",
    "step_subdir": "impression",
    "subfolder_levels": 0,  # assembly levels turned into subfolders, 0 to MAX_SUBFOLDER_LEVELS
    "common_subdir": "Commun",  # with subfolder_levels: parts that live in another document
    "plates_also_step": False,
    "max_laser_thickness": None,  # mm; None: no limit
    "sort_by": "name",  # order of the list: name, group, kind or thickness
    "sort_descending": False,
    "items": [],
}
MAX_SUBFOLDER_LEVELS = 2
FORMATS = ("dxf", "step", "stl", "3mf")

PLATE_VOLUME_TOLERANCE = 0.05  # relative; lets chamfers and countersinks through
LINEAR_TOLERANCE = 0.01  # mm
AREA_TOLERANCE = 1e-4  # relative
NORMAL_TOLERANCE = 1e-6  # on 1 - cos(angle)
# How far a face may drift and still be the same face after its part was edited (hole added,
# outline adjusted). It must also stay in the same plane, and be the only candidate.
EDITED_AREA_TOLERANCE = 0.25  # relative
EDITED_CENTER_TOLERANCE = 0.10  # relative to the square root of the area

OK = "ok"
REMATCHED = "face re-matched"
TOO_THICK = "too thick"
ERROR = "error"


class ExportError(Exception):
    """A problem to report on one item, or on the configuration."""


class Result:
    """Outcome of one item."""

    def __init__(self, item, status, message="", files=()):
        self.item = item
        self.status = status
        self.message = message
        self.files = list(files)

    def __str__(self):
        return f"{self.status}: {self.message}" if self.message else self.status


# --- Configuration ----------------------------------------------------------------------------


def item_name(item):
    return item.get("name") or item.get("label", "")


def natural_key(text):
    """Sort key putting "Coin 2" before "Coin 10", case ignored."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
            for part in re.split(r"(\d+)", text) if part]


SORT_FIELDS = {
    "name": lambda item: 0,
    "kind": lambda item: item["kind"],
    "thickness": lambda item: (item["kind"] != "dxf" or item.get("thickness") is None,
                               item.get("thickness") or 0),
}


def sort_items(config, doc=None):
    """Put the items in the order the list asks for, the name breaking ties.

    `doc` is needed to sort by group, which comes from the tree.
    """
    if config.get("sort_by") == "group" and doc is not None:
        def key(item):
            return natural_key(item_group(doc, config, item))
    else:
        key = SORT_FIELDS.get(config.get("sort_by"), SORT_FIELDS["name"])
    config["items"].sort(key=lambda item: (key(item), natural_key(item_name(item))),
                         reverse=bool(config.get("sort_descending")))


def config_path(doc_path):
    if not doc_path:
        raise ExportError("Save the document first: its export list is stored next to it")
    return os.path.splitext(os.path.abspath(doc_path))[0] + CONFIG_SUFFIX


def new_config():
    return json.loads(json.dumps(CONFIG_DEFAULTS))


def load_config(doc_path):
    """Read the sidecar file, or return an empty configuration when there is none."""
    path = config_path(doc_path)
    config = new_config()
    if not os.path.exists(path):
        return config
    try:
        with open(path, encoding="utf-8") as stream:
            stored = json.load(stream)
    except ValueError as error:
        raise ExportError(f"{path} is not valid JSON: {error}") from error
    if not isinstance(stored, dict) or not isinstance(stored.get("items", []), list):
        raise ExportError(f"{path} is not an export configuration")
    if stored.get("version", CONFIG_VERSION) != CONFIG_VERSION:
        raise ExportError(f"{path} has unsupported version {stored['version']}")
    config.update(stored)
    limit = config["max_laser_thickness"]
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                              or limit <= 0):
        raise ExportError(f"{path}: \"max_laser_thickness\" must be a number of mm, or null")
    levels = config["subfolder_levels"]
    if isinstance(levels, bool) or levels not in range(MAX_SUBFOLDER_LEVELS + 1):
        raise ExportError(f"{path}: \"subfolder_levels\" must be 0 to {MAX_SUBFOLDER_LEVELS}")
    for item in config["items"]:
        if not isinstance(item, dict) or "object" not in item:
            raise ExportError(f"{path}: every item needs an \"object\"")
        if item.get("kind") not in ("dxf", "step"):
            raise ExportError(f"{path}: item {item['object']} needs a kind, \"dxf\" or \"step\"")
        if not isinstance(item.get("group", ""), str):
            raise ExportError(f"{path}: the group of item {item['object']} must be a text")
    return config


def save_config(doc_path, config):
    path = config_path(doc_path)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(config, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    os.replace(temporary, path)
    return path


def item_key(item):
    return (item.get("file", ""), item["object"])


def item_formats(item):
    formats = item.get("formats") or [item["kind"]]
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        raise ExportError(f"unknown format {', '.join(unknown)}")
    if item["kind"] == "step" and "dxf" in formats:
        raise ExportError("a DXF needs an item of kind \"dxf\", with a face")
    return formats


def set_step_of_plate(item, enabled):
    """Choose whether a plate also gets the STEP of its full 3D shape."""
    formats = [f for f in (item.get("formats") or ["dxf"]) if f != "step"]
    if enabled:
        formats.append("step")
    if formats == ["dxf"]:
        item.pop("formats", None)
    else:
        item["formats"] = formats


def set_kind(item, kind):
    """Turn an item into a laser part ("dxf") or a STEP-only part ("step").

    The face of a laser part is kept when it becomes STEP only, so that turning it back gives
    the same outline; a part that never had a face gets the largest flat one.
    """
    if kind not in ("dxf", "step"):
        raise ExportError(f"unknown kind {kind}")
    if item["kind"] == kind:
        return
    item["kind"] = kind
    if kind == "step":
        item["formats"] = ["step"]
    else:
        item.setdefault("face", "auto")
        item.pop("formats", None)


# --- Documents and shapes ---------------------------------------------------------------------


def _same_file(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class DocumentPool:
    """Opens documents on demand; closes, on exit, those that were not already open."""

    def __init__(self):
        self._before = set()
        self._active = None

    def __enter__(self):
        self._before = set(App.listDocuments())
        self._active = App.ActiveDocument.Name if App.ActiveDocument else None
        return self

    def __exit__(self, *_):
        for name in set(App.listDocuments()) - self._before:
            # Closing one document may take the ones it alone was linking to with it.
            if name in App.listDocuments():
                App.closeDocument(name)
        if self._active in App.listDocuments():
            App.setActiveDocument(self._active)

    @staticmethod
    def open(path):
        for doc in App.listDocuments().values():
            # A document loaded only to serve a link may hold just the objects linked to.
            if doc.FileName and _same_file(doc.FileName, path) and not _is_partial(doc):
                return doc
        if not os.path.exists(path):
            raise ExportError(f"file not found: {path}")
        return App.openDocument(path, True)


def _is_partial(doc):
    return bool(getattr(doc, "Partial", False))


def item_file(doc, item):
    """Absolute path of the document holding the item."""
    if not item.get("file"):
        return doc.FileName
    return os.path.normpath(os.path.join(os.path.dirname(doc.FileName), item["file"]))


def relative_file(doc, other):
    """Value of an item's `file` for a part living in the document `other`."""
    if other == doc:
        return None
    if not other.FileName:
        raise ExportError(f"document {other.Label} was never saved")
    try:
        path = os.path.relpath(other.FileName, os.path.dirname(os.path.abspath(doc.FileName)))
    except ValueError:  # another Windows drive
        path = other.FileName
    return path.replace(os.sep, "/")


def resolve_item(doc, item, pool):
    """Find the object of an item, opening the document it lives in if needed."""
    source = pool.open(item_file(doc, item)) if item.get("file") else doc
    obj = source.getObject(item["object"])
    if obj is None:
        raise ExportError(f"object {item['object']} not found in {source.Label}")
    return obj


def own_shape(obj):
    """Shape of an object in its own frame: its placement in the assembly is taken out."""
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        raise ExportError(f"{obj.Label} has no shape")
    shape = shape.copy()
    shape.Placement = obj.Placement.inverse().multiply(shape.Placement)
    return shape


# --- Faces ------------------------------------------------------------------------------------


def is_flat(face):
    return face.findPlane() is not None


def face_normal(face):
    u0, u1, v0, v1 = face.ParameterRange
    return face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)


def face_hint(face):
    normal, center = face_normal(face), face.CenterOfMass
    return {
        # Adding 0.0 turns -0.0 into 0.0
        "normal": [round(c, 9) + 0.0 for c in normal],
        "area": round(face.Area, 4),
        "center": [round(c, 4) + 0.0 for c in center],
    }


def _same_direction(face, hint):
    return face_normal(face).dot(App.Vector(*hint["normal"])) > 1 - NORMAL_TOLERANCE


def _matches(face, hint):
    return (
        abs(face.Area - hint["area"]) <= max(AREA_TOLERANCE * hint["area"], 1e-3)
        and (face.CenterOfMass - App.Vector(*hint["center"])).Length <= LINEAR_TOLERANCE
        and _same_direction(face, hint)
    )


def _matches_edited(face, hint):
    shift = face.CenterOfMass - App.Vector(*hint["center"])
    return (
        _same_direction(face, hint)
        and abs(shift.dot(App.Vector(*hint["normal"]))) <= LINEAR_TOLERANCE
        and abs(face.Area - hint["area"]) <= EDITED_AREA_TOLERANCE * hint["area"]
        and shift.Length <= EDITED_CENTER_TOLERANCE * math.sqrt(hint["area"])
    )


def largest_flat_face(shape):
    """Name of the largest flat face. Between equal faces, the first one, so it is stable."""
    best, best_area = None, 0.0
    for index, face in enumerate(shape.Faces, 1):
        if face.Area > best_area * (1 + 1e-6) and is_flat(face):
            best, best_area = f"Face{index}", face.Area
    if best is None:
        raise ExportError("no flat face")
    return best


def get_face(shape, name):
    match = re.fullmatch(r"Face([1-9]\d*)", name or "")
    index = int(match.group(1)) if match else 0
    return shape.Faces[index - 1] if 0 < index <= len(shape.Faces) else None


def find_face(shape, name, hint=None):
    """Return (face name, face, re-matched): by name, then by hint, or the largest for "auto"."""
    if name == "auto":
        name = largest_flat_face(shape)
        return name, get_face(shape, name), False

    face = get_face(shape, name)
    if hint is None:
        if face is None:
            raise ExportError(f"{name} does not exist; pick the face again")
    elif face is None or not (is_flat(face) and _matches(face, hint)):
        flat = [(f"Face{i}", f) for i, f in enumerate(shape.Faces, 1) if is_flat(f)]
        for matches in (_matches, _matches_edited):
            found = [(n, f) for n, f in flat if matches(f, hint)]
            if len(found) == 1:
                return found[0][0], found[0][1], True
            if found:
                break
        raise ExportError(f"{name} changed and no single face matches it; pick the face again")
    if not is_flat(face):
        raise ExportError(f"{name} is not flat")
    return name, face, False


def _lay_flat(face):
    """Rotation bringing the face normal onto +Z."""
    return App.Placement(App.Vector(), App.Rotation(face_normal(face), App.Vector(0, 0, 1)))


def _rotated(shape, placement):
    shape = shape.copy()
    shape.Placement = placement.multiply(shape.Placement)
    return shape


def _bounds(shape):
    return shape.optimalBoundingBox(False, False)


def flatten_face(face):
    """Copy of the face seen from outside the part, at z = 0, bounding-box corner at the origin."""
    flat = _rotated(face, _lay_flat(face))
    box = _bounds(flat)
    flat.translate(App.Vector(-box.XMin, -box.YMin, -box.ZMin))
    return flat


def measure_thickness(shape, face):
    """Extent of the part along the face normal."""
    return round(_bounds(_rotated(shape, _lay_flat(face))).ZLength, 3)


# --- Writers ----------------------------------------------------------------------------------


class _ScratchObject:
    """A temporary hidden document holding one shape, for exporters that only take objects."""

    def __init__(self, shape, label):
        self._shape, self._label = shape, label

    def __enter__(self):
        self._active = App.ActiveDocument.Name if App.ActiveDocument else None
        self._doc = App.newDocument("BatchExportScratch", hidden=True, temp=True)
        obj = self._doc.addObject("Part::Feature", "Export")
        obj.Label = self._label
        obj.Shape = self._shape
        return obj

    def __exit__(self, *_):
        App.closeDocument(self._doc.Name)
        if self._active in App.listDocuments():
            App.setActiveDocument(self._active)


def _written(path):
    # The FreeCAD writers mostly report a failure by logging it.
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise ExportError(f"nothing was written to {path}")


def _remove_previous(path):
    if os.path.exists(path):
        os.remove(path)


def export_dxf(flat_face, path):
    import Import

    _remove_previous(path)
    if hasattr(Import, "writeDXFShape"):
        Import.writeDXFShape([flat_face], path)
    else:
        import importDXF

        with _ScratchObject(flat_face, "Face") as obj:
            importDXF.export([obj], path)
    _written(path)


def export_step(shape, label, path):
    import Import

    _remove_previous(path)
    with _ScratchObject(shape, label) as obj:
        Import.export([obj], path)
    _written(path)


def export_mesh(shape, label, path):
    """STL or 3MF, after the extension of the path."""
    import Mesh

    _remove_previous(path)
    with _ScratchObject(shape, label) as obj:
        Mesh.export([obj], path)
    _written(path)


# --- Building the list ------------------------------------------------------------------------


def too_thick(thickness, limit):
    """True if a plate of this thickness cannot be laser cut, `limit` (mm) being None or > 0."""
    return limit is not None and thickness is not None and thickness > limit + LINEAR_TOLERANCE


def classify(shape, max_thickness=None):
    """Return ("dxf", face name) for a flat plate, ("step", None) for anything else.

    A plate thicker than `max_thickness` (mm) is not laser cut: it is a STEP too.
    """
    if len(shape.Solids) == 1:
        try:
            name = largest_flat_face(shape)
        except ExportError:
            return "step", None
        face = get_face(shape, name)
        thickness = measure_thickness(shape, face)
        volume = face.Area * thickness
        if (volume > 0 and abs(shape.Volume - volume) <= PLATE_VOLUME_TOLERANCE * volume
                and not too_thick(thickness, max_thickness)):
            return "dxf", name
    return "step", None


def make_item(doc, obj, face_name=None, kind=None, plates_also_step=False, max_thickness=None):
    """New item for an object: DXF of the given face, or classified when nothing is given.

    A face given explicitly is kept even when the part is thicker than `max_thickness`.
    """
    shape = own_shape(obj)
    if not shape.Solids:
        raise ExportError(f"{obj.Label} is not a solid")
    if face_name:
        kind = "dxf"
    elif kind is None:
        kind, face_name = classify(shape, max_thickness)
    item = {}
    file = relative_file(doc, obj.Document)
    if file:
        item["file"] = file
    item.update(object=obj.Name, label=obj.Label, kind=kind)
    if kind == "dxf":
        set_face(item, shape, face_name or "auto")
        set_step_of_plate(item, plates_also_step)
    else:
        item["formats"] = ["step"]
    item.update(quantity=1, enabled=True)
    return item


def set_face(item, shape, name):
    """Store a face, with what is needed to recognise it later."""
    _, face, _ = find_face(shape, name)
    item["face"] = name
    if name == "auto":
        item.pop("face_hint", None)
    else:
        item["face_hint"] = face_hint(face)
    item["thickness"] = measure_thickness(shape, face)


def resolve_selection(root, subname):
    """Return (part, face name or None) for a selection path such as "Part.Body.Pad.Face3".

    The path is followed through assemblies and links, down to the body that owns the element.
    """
    chain = [obj.getLinkedObject(True) for obj in root.getSubObjectList(subname)] or [root]
    part = next((obj for obj in chain if obj.isDerivedFrom("PartDesign::Body")), None)
    if part is None:
        for obj in reversed(chain):
            shape = getattr(obj, "Shape", None)
            if shape is not None and shape.Solids and not obj.isDerivedFrom("App::Part"):
                part = obj
                break
    if part is None:
        raise ExportError(f"{chain[-1].Label} is not a body: select a body or one of its faces")

    element = subname.rsplit(".", 1)[-1]
    if not element.startswith("Face"):
        return part, None
    if chain[-1] != part and not chain[-1].isDerivedFrom("App::Part"):
        # Picked on a feature of the body, whose faces are not numbered as those of the body
        face = get_face(chain[-1].Shape, element)
        if face is not None:
            hint = face_hint(face)
            for index, candidate in enumerate(own_shape(part).Faces, 1):
                if is_flat(candidate) and _matches(candidate, hint):
                    return part, f"Face{index}"
        raise ExportError(f"{element} of {chain[-1].Label} is not a flat face of {part.Label}")
    return part, element


def item_is(doc, item, obj):
    """True if the item stands for this object."""
    if item["object"] != obj.Name:
        return False
    if not item.get("file"):
        return obj.Document == doc
    return bool(obj.Document.FileName) and _same_file(item_file(doc, item), obj.Document.FileName)


def retarget(doc, config, item, part, face=None):
    """Point an item at another part (a part rebuilt, or moved to another document).

    What the user chose is kept: on, quantity, own name and group, laser or STEP and extra formats. The face
    is the one given, else the old item's laser part gets the largest flat face.
    """
    others = [i for i in config["items"] if i is not item and item_is(doc, i, part)]
    if others:
        raise ExportError(f"{part.Label} is already in the list")
    if face or item["kind"] == "dxf":
        new = make_item(doc, part, face or "auto", plates_also_step="step" in item_formats(item))
    else:
        new = make_item(doc, part, kind="step")
        new["formats"] = item_formats(item)
    for key in ("quantity", "enabled", "name", "group"):
        if key in item:
            new[key] = item[key]
    if new["kind"] == "dxf" and item["kind"] == "dxf" and item.get("formats"):
        new["formats"] = item["formats"]
    item.clear()
    item.update(new)
    return item


def add_item(config, item):
    """Add an item, or point the one already listed for this part at the new face or kind."""
    for old in config["items"]:
        if item_key(old) == item_key(item):
            if old["kind"] != item["kind"]:
                for key in ("face", "face_hint", "thickness", "formats"):
                    old.pop(key, None)
                old.update({k: v for k, v in item.items() if k not in ("quantity", "enabled")})
            else:
                for key in ("label", "face", "face_hint", "thickness"):
                    if key in item:
                        old[key] = item[key]
            return old
    config["items"].append(item)
    return item


def _linked_documents(doc):
    """The document, then every document it links to, directly or not."""
    found = [doc]
    for current in found:
        for obj in current.Objects:
            if obj.isDerivedFrom("App::Link") and obj.LinkedObject is not None:
                other = obj.LinkedObject.Document
                if other not in found:
                    found.append(other)
    return found


def build_config(doc, config=None, linked=False):
    """Add every body that is not listed yet. Return (config, added items, skipped messages)."""
    config = config or new_config()
    known = {item_key(item) for item in config["items"]}
    added, skipped = [], []
    with DocumentPool() as pool:
        for source in _linked_documents(doc) if linked else [doc]:
            if source != doc:
                source = pool.open(source.FileName)
            for obj in source.Objects:
                if not obj.isDerivedFrom("PartDesign::Body"):
                    continue
                key = (relative_file(doc, source) or "", obj.Name)
                if key in known:
                    continue
                try:
                    item = make_item(doc, obj, plates_also_step=config["plates_also_step"],
                                     max_thickness=config["max_laser_thickness"])
                except ExportError as error:
                    skipped.append(f"{obj.Name} ({obj.Label}): {error}")
                    continue
                known.add(key)
                added.append(item)
    config["items"].extend(added)
    sort_items(config, doc)
    return config, added, skipped


# --- Export -----------------------------------------------------------------------------------


def clean_name(label):
    """File name out of a label: plain ASCII, no space nor reserved character."""
    text = label.replace("œ", "oe").replace("Œ", "OE").replace("ø", "o").replace("Ø", "D")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9._+-]+", "_", text)
    return re.sub(r"_+", "_", text).strip("._") or "part"


def output_dir(doc, config):
    return os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(doc.FileName)), config["output_dir"])
    )


def files_to_clean(doc, config):
    """Exported files a clean would delete: every .dxf, .step, .stl and .3mf found, at any depth,
    in the laser and printing subfolders of the output folder. Nothing else is touched.

    Refused when the output folder is the document's folder or one above it, where a clean
    would reach files that are not exports.
    """
    root = output_dir(doc, config)
    home = os.path.dirname(os.path.abspath(doc.FileName))
    norm = os.path.normcase
    if norm(home) == norm(root) or norm(home).startswith(norm(root).rstrip(os.sep) + os.sep) \
            or os.path.dirname(root) == root:
        raise ExportError(f"Will not clean {root}: it holds the document. "
                          "Choose an output folder of its own")
    found = []
    folders = {os.path.normpath(os.path.join(root, config[k])) for k in ("dxf_subdir", "step_subdir")}
    for folder in sorted(folders):
        for current, _, names in os.walk(folder):
            found += [os.path.join(current, name) for name in sorted(names)
                      if os.path.splitext(name)[1].lower().lstrip(".") in FORMATS]
    return found


def clean_output(doc, config):
    """Delete the files given by files_to_clean, then the folders left empty. Return the files."""
    files = files_to_clean(doc, config)
    for path in files:
        os.remove(path)
    root = output_dir(doc, config)
    for folder in {os.path.dirname(path) for path in files}:
        while os.path.normcase(folder) != os.path.normcase(root) and os.path.isdir(folder) \
                and not os.listdir(folder):
            os.rmdir(folder)
            folder = os.path.dirname(folder)
    return files


def _containers(obj):
    """What holds the object in its own document, outermost first: assemblies, parts, groups."""
    found = []
    while True:
        obj = obj.getParentGroup() or obj.getParentGeoFeatureGroup()
        if obj is None or obj in found:
            return found[::-1]
        found.append(obj)


def auto_group(doc, config, item):
    """Subfolder given by the assembly tree, such as "Roof/Mast"; empty when there is none.

    The top assembly holds everything, so it does not count as a level.
    """
    levels = config["subfolder_levels"]
    if not levels:
        return ""
    if item.get("file"):
        return clean_name(config["common_subdir"])
    obj = doc.getObject(item["object"])
    chain = _containers(obj) if obj else []
    if chain and chain[0].isDerivedFrom("Assembly::AssemblyObject"):
        chain = chain[1:]
    return "/".join(clean_name(container.Label) for container in chain[:levels])


def item_group(doc, config, item):
    """Subfolder of the item's files: the group chosen by the user, else the one of the tree."""
    return item.get("group") or auto_group(doc, config, item)


def group_path(group):
    """Relative folder of a group. Each level is cleaned, so it cannot leave the output folder."""
    return os.path.join("", *(clean_name(p) for p in re.split(r"[/\\]", group) if p.strip()))


def base_name(item):
    """Path of the item's files inside their subfolder, without extension."""
    name = clean_name(item.get("name") or item.get("label") or item["object"])
    if item["kind"] == "dxf":
        name += f"_ep{round(item['thickness'], 2):g}"
    return name


class _Prepared:
    """One item resolved and measured, before anything is written."""

    def __init__(self, item, shape, flat, rematched):
        self.item, self.shape, self.flat, self.rematched = item, shape, flat, rematched
        self.formats = item_formats(item)
        self.base = base_name(item)


def _prepare(doc, item, pool):
    obj = resolve_item(doc, item, pool)
    shape = own_shape(obj)
    item_formats(item)  # reject a bad item before updating it
    flat, message = None, ""
    if item["kind"] == "dxf":
        old = item.get("face", "auto")
        name, face, rematched = find_face(shape, old, item.get("face_hint"))
        if rematched:
            message = f"{old} -> {name}" if name != old else f"{name} was edited"
        set_face(item, shape, "auto" if old == "auto" else name)
        flat = flatten_face(face)
    item["label"] = obj.Label
    return _Prepared(item, shape, flat, message)


def _write(prepared, folder):
    files = []
    os.makedirs(folder, exist_ok=True)
    for extension in prepared.formats:
        path = os.path.join(folder, f"{prepared.base}.{extension}")
        if extension == "dxf":
            export_dxf(prepared.flat, path)
        elif extension == "step":
            export_step(prepared.shape, prepared.item["label"], path)
        else:
            export_mesh(prepared.shape, prepared.item["label"], path)
        files.append(path)
    return files


def _attempt(function, *arguments):
    """Return (value, error message): one failing item must not stop the others."""
    try:
        return function(*arguments), None
    except ExportError as error:
        return None, str(error)
    except Exception as error:  # OCC and the FreeCAD writers raise many types
        return None, f"{type(error).__name__}: {error}"


def export_all(doc, config, items=None, progress=None, clean=False):
    """Export the enabled items, or exactly `items` when given. Return one Result per item.

    `clean`: delete the old exported files first (see files_to_clean); only with every item,
    since exporting a few rows must not take away the files of the others.

    Labels, thicknesses and re-matched faces are refreshed in `config`; the caller saves it.
    `progress(done, total)` is called after each item is written.
    """
    if not doc.FileName:
        raise ExportError("Save the document first")
    if clean and items is not None:
        raise ExportError("A clean goes only with an export of the whole list")
    if items is None:
        items = [item for item in config["items"] if item.get("enabled", True)]
    root = output_dir(doc, config)
    if clean:
        clean_output(doc, config)
    results = {}

    with DocumentPool() as pool:
        ready = []
        # Every enabled item takes part in the naming, so that exporting only a few rows gives
        # the same file names as exporting everything.
        wanted = {id(item) for item in items}
        others = [i for i in config["items"] if i.get("enabled", True) and id(i) not in wanted]
        names = {}
        for item in list(items) + others:
            exported = id(item) in wanted
            target = item if exported else dict(item)
            prepared, error = _attempt(_prepare, doc, target, pool)
            if prepared is not None:
                key = (item["kind"], prepared.base.lower())
                names.setdefault(key, []).append(prepared)
                if exported:
                    ready.append(prepared)
            elif exported:
                results[id(item)] = Result(item, ERROR, error)

        for same_name in names.values():
            if len(same_name) > 1:
                for prepared in same_name:
                    prepared.base += "-" + _unique_suffix(prepared.item, same_name)

        for done, prepared in enumerate(ready, 1):
            item = prepared.item
            subfolder = config["dxf_subdir" if item["kind"] == "dxf" else "step_subdir"]
            folder = os.path.join(root, subfolder, group_path(item_group(doc, config, item)))
            files, error = _attempt(_write, prepared, os.path.normpath(folder))
            if error:
                results[id(item)] = Result(item, ERROR, error)
            else:
                status = REMATCHED if prepared.rematched else OK
                message = prepared.rematched
                limit = config.get("max_laser_thickness")
                if item["kind"] == "dxf" and too_thick(item.get("thickness"), limit):
                    # Written all the same: the limit is a check, the choice stays the user's
                    status = TOO_THICK
                    message = "; ".join(filter(None, [
                        f"{item['thickness']:g} mm, laser limit {limit:g} mm", message]))
                results[id(item)] = Result(item, status, message, files)
            if progress:
                progress(done, len(ready))
    return [results[id(item)] for item in items]


def _unique_suffix(item, same_name):
    """The object name, made longer when the same body is exported by several items."""
    parts = [item["object"]]
    twins = [p.item for p in same_name if p.item["object"] == item["object"]]
    if len({t.get("file", "") for t in twins}) > 1:
        parts.insert(0, clean_name(os.path.splitext(os.path.basename(item.get("file", "")))[0]))
    if len({t.get("face", "") for t in twins}) > 1:
        parts.append(item.get("face", ""))
    return "-".join(parts)
