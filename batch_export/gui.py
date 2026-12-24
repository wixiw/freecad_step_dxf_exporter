# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""Dock panel, commands, and the "Batch Export" toolbar and menu shown in every workbench."""

import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from batch_export import core

COLUMNS = ("On", "Name", "Group", "Kind", "Face", "Thickness", "STEP", "Status")
ON, NAME, GROUP, KIND, FACE, THICKNESS, STEP, STATUS = range(len(COLUMNS))
STATUS_COLORS = {core.OK: "#2e7d32", core.REMATCHED: "#b26a00", core.TOO_THICK: "#b26a00",
                 core.ERROR: "#c62828"}

_panel = None


SORT_COLUMNS = {NAME: "name", GROUP: "group", KIND: "kind", THICKNESS: "thickness"}


class Panel(QtWidgets.QDockWidget):
    """The export list of the active document. Every change is saved at once in its sidecar file."""

    def __init__(self, parent):
        super().__init__("Batch Export", parent)
        self.setObjectName("BatchExportPanel")
        self.doc_name = None
        self.config = core.new_config()
        self.results = {}  # id(item) -> Result of the last export
        self.busy = False
        self._build()
        self.reload()

    def _build(self):
        content = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content)

        folder = QtWidgets.QHBoxLayout()
        folder.addWidget(QtWidgets.QLabel("Output folder"))
        self.folder = QtWidgets.QLineEdit()
        self.folder.setToolTip("Relative to the document, or absolute")
        self.folder.editingFinished.connect(self._folder_edited)
        folder.addWidget(self.folder)
        self._button(folder, "…", "Choose the output folder", self.browse)
        self._button(folder, "Open folder", "Show the exported files", self.open_folder)
        layout.addLayout(folder)

        levels = QtWidgets.QHBoxLayout()
        levels.addWidget(QtWidgets.QLabel("Subfolder levels"))
        self.levels = QtWidgets.QComboBox()
        self.levels.addItems([str(n) for n in range(core.MAX_SUBFOLDER_LEVELS + 1)])
        self.levels.setToolTip("Sort the files into subfolders named after the assemblies, the top "
                               "one left out.\n0: no subfolder, except for the rows given a group")
        self.levels.activated.connect(self._levels_chosen)
        levels.addWidget(self.levels)
        levels.addStretch()
        layout.addLayout(levels)

        plates = QtWidgets.QHBoxLayout()
        self.plates = QtWidgets.QCheckBox("Also export STEP for laser parts")
        self.plates.setToolTip("Default for the laser parts added from now on")
        self.plates.clicked.connect(self._plates_clicked)
        plates.addWidget(self.plates)
        plates.addStretch()
        self._button(plates, "Apply to all rows", "Give this choice to every laser part listed",
                     self.apply_plates)
        layout.addLayout(plates)

        limit = QtWidgets.QHBoxLayout()
        limit.addWidget(QtWidgets.QLabel("Max laser thickness"))
        self.limit = QtWidgets.QDoubleSpinBox()
        self.limit.setRange(0, 1000)
        self.limit.setDecimals(1)
        self.limit.setSuffix(" mm")
        self.limit.setSpecialValueText("no limit")
        self.limit.setToolTip("Auto-fill lists thicker plates as STEP; laser parts above it are "
                              "shown in orange. 0: no limit")
        self.limit.editingFinished.connect(self._limit_edited)
        limit.addWidget(self.limit)
        limit.addStretch()
        self._button(limit, "Thicker parts to STEP", "Set every laser part above the limit to "
                     "STEP only", self.thick_to_step)
        layout.addLayout(limit)

        self.clean = QtWidgets.QCheckBox("Clean output folder before Export all")
        self.clean.setToolTip("Delete the old .dxf, .step, .stl and .3mf of the laser and printing "
                              "subfolders first, after asking. Never with Export selected rows.\n"
                              "Not remembered: unchecked again after each export")
        layout.addWidget(self.clean)

        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self.sort_by)
        self.table.horizontalHeader().setToolTip(
            "Click On to untick every row (or tick them all when none is ticked).\n"
            "Click Name, Group, Kind or Thickness to sort the list; click again to reverse")
        self.table.itemChanged.connect(self._cell_changed)
        self.table.cellClicked.connect(lambda row, _column: self.highlight(row))
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        layout.addWidget(self.table)

        edit = QtWidgets.QHBoxLayout()
        self._button(edit, "Add selection", "Selected face: DXF of that face. Selected body: "
                     "DXF if it is a plate, STEP otherwise",
                     self.add_selection)
        self._button(edit, "Remove", "Remove the selected rows from the list", self.remove)
        self._button(edit, "Auto-fill from document", "Add every body not listed yet",
                     self.auto_fill)
        layout.addLayout(edit)
        export = QtWidgets.QHBoxLayout()
        self._button(export, "Export all", "Export every row that is on", self.export_all)
        self._button(export, "Export selected rows", "Export these rows, even if they are off",
                     self.export_selected)
        layout.addLayout(export)

        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.setWidget(content)

    @staticmethod
    def _button(layout, text, tooltip, function):
        button = QtWidgets.QPushButton(text)
        button.setToolTip(tooltip)
        button.clicked.connect(lambda *_: function())
        layout.addWidget(button)

    # --- State ---

    @property
    def doc(self):
        return App.listDocuments().get(self.doc_name)

    def say(self, text, error=False):
        self.message.setText(text)
        if error:
            App.Console.PrintError(f"Batch Export: {text}\n")

    def reload(self):
        """Show the list of the active document, as it is on disk."""
        doc = App.ActiveDocument
        self.doc_name = doc.Name if doc else None
        self.config, self.results = core.new_config(), {}
        self.clean.setChecked(False)
        usable = False
        try:
            if doc:
                self.config = core.load_config(doc.FileName)
                core.sort_items(self.config, doc)  # saved with the next change
                usable = True
            self.say("" if doc else "No document open")
        except core.ExportError as error:
            self.say(str(error))
        # A list that could not be read must not be edited: saving it would lose the file.
        self.widget().setEnabled(usable)
        self.fill()

    def save(self):
        try:
            core.save_config(self.doc.FileName, self.config)
        except OSError as error:
            self.say(f"List not saved: {error}", error=True)

    def fill(self):
        self.table.blockSignals(True)
        column = next((c for c, f in SORT_COLUMNS.items() if f == self.config["sort_by"]), NAME)
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, QtCore.Qt.DescendingOrder
                                if self.config["sort_descending"] else QtCore.Qt.AscendingOrder)
        self.folder.setText(self.config["output_dir"])
        self.levels.setCurrentIndex(self.config["subfolder_levels"])
        self.plates.setChecked(bool(self.config["plates_also_step"]))
        self.limit.setValue(self.config["max_laser_thickness"] or 0)
        self.table.setRowCount(len(self.config["items"]))
        for row, item in enumerate(self.config["items"]):
            self._fill_row(row, item)
        self.table.blockSignals(False)

    def _fill_row(self, row, item):
        dxf = item["kind"] == "dxf"
        thickness = item.get("thickness") if dxf else None
        result = self.results.get(id(item))
        self._cell(row, ON, checked=item.get("enabled", True))
        name = self._cell(row, NAME, item.get("name") or item.get("label", ""), editable=True)
        name.setToolTip(self.where(item))
        self._cell(row, GROUP, core.item_group(self.doc, self.config, item), editable=True).setToolTip(
            "Subfolder chosen by hand; empty the cell to follow the tree again" if item.get("group")
            else "Subfolder given by the tree; type another one to choose it, such as Roof/Mast")
        self._cell(row, KIND, item["kind"].upper()).setToolTip(
            "Right-click: STEP only (no DXF), or laser part (DXF)")
        self._cell(row, FACE, item.get("face", "auto") if dxf else "")
        thick = self._cell(row, THICKNESS, "" if thickness is None else f"{thickness:g}")
        limit = self.config["max_laser_thickness"]
        if core.too_thick(thickness, limit):
            thick.setForeground(QtGui.QBrush(QtGui.QColor(STATUS_COLORS[core.TOO_THICK])))
            thick.setToolTip(f"Above the laser limit of {limit:g} mm: right-click, STEP only")
        also_step = "step" in (item.get("formats") or [item["kind"]])
        self._cell(row, STEP, checked=also_step, enabled=dxf)
        status = self._cell(row, STATUS, str(result) if result else "")
        if result:
            status.setForeground(QtGui.QBrush(QtGui.QColor(STATUS_COLORS[result.status])))
            status.setToolTip("\n".join(result.files) or result.message)

    def _cell(self, row, column, text="", editable=False, checked=None, enabled=True):
        cell = QtWidgets.QTableWidgetItem(text)
        flags = QtCore.Qt.ItemIsSelectable
        if enabled:
            flags |= QtCore.Qt.ItemIsEnabled
        if editable:
            flags |= QtCore.Qt.ItemIsEditable
        if checked is not None:
            flags |= QtCore.Qt.ItemIsUserCheckable
            cell.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)
        cell.setFlags(flags)
        self.table.setItem(row, column, cell)
        return cell

    def sort_by(self, column):
        """Sort the list by a column, name as tie-break; the choice is saved with the list.

        The "On" header ticks or unticks every row instead.
        """
        if column == ON and self.widget().isEnabled():
            self.tick_all(not any(i.get("enabled", True) for i in self.config["items"]))
            return
        if column not in SORT_COLUMNS or not self.widget().isEnabled():
            return
        field = SORT_COLUMNS[column]
        same = self.config["sort_by"] == field
        self.config["sort_descending"] = same and not self.config["sort_descending"]
        self.config["sort_by"] = field
        self.resort()

    def tick_all(self, enabled, rows=None):
        """Tick, or untick, every row, or the given ones."""
        for row in range(len(self.config["items"])) if rows is None else rows:
            self.config["items"][row]["enabled"] = enabled
        self.save()
        self.fill()

    def resort(self):
        core.sort_items(self.config, self.doc)
        self.save()
        self.fill()

    def selected_rows(self):
        return sorted({index.row() for index in self.table.selectionModel().selectedRows()})

    # --- Edits ---

    def _cell_changed(self, cell):
        item = self.config["items"][cell.row()]
        checked = cell.checkState() == QtCore.Qt.Checked
        text = cell.text().strip()
        if cell.column() == ON:
            item["enabled"] = checked
        elif cell.column() == STEP:
            core.set_step_of_plate(item, checked)
        elif cell.column() == NAME:
            if text and text != item.get("label"):
                item["name"] = text
            else:
                item.pop("name", None)
        elif cell.column() == GROUP:
            if text and text != core.auto_group(self.doc, self.config, item):
                item["group"] = text
            else:
                item.pop("group", None)
        self.resort()

    def _folder_edited(self):
        text = self.folder.text().strip() or core.CONFIG_DEFAULTS["output_dir"]
        if self.doc and text != self.config["output_dir"]:
            self.config["output_dir"] = text
            self.save()
        self.folder.setText(text)

    def _levels_chosen(self, levels):
        self.config["subfolder_levels"] = levels
        self.resort()

    def _plates_clicked(self, checked):
        self.config["plates_also_step"] = bool(checked)
        self.save()

    def _limit_edited(self):
        value = round(self.limit.value(), 3) or None
        if self.doc and value != self.config["max_laser_thickness"]:
            self.config["max_laser_thickness"] = value
            self.save()
            self.fill()

    def thick_to_step(self):
        limit = self.config["max_laser_thickness"]
        rows = [row for row, item in enumerate(self.config["items"])
                if item["kind"] == "dxf" and core.too_thick(item.get("thickness"), limit)]
        if rows:
            self.set_kind(rows, "step")
        else:
            self.say("No laser part above the limit" if limit else "Set a limit first")

    def confirm(self, text):
        answer = QtWidgets.QMessageBox.question(self, "Batch Export", text)
        return answer == QtWidgets.QMessageBox.Yes

    def apply_plates(self):
        for item in self.config["items"]:
            if item["kind"] == "dxf":
                core.set_step_of_plate(item, self.plates.isChecked())
        self.save()
        self.fill()

    def browse(self):
        start = core.output_dir(self.doc, self.config)
        if not os.path.isdir(start):
            start = os.path.dirname(self.doc.FileName)
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Output folder", start)
        if not chosen:
            return
        try:
            path = os.path.relpath(chosen, os.path.dirname(self.doc.FileName))
        except ValueError:  # another Windows drive
            path = chosen
        self.folder.setText(path.replace(os.sep, "/"))
        self._folder_edited()

    def open_folder(self):
        path = core.output_dir(self.doc, self.config)
        if os.path.isdir(path):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
        else:
            self.say("Nothing exported yet")

    def add_selection(self):
        done, errors = 0, []
        for selection in Gui.Selection.getSelectionEx("", 0):
            for subname in selection.SubElementNames or ("",):
                try:
                    part, face = core.resolve_selection(selection.Object, subname)
                    listed = [i for i in self.config["items"] if core.item_is(self.doc, i, part)]
                    if listed and not face:
                        # Keep the row as it is: it may have been set to STEP only by hand
                        errors.append(f"{part.Label} is already listed: select one of its faces "
                                      "to change the outline, or right-click its row")
                        continue
                    # A face: DXF of that face. A body: plate or not, as auto-fill decides.
                    item = core.make_item(self.doc, part, face,
                                          plates_also_step=self.config["plates_also_step"],
                                          max_thickness=self.config["max_laser_thickness"])
                    core.add_item(self.config, item)
                    done += 1
                    limit = self.config["max_laser_thickness"]
                    if face and core.too_thick(item.get("thickness"), limit):
                        errors.append(f"{part.Label} is {item['thickness']:g} mm thick, above "
                                      f"the laser limit of {limit:g} mm: added as DXF all the same")
                except core.ExportError as error:
                    errors.append(str(error))
        if done:
            self.resort()
        if not done and not errors:
            errors = ["Select bodies, or faces (DXF), first"]
        self.say("\n".join(errors) or f"{done} added or updated", error=bool(errors))

    def remove(self):
        for row in reversed(self.selected_rows()):
            del self.config["items"][row]
        self.save()
        self.fill()

    def auto_fill(self):
        with _Busy(self):
            _, added, skipped = core.build_config(self.doc, self.config)
        if added:
            self.resort()
        self.say("\n".join([f"{len(added)} added"] + [f"Skipped {text}" for text in skipped]))

    def locate(self, item):
        """Return (part, root, path): the part, and where it sits in the active document's tree.

        `root` is the outermost container and `path` the sub-object path from it down to the
        part, such as "Assembly008.Assembly009.Body023.". Part is None if its document is not open.
        """
        source = self.doc
        if item.get("file"):
            path = core.item_file(self.doc, item)
            source = next((d for d in App.listDocuments().values()
                           if d.FileName and core._same_file(d.FileName, path)), None)
        obj = source.getObject(item["object"]) if source else None
        if obj is None:
            return None, None, ""
        parents = [p for p in obj.Parents if p[0].Document == self.doc]
        # The shortest path: the part itself rather than a copy shown again through a link
        parents.sort(key=lambda p: p[1].count("."))
        root, path = parents[0] if parents else (obj, "")
        return obj, root, path

    def where(self, item):
        """Tooltip of a row: the tree path of the part, from the top of the document."""
        lines = []
        obj, root, path = self.locate(item) if self.doc else (None, None, "")
        if obj is not None:
            chain = list(root.getSubObjectList(path))  # root first, down to the part
            labels = [o.Label for o in chain]
            if chain[-1] != obj:  # the path ends on a link to the part
                labels.append(obj.Label)
            lines.append(" › ".join(labels))
            lines.append(f"{obj.Name} in {obj.Document.Label}")
        else:
            lines.append(f"{item['object']} ({item.get('label', '')}), document not open")
        if item.get("file"):
            lines.append(f"File: {item['file']}")
        lines.append("Right-click: show in tree, zoom to part, point at the selected part, "
                     "STEP only / DXF")
        return "\n".join(lines)

    def highlight(self, row):
        """Select the face, or the body, of a row in the 3D view. Return True if found."""
        item = self.config["items"][row]
        obj, root, path = self.locate(item)
        if obj is None:
            self.say(f"{item.get('label')} is not in an open document")
            return False
        face = item.get("face", "") if item["kind"] == "dxf" else ""
        if face == "auto":
            try:
                face = core.largest_flat_face(core.own_shape(obj))
            except core.ExportError:
                face = ""
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(root.Document.Name, root.Name, path + face)
        return True

    def _context_menu(self, position):
        row = self.table.rowAt(position.y())
        if row < 0:
            return
        item = self.config["items"][row]
        menu = QtWidgets.QMenu(self.table)
        menu.addAction("Show in tree", lambda: self.show_in_tree(row))
        menu.addAction("Zoom to part", lambda: self.zoom_to(row))
        menu.addAction("Copy tree path", lambda: QtWidgets.QApplication.clipboard().setText(
            self.where(item).splitlines()[0]))
        menu.addAction("Point at the selected part", lambda: self.retarget(row))
        menu.addSeparator()
        rows = self.selected_rows() if row in self.selected_rows() else [row]
        menu.addAction("Tick these rows", lambda: self.tick_all(True, rows))
        menu.addAction("Untick these rows", lambda: self.tick_all(False, rows))
        menu.addAction("Tick only these rows", lambda: (self.tick_all(False),
                                                        self.tick_all(True, rows)))
        menu.addAction("Untick all", lambda: self.tick_all(False))
        menu.addSeparator()
        menu.addAction("STEP only (no DXF)", lambda: self.set_kind(rows, "step"))
        menu.addAction("Laser part (DXF)", lambda: self.set_kind(rows, "dxf"))
        menu.exec_(self.table.viewport().mapToGlobal(position))

    def set_kind(self, rows, kind):
        for row in rows:
            item = self.config["items"][row]
            core.set_kind(item, kind)
            self.results.pop(id(item), None)
            obj = self.locate(item)[0]
            if kind == "dxf" and obj is not None:
                try:  # measure now, for the thickness column and the laser limit
                    core.set_face(item, core.own_shape(obj), item["face"])
                except core.ExportError as error:
                    self.say(f"{item.get('label')}: {error}", error=True)
        self.resort()
        self.say(f"{len(rows)} row(s) set to {'STEP only' if kind == 'step' else 'DXF'}")

    def retarget(self, row):
        """Point a row at the part, or face, selected in the 3D view or the tree."""
        picked = [(s.Object, name) for s in Gui.Selection.getSelectionEx("", 0)
                  for name in (s.SubElementNames or ("",))]
        if len(picked) != 1:
            self.say("Select one part, or one face of it, first", error=True)
            return
        item = self.config["items"][row]
        try:
            part, face = core.resolve_selection(*picked[0])
            core.retarget(self.doc, self.config, item, part, face)
        except core.ExportError as error:
            self.say(str(error), error=True)
            return
        self.results.pop(id(item), None)
        self.resort()
        self.say(f"Row now points at {part.Label}" + (f", {face}" if face else ""))

    def label_changed(self, doc_name, obj_name):
        """A part was renamed in the tree: show it at once, and keep the list in order."""
        doc = App.listDocuments().get(doc_name)
        obj = doc.getObject(obj_name) if doc else None
        if obj is None or self.doc is None or not self.widget().isEnabled():
            return
        changed = False
        for item in self.config["items"]:
            if core.item_is(self.doc, item, obj) and item.get("label") != obj.Label:
                item["label"] = obj.Label
                if item.get("name") == obj.Label:
                    item.pop("name")
                changed = True
        if changed or (self.config["subfolder_levels"] and hasattr(obj, "Group")):
            self.resort()  # a renamed assembly renames its subfolder

    def show_in_tree(self, row):
        """Select the part, then unfold and scroll the tree view down to it."""
        if self.highlight(row):
            Gui.runCommand("Std_TreeSelection", 0)

    def zoom_to(self, row):
        if self.highlight(row):
            Gui.runCommand("Std_ViewFitSelection", 0)

    # --- Export ---

    def export_all(self):
        clean = self.clean.isChecked()
        if clean:
            try:
                files = core.files_to_clean(self.doc, self.config)
            except core.ExportError as error:
                self.say(str(error), error=True)
                return
            folder = core.output_dir(self.doc, self.config)
            if files and not self.confirm(f"Delete {len(files)} exported file(s) in {folder} "
                                          "before exporting?"):
                self.say("Export cancelled")
                return
        self._export(None, clean)

    def export_selected(self):
        rows = self.selected_rows()
        if rows:
            self._export([self.config["items"][row] for row in rows])
        else:
            self.say("Select the rows to export first")

    def _export(self, items, clean=False):
        try:
            with _Busy(self):
                results = core.export_all(self.doc, self.config, items, self._progress, clean)
            self.clean.setChecked(False)  # one export at a time: never left armed
        except core.ExportError as error:
            self.say(str(error), error=True)
            return
        self.results.update({id(result.item): result for result in results})
        self.resort()  # labels and thicknesses were refreshed
        errors = [r for r in results if r.status == core.ERROR]
        for result in errors:
            App.Console.PrintError(f"Batch Export: {result.item.get('label')}: {result.message}\n")
        self.say(f"{len(results) - len(errors)} exported, {len(errors)} in error")

    def _progress(self, done, total):
        self.message.setText(f"Exporting {done} / {total}")
        self.message.repaint()


