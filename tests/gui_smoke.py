# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""GUI smoke test: `freecad -M <repo> -u <scratch user.cfg> tests/gui_smoke.py`.

Works on a document of its own in a temporary folder. The outcome goes to the file named by
BATCH_EXPORT_SMOKE_LOG (default: gui_smoke.log in the temporary folder), then FreeCAD is ended.
"""

import os
import sys
import tempfile
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

LOG = os.environ.get("BATCH_EXPORT_SMOKE_LOG",
                     os.path.join(tempfile.gettempdir(), "gui_smoke.log"))
_lines = []


def log(text):
    _lines.append(text)
    with open(LOG, "w", encoding="utf-8") as stream:
        stream.write("\n".join(_lines) + "\n")


def settle():
    for _ in range(20):
        QtWidgets.QApplication.processEvents()
        QtCore.QThread.msleep(5)


def check(condition, text):
    log(("ok    " if condition else "FAIL  ") + text)


def has_menu_and_toolbar():
    window = Gui.getMainWindow()
    menus = [a.menu().objectName() for a in window.menuBar().actions() if a.menu()]
    toolbar = window.findChild(QtWidgets.QToolBar, "BatchExportToolBar")
    return menus.count("BatchExportMenu") == 1 and toolbar and len(toolbar.actions()) == 3


def scenario():
    from batch_export import core, gui

    settle()
    check(has_menu_and_toolbar(), "menu and toolbar at start")
    for workbench in ("PartDesignWorkbench", "PartWorkbench"):
        Gui.activateWorkbench(workbench)
        settle()
        check(has_menu_and_toolbar(), f"menu and toolbar in {workbench}")

    folder = tempfile.mkdtemp(prefix="batch_export_gui_")
    doc = App.newDocument("robot")
    outer, inner = doc.addObject("App::Part", "Outer"), doc.addObject("App::Part", "Inner")
    outer.addObject(inner)
    inner.Placement = App.Placement(App.Vector(5, 6, 7), App.Rotation(10, 20, 30))
    bodies = []
    for label, size in (("Plate", (60, 40, 3)), ("Block", (30, 30, 30))):
        source = doc.addObject("Part::Feature", "Source")
        # The block's hole is blind, so that it is no plate
        hole = App.Vector(15, 15, 0 if label == "Plate" else 10)
        source.Shape = Part.makeBox(*size).cut(Part.makeCylinder(5, 50, hole))
        body = doc.addObject("PartDesign::Body", "Body")
        body.Label = label
        body.BaseFeature = source
        inner.addObject(body)
        bodies.append(body)
    doc.recompute()
    Gui.runCommand("BatchExport_Panel")
    settle()
    panel = gui.panel()
    check(panel.isVisible() and not panel.widget().isEnabled(), "panel waits for a first save")
    doc.saveAs(os.path.join(folder, "robot.FCStd"))
    settle()
    check(panel.widget().isEnabled(), "panel usable once saved")
    objects = len(doc.Objects)
    Gui.getDocument(doc.Name).Modified = False  # saveAs() does not reset it

    plate, block = bodies
    face = core.largest_flat_face(core.own_shape(plate))
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(doc.Name, outer.Name, f"{inner.Name}.{plate.Name}.{face}")
    Gui.Selection.addSelection(doc.Name, outer.Name, f"{inner.Name}.{block.Name}.")
    Gui.runCommand("BatchExport_AddSelection")
    kinds = [(i["object"], i["kind"], i.get("face")) for i in panel.config["items"]]
    check(kinds == [(block.Name, "step", None), (plate.Name, "dxf", face)],
          f"added, sorted by name {kinds}")

    def row(name):
        return [core.item_name(i) for i in panel.config["items"]].index(name)

    panel.table.item(row("Plate"), gui.STEP).setCheckState(QtCore.Qt.Checked)
    Gui.runCommand("BatchExport_ExportAll")
    settle()
    files = sorted(os.path.relpath(os.path.join(d, f), folder).replace(os.sep, "/")
                   for d, _, names in os.walk(folder) for f in names if d != folder)
    check(files == ["fabrication/impression/Block.step", "fabrication/laser/Plate_ep3.dxf",
                    "fabrication/laser/Plate_ep3.step"], f"files {files}")
    check([panel.table.item(r, gui.STATUS).text() for r in (0, 1)] == ["ok", "ok"], "status")
    check(App.ActiveDocument == doc and panel.doc_name == doc.Name, "document still active")
    check(len(doc.Objects) == objects and not Gui.getDocument(doc.Name).Modified,
          "document left unmodified")

    panel.highlight(row("Plate"))
    # The names selected may carry FreeCAD's topological naming, so compare what they resolve to
    selected = [core.resolve_selection(s.Object, name)
                for s in Gui.Selection.getSelectionEx("", 0) for name in s.SubElementNames]
    check(selected == [(plate, face)], f"highlight {[(p.Label, f) for p, f in selected]}")

    tip = panel.table.item(row("Plate"), gui.NAME).toolTip().splitlines()
    check(tip[0] == f"{outer.Label} › {inner.Label} › Plate", f"tooltip path {tip[0]!r}")
    check(tip[1] == f"{plate.Name} in {doc.Label}", f"tooltip name {tip[1]!r}")
    for action in (panel.show_in_tree, panel.zoom_to):
        Gui.Selection.clearSelection()
        action(row("Block"))
        settle()
        selected = [(s.Object, name) for s in Gui.Selection.getSelectionEx("", 0)
                    for name in s.SubElementNames]
        check(selected == [(outer, f"{inner.Name}.{block.Name}.")],
              f"{action.__name__} selects the block")

    panel.set_kind([row("Plate")], "step")
    r = row("Plate")
    check(panel.table.item(r, gui.KIND).text() == "STEP" and not panel.table.item(r, gui.FACE).text(),
          "plate set to STEP only")
    panel.set_kind([row("Plate")], "dxf")
    check(panel.config["items"][row("Plate")].get("face") == face, "back to DXF with its face")

    def names():
        return [panel.table.item(r, gui.NAME).text() for r in range(panel.table.rowCount())]

    panel.table.item(row("Block"), gui.NAME).setText("Zeta")
    check(names() == ["Plate", "Zeta"], f"kept sorted by name after a rename {names()}")
    panel.sort_by(gui.NAME)
    check(names() == ["Zeta", "Plate"], f"sort reversed {names()}")
    stored = core.load_config(doc.FileName)
    check([core.item_name(i) for i in stored["items"]] == names() and stored["sort_descending"],
          "sort saved")
    panel.sort_by(gui.KIND)
    check(names() == ["Plate", "Zeta"], f"sort by kind {names()}")
    panel.sort_by(gui.NAME)
    panel.table.item(row("Zeta"), gui.NAME).setText("Block")
    check(names() == ["Block", "Plate"], f"back to name order {names()}")

    # The containers are plain parts here: with no top assembly, the outermost is a level too
    panel.levels.setCurrentIndex(1)
    panel.levels.activated.emit(1)
    def groups():
        return [panel.table.item(r, gui.GROUP).text() for r in range(panel.table.rowCount())]
    check(groups() == [outer.Label] * 2, f"group from the tree {groups()}")
    old_label, outer.Label = outer.Label, "Robot"
    settle()
    check(groups() == ["Robot"] * 2, f"assembly renamed {groups()}")
    outer.Label = old_label
    settle()
    panel.table.item(row("Plate"), gui.GROUP).setText("Walls")
    check(core.load_config(doc.FileName)["items"][row("Plate")]["group"] == "Walls", "group saved")
    panel.sort_by(gui.GROUP)
    check(groups() == sorted(groups()), f"sort by group {groups()}")
    panel.sort_by(gui.NAME)
    panel.table.item(row("Plate"), gui.GROUP).setText("")
    check("group" not in panel.config["items"][row("Plate")], "group back to the tree")
    panel.levels.setCurrentIndex(0)
    panel.levels.activated.emit(0)
    check(groups() == ["", ""], "no subfolder")

    block.Label = "Cube"
    settle()
    check(names() == ["Cube", "Plate"] and core.item_name(core.load_config(doc.FileName)["items"][0])
          == "Cube", f"rename shown at once {names()}")
    block.Label = "Block"
    settle()

    spare = doc.addObject("PartDesign::Body", "Body")
    spare.Label = "Spare"
    spare.BaseFeature = bodies[1].BaseFeature
    inner.addObject(spare)
    doc.recompute()
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(doc.Name, outer.Name, f"{inner.Name}.{spare.Name}.")
    panel.config["items"][row("Block")]["quantity"] = 4
    panel.retarget(row("Block"))
    item = panel.config["items"][row("Spare")]
    check((item["object"], item["kind"], item["quantity"]) == (spare.Name, "step", 4),
          f"row pointed at another part {item['object']}")
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(doc.Name, outer.Name, f"{inner.Name}.{block.Name}.")
    panel.retarget(row("Spare"))

    flat = doc.addObject("PartDesign::Body", "Body")
    flat.Label = "Flat"
    flat.BaseFeature = plate.BaseFeature
    inner.addObject(flat)
    doc.recompute()
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(doc.Name, outer.Name, f"{inner.Name}.{flat.Name}.")
    panel.add_selection()
    check(panel.config["items"][row("Flat")]["kind"] == "dxf", "plate body added by hand is a DXF")
    panel.set_kind([row("Flat")], "step")
    panel.add_selection()
    check(panel.config["items"][row("Flat")]["kind"] == "step", "listed body left as it is")
    panel.table.selectRow(row("Flat"))
    panel.remove()
    doc.removeObject(flat.Name)
    doc.removeObject(spare.Name)

    panel.sort_by(gui.ON)
    check(not any(i["enabled"] for i in panel.config["items"]), "On header unticks all")
    panel.sort_by(gui.ON)
    check(all(i["enabled"] for i in panel.config["items"]), "On header ticks all again")
    panel.tick_all(False)
    panel.tick_all(True, [row("Plate")])
    check([i["enabled"] for i in core.load_config(doc.FileName)["items"]] == [False, True],
          "tick only some rows, saved")
    panel.tick_all(True)

    panel.limit.setValue(2)
    panel.limit.editingFinished.emit()
    check(core.load_config(doc.FileName)["max_laser_thickness"] == 2, "limit saved")
    panel.thick_to_step()
    check([i["kind"] for i in panel.config["items"]] == ["step", "step"], "thicker parts to STEP")
    panel.set_kind([row("Plate")], "dxf")
    panel.limit.setValue(0)
    panel.limit.editingFinished.emit()
    check(panel.config["max_laser_thickness"] is None, "no limit")

    stale = os.path.join(folder, "fabrication", "laser", "Stale.dxf")
    open(stale, "w").close()
    asked = []
    panel.confirm = lambda text: asked.append(text) or True
    check(not panel.clean.isChecked(), "clean unchecked by default")
    panel.clean.setChecked(True)
    panel.export_all()
    check(asked and not os.path.exists(stale), "clean asked and done")
    check(not panel.clean.isChecked(), "clean unchecked after export")
    check(os.path.exists(os.path.join(folder, "fabrication", "impression", "Block.step")),
          "export after clean")

    panel.table.selectRow(row("Plate"))
    panel.remove()
    panel.auto_fill()
    check([(core.item_name(i), i["kind"]) for i in panel.config["items"]]
          == [("Block", "step"), ("Plate", "dxf")], "remove and auto-fill, in name order")
    stored = core.load_config(doc.FileName)
    check(stored == panel.config, "list saved")
    panel.grab().save(os.path.splitext(LOG)[0] + ".png")


def run():
    code = 1
    try:
        log(f"FreeCAD {'.'.join(App.Version()[:3])}")
        scenario()
        code = int(any(line.startswith("FAIL") for line in _lines))
    except Exception:
        log("FAIL  " + traceback.format_exc())
    log("done")
    sys.stdout.flush()
    os._exit(code)


QtCore.QTimer.singleShot(1500, run)
