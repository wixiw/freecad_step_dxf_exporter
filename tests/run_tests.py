# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""Engine tests: `freecadcmd tests/run_tests.py`. The DXF files are read back independently."""

import json
import math
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import FreeCAD as App
import Import
import Part

from batch_export import core

V = App.Vector


def read_dxf(path):
    """Entities of a DXF file, as (type, {group code: [values]})."""
    with open(path, encoding="utf-8", errors="replace") as stream:
        lines = [line.strip() for line in stream]
    pairs = list(zip(lines[::2], lines[1::2]))
    start = pairs.index(("2", "ENTITIES")) + 1
    entities = []
    for code, value in pairs[start:pairs.index(("0", "ENDSEC"), start)]:
        if code == "0":
            entities.append((value, {}))
        else:
            entities[-1][1].setdefault(int(code), []).append(value)
    return entities


class Drawing:
    """Counts, total length and extents of the lines, arcs and circles of a DXF file."""

    def __init__(self, path):
        self.counts, self.length, self.circles = {}, 0.0, []
        xs, ys = [], []
        for kind, groups in read_dxf(path):
            self.counts[kind] = self.counts.get(kind, 0) + 1
            get = lambda code: float(groups[code][0])
            if kind == "LINE":
                xs += [get(10), get(11)]
                ys += [get(20), get(21)]
                self.length += math.hypot(get(11) - get(10), get(21) - get(20))
            elif kind in ("ARC", "CIRCLE"):
                first, sweep = 0.0, 360.0
                if kind == "ARC":
                    first, sweep = get(50), (get(51) - get(50)) % 360
                else:
                    self.circles.append((get(10), get(20), get(40)))
                self.length += math.radians(sweep) * get(40)
                angles = [first, first + sweep]
                angles += [a for a in range(-360, 1080, 90) if first < a < first + sweep]
                xs += [get(10) + get(40) * math.cos(math.radians(a)) for a in angles]
                ys += [get(20) + get(40) * math.sin(math.radians(a)) for a in angles]
            else:
                raise AssertionError(f"unexpected entity {kind}")
        self.box = (min(xs), min(ys), max(xs), max(ys))


def plate(holes=((12, 25),), width=60, height=40, thickness=3):
    """Asymmetric plate: round holes, a slot, one rounded corner."""
    shape = Part.makeBox(width, height, thickness)
    corner = Part.makeBox(5, 5, thickness).cut(Part.makeCylinder(5, thickness, V(5, 5, 0)))
    shape = shape.cut(corner)
    for x, y in holes:
        shape = shape.cut(Part.makeCylinder(4, thickness, V(x, y, 0)))
    slot = Part.makeBox(10, 6, thickness, V(35, 10, 0))
    for x in (35, 45):
        end = Part.makeCylinder(3, thickness)
        if x == 45:  # keep the seam of the cylinder inside the slot, or it splits the arc
            end.rotate(V(), V(0, 0, 1), 180)
        end.translate(V(x, 13, 0))
        slot = slot.fuse(end)
    return shape.cut(slot).removeSplitter()


def block():
    return Part.makeBox(30, 30, 10).fuse(Part.makeCylinder(8, 25, V(15, 15, 0)))