class _Busy:
    """Wait cursor, and no reload when the engine opens and closes documents of its own."""

    def __init__(self, panel):
        self.panel = panel

    def __enter__(self):
        self.panel.busy = True
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)

    def __exit__(self, *_):
        QtWidgets.QApplication.restoreOverrideCursor()
        self.panel.busy = False


class _DocumentObserver:
    """Keeps the panel on the active document."""

    @staticmethod
    def _refresh():
        if _panel is None or _panel.busy:
            return
        active = App.ActiveDocument.Name if App.ActiveDocument else None
        if active != _panel.doc_name:
            _panel.reload()

    def _later(self):
        # The document is still being opened, or closed, when these notifications arrive
        if _panel is not None and not _panel.busy:
            QtCore.QTimer.singleShot(0, self._refresh)

    def slotActivateDocument(self, _doc):
        self._later()

    def slotDeletedDocument(self, _doc):
        self._later()

    def slotChangedObject(self, obj, prop):
        if prop == "Label" and _panel is not None and not _panel.busy:
            names = (obj.Document.Name, obj.Name)
            QtCore.QTimer.singleShot(0, lambda: _panel.label_changed(*names))

    def slotFinishSaveDocument(self, doc, _path):
        # A first save, or "save as", changes which sidecar file goes with the document
        if _panel is not None and not _panel.busy and doc.Name == _panel.doc_name:
            QtCore.QTimer.singleShot(0, _panel.reload)


