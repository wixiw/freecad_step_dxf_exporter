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
        source.Shape = Part.makeBox(*size).cut(Part.makeCylinder(5, 50, App.Vector(15, 15, 0)))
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
    check(kinds == [(plate.Name, "dxf", face), (block.Name, "step", None)], f"added {kinds}")

    panel.table.item(0, gui.QUANTITY).setText("2")
    panel.table.item(0, gui.STEP).setCheckState(QtCore.Qt.Checked)
    Gui.runCommand("BatchExport_ExportAll")
    settle()
    files = sorted(os.path.relpath(os.path.join(d, f), folder).replace(os.sep, "/")
                   for d, _, names in os.walk(folder) for f in names if d != folder)
    check(files == ["fabrication/impression/Block.step", "fabrication/laser/Plate_ep3_x2.dxf",
                    "fabrication/laser/Plate_ep3_x2.step"], f"files {files}")
    check([panel.table.item(r, gui.STATUS).text() for r in (0, 1)] == ["ok", "ok"], "status")
    check(App.ActiveDocument == doc and panel.doc_name == doc.Name, "document still active")
    check(len(doc.Objects) == objects and not Gui.getDocument(doc.Name).Modified,
          "document left unmodified")

    panel.highlight(0)
    # The names selected may carry FreeCAD's topological naming, so compare what they resolve to
    selected = [core.resolve_selection(s.Object, name)
                for s in Gui.Selection.getSelectionEx("", 0) for name in s.SubElementNames]
    check(selected == [(plate, face)], f"highlight {[(p.Label, f) for p, f in selected]}")

    tip = panel.table.item(0, gui.NAME).toolTip().splitlines()
    check(tip[0] == f"{outer.Label} › {inner.Label} › Plate", f"tooltip path {tip[0]!r}")
    check(tip[1] == f"{plate.Name} in {doc.Label}", f"tooltip name {tip[1]!r}")
    for action in (panel.show_in_tree, panel.zoom_to):
        Gui.Selection.clearSelection()
        action(1)
        settle()
        selected = [(s.Object, name) for s in Gui.Selection.getSelectionEx("", 0)
                    for name in s.SubElementNames]
        check(selected == [(outer, f"{inner.Name}.{block.Name}.")],
              f"{action.__name__} selects the block")

    panel.set_kind([0], "step")
    check(panel.table.item(0, gui.KIND).text() == "STEP" and not panel.table.item(0, gui.FACE).text(),
          "plate set to STEP only")
    panel.set_kind([0], "dxf")
    check(panel.config["items"][0].get("face") == face, "back to DXF with its face")

    panel.table.item(0, gui.NAME).setText("Zeta")
    panel.sort_by(gui.NAME)
    names = [panel.table.item(r, gui.NAME).text() for r in (0, 1)]
    check(names == ["Block", "Zeta"], f"sort by name {names}")
    panel.sort_by(gui.NAME)
    names = [panel.table.item(r, gui.NAME).text() for r in (0, 1)]
    check(names == ["Zeta", "Block"], f"sort reversed {names}")
    check([i.get("name") or i["label"] for i in core.load_config(doc.FileName)["items"]] == names,
          "sorted order saved")
    panel.table.item(0, gui.NAME).setText("Plate")

    panel.table.selectRow(0)
    panel.remove()
    panel.auto_fill()
    check([i["kind"] for i in panel.config["items"]] == ["step", "dxf"], "remove and auto-fill")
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