class TestExport(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="batch_export_")
        self.doc = self.new_document("robot")

    def tearDown(self):
        for name in list(App.listDocuments()):
            App.closeDocument(name)
        shutil.rmtree(self.folder)

    def new_document(self, name):
        doc = App.newDocument(name, hidden=True)
        doc.saveAs(os.path.join(self.folder, name + ".FCStd"))
        return doc

    def add_body(self, label, shape, parent=None, placement=None, doc=None):
        doc = doc or self.doc
        source = doc.addObject("Part::Feature", "Source")
        source.Shape = shape
        body = doc.addObject("PartDesign::Body", "Body")
        body.Label = label
        body.BaseFeature = source
        if placement:
            body.Placement = placement
        if parent:
            parent.addObject(body)
        doc.recompute()
        self.assertFalse(body.Shape.isNull())
        return body

    def replace_shape(self, body, shape):
        body.BaseFeature.Shape = shape
        body.Document.recompute()

    def path(self, *parts):
        return os.path.join(self.folder, "fabrication", *parts)

    def export(self, config, **options):
        results = core.export_all(self.doc, config, **options)
        for result in results:
            for path in result.files:
                self.assertTrue(os.path.getsize(path) > 0)
        return results

    def check_plate(self, path, holes=1, size=(60, 40)):
        drawing = Drawing(path)
        self.assertEqual(drawing.counts, {"LINE": 6, "ARC": 3, "CIRCLE": holes})
        for value, expected in zip(drawing.box, (0, 0) + size):
            self.assertAlmostEqual(value, expected, 4)
        length = 2 * sum(size) - 10 + 2.5 * math.pi + holes * 8 * math.pi + 20 + 6 * math.pi
        self.assertAlmostEqual(drawing.length, length, 4)
        return drawing

    def test_nested_and_rotated_plates(self):
        outer = self.doc.addObject("App::Part", "Outer")
        outer.Placement = App.Placement(V(10, 20, 30), App.Rotation(V(1, 2, 3), 77))
        inner = self.doc.addObject("App::Part", "Inner")
        inner.Placement = App.Placement(V(-5, 0, 8), App.Rotation(V(1, 0, 0), 90))
        outer.addObject(inner)
        self.add_body("Flat", plate())
        self.add_body("Nested", plate(), inner,
                      App.Placement(V(1, 2, 3), App.Rotation(V(3, 1, 1), 33)))
        standing = plate()
        standing.rotate(V(), V(0, 1, 0), 90)
        self.add_body("Standing", standing.copy(), inner)
        config, added, skipped = core.build_config(self.doc)
        self.assertEqual([i["kind"] for i in added], ["dxf"] * 3)
        self.assertEqual(skipped, [])
        for item in added:
            self.assertEqual(item["thickness"], 3)
        self.assertEqual([r.status for r in self.export(config)], [core.OK] * 3)
        self.check_plate(self.path("laser", "Flat_ep3.dxf"))
        self.check_plate(self.path("laser", "Nested_ep3.dxf"))
        drawing = Drawing(self.path("laser", "Standing_ep3.dxf"))
        self.assertEqual(drawing.counts, {"LINE": 6, "ARC": 3, "CIRCLE": 1})

    def test_outline_is_not_mirrored(self):
        body = self.add_body("Plate", plate())
        shape = core.own_shape(body)
        for z in (0, 3):
            name = next(f"Face{i}" for i, f in enumerate(shape.Faces, 1)
                        if core.is_flat(f) and abs(f.CenterOfMass.z - z) < 1e-6
                        and abs(core.face_normal(f).z) > 0.9)
            config = core.new_config()
            config["items"].append(core.make_item(self.doc, body, name))
            self.export(config)
            path = self.path("laser", "Plate_ep3.dxf")
            hole = self.check_plate(path).circles[0]
            arcs = [[float(g[c][0]) for c in (10, 20, 40)] for k, g in read_dxf(path) if k == "ARC"]
            corner = next(a for a in arcs if abs(a[2] - 5) < 1e-6)
            slot = next(a for a in arcs if abs(a[2] - 3) < 1e-6)
            turn = ((hole[0] - corner[0]) * (slot[1] - corner[1])
                    - (hole[1] - corner[1]) * (slot[0] - corner[0]))
            # Each side is drawn as seen from outside: the underside is the mirror of the top.
            self.assertEqual(turn < 0, z == 3)

    def test_countersunk_plate_is_a_plate(self):
        shape = plate().cut(Part.makeCone(4, 6, 2, V(12, 25, 1)))
        body = self.add_body("Countersunk", shape)
        kind, name = core.classify(core.own_shape(body))
        self.assertEqual(kind, "dxf")
        self.assertAlmostEqual(core.own_shape(body).getElement(name).CenterOfMass.z, 0)

    def test_step_volume_and_own_frame(self):
        body = self.add_body("Bras é/flipper", block(), None,
                             App.Placement(V(100, 0, 0), App.Rotation(V(0, 0, 1), 45)))
        config, added, _ = core.build_config(self.doc)
        self.assertEqual(added[0]["kind"], "step")
        config["items"][0]["quantity"] = 2
        config["items"][0]["formats"] = ["step", "stl", "3mf"]
        result = self.export(config)[0]
        self.assertEqual([os.path.basename(f) for f in result.files],
                         [f"Bras_e_flipper.{e}" for e in ("step", "stl", "3mf")])
        shape = Part.read(result.files[0])
        self.assertAlmostEqual(shape.Volume, body.Shape.Volume, 2)
        self.assertAlmostEqual(shape.BoundBox.XMin, 0, 3)
        self.assertAlmostEqual(shape.BoundBox.XMax, 30, 3)

    def test_step_beside_dxf(self):
        self.add_body("Plate", plate())
        config = core.new_config()
        config["plates_also_step"] = True
        core.build_config(self.doc, config)
        files = self.export(config)[0].files
        self.assertEqual(files, [self.path("laser", "Plate_ep3.dxf"),
                                 self.path("laser", "Plate_ep3.step")])
        self.assertAlmostEqual(Part.read(files[1]).Volume, plate().Volume, 2)

    def test_plate_marked_step_only(self):
        body = self.add_body("Plate", plate())
        config, _, _ = core.build_config(self.doc)
        item = config["items"][0]
        face = core.largest_flat_face(core.own_shape(body))
        core.set_face(item, core.own_shape(body), face)
        core.set_kind(item, "step")
        self.assertEqual(self.export(config)[0].files, [self.path("impression", "Plate.step")])
        core.build_config(self.doc, config)  # auto-fill again keeps the choice
        self.assertEqual([i["kind"] for i in config["items"]], ["step"])
        core.set_kind(item, "dxf")
        self.assertEqual(item["face"], face)
        self.check_plate(self.export(config)[0].files[0])

    def test_max_laser_thickness(self):
        self.add_body("Plate", plate())
        self.add_body("Thick", plate(thickness=8))
        config = core.new_config()
        config["max_laser_thickness"] = 5
        core.build_config(self.doc, config)
        self.assertEqual([i["kind"] for i in config["items"]], ["dxf", "step"])
        thick = config["items"][1]
        core.set_kind(thick, "dxf")  # chosen by hand: exported, with a warning
        results = self.export(config)
        self.assertEqual([r.status for r in results], [core.OK, core.TOO_THICK])
        self.assertTrue(results[1].files[0].endswith("Thick_ep8.dxf"))
        config["max_laser_thickness"] = None
        self.assertEqual(self.export(config)[1].status, core.OK)

    def test_clean_before_export(self):
        self.add_body("Plate", plate())
        config, _, _ = core.build_config(self.doc)
        stale = self.path("laser", "old", "Removed_ep3.dxf")
        kept = self.path("laser", "notes.txt")
        for path in (stale, kept):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        self.assertEqual(core.files_to_clean(self.doc, config), [stale])
        with self.assertRaises(core.ExportError):
            core.export_all(self.doc, config, items=config["items"], clean=True)
        self.assertTrue(os.path.exists(stale))
        self.export(config, clean=True)
        self.assertFalse(os.path.exists(os.path.dirname(stale)))
        self.assertTrue(os.path.exists(kept))
        self.assertTrue(os.path.exists(self.path("laser", "Plate_ep3.dxf")))
        for folder in (".", ".."):
            config["output_dir"] = folder
            with self.assertRaises(core.ExportError):
                core.files_to_clean(self.doc, config)

    def test_edited_part_keeps_its_face(self):
        body = self.add_body("Plate", plate())
        config, _, _ = core.build_config(self.doc)
        item = config["items"][0]
        core.set_face(item, core.own_shape(body), core.largest_flat_face(core.own_shape(body)))
        self.replace_shape(body, plate(holes=((12, 25), (50, 30))))
        result = self.export(config)[0]
        self.assertEqual(result.status, core.REMATCHED, result.message)
        self.check_plate(result.files[0], holes=2)
        self.assertEqual(self.export(config)[0].status, core.OK)

    def test_renumbered_face_is_found(self):
        shape = core.own_shape(self.add_body("Plate", plate()))
        name = core.largest_flat_face(shape)
        hint = core.face_hint(core.get_face(shape, name))
        wrong = next(f"Face{i}" for i in range(1, len(shape.Faces) + 1) if f"Face{i}" != name)
        for stale in (wrong, "Face999"):
            found, _, rematched = core.find_face(shape, stale, hint)
            self.assertEqual((found, rematched), (name, True))

    def test_lost_face_is_an_error_and_does_not_stop_the_others(self):
        body = self.add_body("Lost", plate())
        self.add_body("Kept", plate())
        config, _, _ = core.build_config(self.doc)
        shape = core.own_shape(body)
        self.assertEqual([i["label"] for i in config["items"]], ["Kept", "Lost"])
        core.set_face(config["items"][1], shape, core.largest_flat_face(shape))
        self.replace_shape(body, plate(width=200, height=150))
        kept, lost = self.export(config)
        self.assertEqual((lost.status, lost.files), (core.ERROR, []))
        self.assertEqual(kept.status, core.OK)

    def test_names(self):
        self.assertEqual(core.clean_name("Platine à œillet: 3/4"), "Platine_a_oeillet_3_4")
        self.assertEqual(core.clean_name("???"), "part")
        item = {"object": "B", "label": "L", "name": "Custom", "kind": "dxf", "thickness": 2.5}
        self.assertEqual(core.base_name(item), "Custom_ep2.5")

    def test_same_names_do_not_overwrite_each_other(self):
        self.add_body("Plate a", plate())
        self.add_body("Plate/A", plate())
        config, _, _ = core.build_config(self.doc)
        everything = [r.files for r in self.export(config)]
        self.assertEqual(len({files[0].lower() for files in everything}), 2)
        alone = self.export(config, items=config["items"][1:])
        self.assertEqual(alone[0].files, everything[1])

    def test_part_of_a_linked_document(self):
        other = self.new_document("motor")
        self.add_body("Motor plate", plate(), doc=other)
        other.save()
        link = self.doc.addObject("App::Link", "Link")
        link.LinkedObject = other.getObject("Body")
        self.assertEqual(core.build_config(self.doc)[1], [])
        config, added, _ = core.build_config(self.doc, linked=True)
        self.assertEqual(added[0]["file"], "motor.FCStd")
        link.LinkedObject = None
        App.closeDocument(other.Name)
        documents = set(App.listDocuments())
        self.assertEqual(self.export(config)[0].status, core.OK)
        self.assertEqual(set(App.listDocuments()), documents)
        self.check_plate(self.path("laser", "Motor_plate_ep3.dxf"))

    def test_selection_path(self):
        outer = self.doc.addObject("App::Part", "Outer")
        inner = self.doc.addObject("App::Part", "Inner")
        outer.addObject(inner)
        body = self.add_body("Plate", plate(), inner,
                             App.Placement(V(9, 8, 7), App.Rotation(20, 30, 40)))
        link = self.doc.addObject("App::Link", "Link")
        link.LinkedObject = outer
        self.doc.recompute()
        for root in (outer, link):
            path = f"{inner.Name}.{body.Name}."
            self.assertEqual(core.resolve_selection(root, path + "Face2"), (body, "Face2"))
            self.assertEqual(core.resolve_selection(root, path), (body, None))
        self.assertRaises(core.ExportError, core.resolve_selection, outer, "")

        name = core.largest_flat_face(core.own_shape(body))
        config = core.new_config()
        core.add_item(config, core.make_item(self.doc, body, kind="step"))
        core.add_item(config, core.make_item(self.doc, body, name))
        self.assertEqual(len(config["items"]), 1)
        self.assertEqual(self.export(config)[0].files, [self.path("laser", "Plate_ep3.dxf")])

    def test_retarget_keeps_the_user_choices(self):
        old = self.add_body("Old", plate())
        config, _, _ = core.build_config(self.doc)
        item = config["items"][0]
        item.update(quantity=3, name="Side", group="Walls")
        core.set_step_of_plate(item, True)
        new = self.add_body("New", plate(holes=((12, 25), (50, 30))))
        core.retarget(self.doc, config, item, new)
        self.assertEqual((item["object"], item["label"], item["face"]), (new.Name, "New", "auto"))
        self.assertEqual((item["quantity"], item["name"], item["formats"]), (3, "Side", ["dxf", "step"]))
        self.assertEqual(item["group"], "Walls")
        self.check_plate(self.export(config)[0].files[0], holes=2)
        core.add_item(config, core.make_item(self.doc, old, kind="step"))
        with self.assertRaises(core.ExportError):
            core.retarget(self.doc, config, config["items"][1], new)
        self.assertTrue(core.item_is(self.doc, item, new))
        self.assertFalse(core.item_is(self.doc, item, old))

    def test_subfolders(self):
        top = self.doc.addObject("Assembly::AssemblyObject", "Top")
        roof = self.doc.addObject("App::Part", "Roof")
        roof.Label = "Platine toit"
        shelf = self.doc.addObject("App::DocumentObjectGroup", "Shelf")
        mast = self.doc.addObject("App::Part", "Mast")
        top.addObject(roof)
        roof.addObject(shelf)
        shelf.addObject(mast)
        self.add_body("Deep", block(), mast)
        self.add_body("Loose", plate())
        self.add_body("Under top", block(), top)
        config, _, _ = core.build_config(self.doc)
        deep = next(i for i in config["items"] if i["label"] == "Deep")

        def folders():
            root = core.output_dir(self.doc, config)
            results = self.export(config)
            return {r.item["label"]: os.path.relpath(os.path.dirname(r.files[0]), root)
                    .replace(os.sep, "/") for r in results}

        others = {"Loose": "laser", "Under top": "impression"}
        self.assertEqual(folders(), {"Deep": "impression", **others})
        config["subfolder_levels"] = 1
        self.assertEqual(folders(), {"Deep": "impression/Platine_toit", **others})
        config["subfolder_levels"] = 2
        self.assertEqual(folders(), {"Deep": "impression/Platine_toit/Shelf", **others})
        deep["group"] = "../Bras été/../x"
        self.assertEqual(folders(), {"Deep": "impression/part/Bras_ete/part/x", **others})
        config["sort_by"] = "group"
        deep["group"] = "A"
        core.sort_items(config, self.doc)
        self.assertEqual([i["label"] for i in config["items"]], ["Loose", "Under top", "Deep"])
        self.assertEqual(core.auto_group(self.doc, config, {"file": "x.FCStd", "object": "Body"}),
                         "Commun")
        self.assertEqual(len(core.files_to_clean(self.doc, config)), 6)
        config["subfolder_levels"] = 3
        core.save_config(self.doc.FileName, config)
        self.assertRaises(core.ExportError, core.load_config, self.doc.FileName)

    def test_sorted_by_name_by_default(self):
        for label in ("coin 10", "Coin 2", "Arm"):
            self.add_body(label, block())
        config, _, _ = core.build_config(self.doc)
        self.assertEqual([i["label"] for i in config["items"]], ["Arm", "Coin 2", "coin 10"])
        config["sort_descending"] = True
        core.sort_items(config)
        self.assertEqual([i["label"] for i in config["items"]], ["coin 10", "Coin 2", "Arm"])

    def test_config_round_trip(self):
        self.add_body("Plaque é", plate())
        config, _, _ = core.build_config(self.doc)
        config["note"] = "kept"
        path = core.save_config(self.doc.FileName, config)
        self.assertEqual(os.path.basename(path), "robot.export.json")
        self.assertEqual(core.load_config(self.doc.FileName), config)
        self.assertEqual(core.build_config(self.doc, config)[1], [])
        for broken in ("{", "[]", json.dumps({"version": 99}), '{"items": [{"kind": "dxf"}]}'):
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(broken)
            self.assertRaises(core.ExportError, core.load_config, self.doc.FileName)

    def test_document_is_left_alone(self):
        self.add_body("Plate", plate())
        self.doc.save()
        with open(self.doc.FileName, "rb") as stream:
            before = stream.read()
        config, _, _ = core.build_config(self.doc)
        count = len(self.doc.Objects)
        self.export(config)
        self.assertEqual(len(self.doc.Objects), count)
        with open(self.doc.FileName, "rb") as stream:
            self.assertEqual(stream.read(), before)

    def test_dxf_fallback(self):
        try:
            import importDXF  # noqa: F401
        except ImportError as error:
            self.skipTest(f"importDXF does not load in this FreeCAD: {error}")
        body = self.add_body("Plate", plate())
        shape = core.own_shape(body)
        flat = core.flatten_face(core.find_face(shape, "auto")[1])
        path = os.path.join(self.folder, "fallback.dxf")
        native = Import.writeDXFShape
        del Import.writeDXFShape
        try:
            core.export_dxf(flat, path)
        finally:
            Import.writeDXFShape = native
        self.assertTrue(read_dxf(path))


def _run():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestExport)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    sys.stdout.flush()
    sys.exit(0 if result.wasSuccessful() else 1)


# freecadcmd imports the script instead of running it
if __name__ in ("__main__", "run_tests"):
    _run()