def panel():
    """The dock panel, created on first use."""
    global _panel
    if _panel is None:
        window = Gui.getMainWindow()
        _panel = Panel(window)
        window.addDockWidget(QtCore.Qt.RightDockWidgetArea, _panel)
    return _panel


class _Command:
    def __init__(self, text, tooltip, icon, function, needs_document=True):
        self.resources = {"MenuText": text, "ToolTip": tooltip, "Pixmap": icon}
        self.function = function
        self.needs_document = needs_document

    def GetResources(self):
        return self.resources

    def IsActive(self):
        return not self.needs_document or App.ActiveDocument is not None

    def Activated(self):
        self.function()


def _toggle_panel():
    existed = _panel is not None
    panel().setVisible(not existed or not _panel.isVisible())


def _in_panel(action):
    def run():
        panel().show()
        if panel().widget().isEnabled():
            action(panel())
    return run


COMMANDS = {
    "BatchExport_Panel": _Command(
        "Batch export panel", "Show or hide the list of the parts to export",
        "Std_Export", _toggle_panel, needs_document=False),
    "BatchExport_AddSelection": _Command(
        "Add selection to batch export",
        "Selected face: DXF of that face. Selected body: DXF if it is a plate, STEP otherwise",
        "list-add", _in_panel(Panel.add_selection)),
    "BatchExport_ExportAll": _Command(
        "Batch export all", "Export every part of the list",
        "document-save", _in_panel(Panel.export_all)),
}


def _show_in_workbench(*_):
    """Add the toolbar and the menu: FreeCAD rebuilds both at each workbench change."""
    window = Gui.getMainWindow()
    if not _actions:
        for name, command in COMMANDS.items():
            action = QtGui.QAction(Gui.getIcon(command.resources["Pixmap"]),
                                   command.resources["MenuText"], window)
            action.setToolTip(command.resources["ToolTip"])
            action.triggered.connect(lambda *_, name=name: Gui.runCommand(name))
            _actions.append(action)

    toolbar = window.findChild(QtWidgets.QToolBar, "BatchExportToolBar")
    if toolbar is None:
        toolbar = window.addToolBar("Batch Export")
        toolbar.setObjectName("BatchExportToolBar")
        toolbar.addActions(_actions)
        toolbar.show()

    bar = window.menuBar()
    if not any(a.menu() and a.menu().objectName() == "BatchExportMenu" for a in bar.actions()):
        menu = QtWidgets.QMenu("Batch Export", bar)
        menu.setObjectName("BatchExportMenu")
        menu.addActions(_actions)
        bar.addMenu(menu)


_observer = _DocumentObserver()
_actions = []


def install():
    """Called once, by InitGui.py."""
    for name, command in COMMANDS.items():
        Gui.addCommand(name, command)
    App.addDocumentObserver(_observer)
    Gui.getMainWindow().workbenchActivated.connect(
        lambda *_: QtCore.QTimer.singleShot(0, _show_in_workbench))
    QtCore.QTimer.singleShot(0, _show_in_workbench)
