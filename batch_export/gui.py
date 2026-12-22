# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""Dock panel, commands, and the "Batch Export" toolbar and menu shown in every workbench."""

import os
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from batch_export import core

COLUMNS = ("On", "Name", "Kind", "Face", "Thickness", "Qty", "STEP", "Status")
ON, NAME, KIND, FACE, THICKNESS, QUANTITY, STEP, STATUS = range(len(COLUMNS))
STATUS_COLORS = {core.OK: "#2e7d32", core.REMATCHED: "#b26a00", core.ERROR: "#c62828"}

_panel = None


def _name(item):
    return item.get("name") or item.get("label", "")


def _natural(text):
    """Sort key putting "Coin 2" before "Coin 10", case ignored."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
            for part in re.split(r"(\d+)", text) if part]


SORT_KEYS = {
    NAME: lambda item: 0,
    KIND: lambda item: item["kind"],
    THICKNESS: lambda item: (item.get("thickness") is None, item.get("thickness") or 0),
    QUANTITY: lambda item: item.get("quantity", 1),
}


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

        plates = QtWidgets.QHBoxLayout()
        self.plates = QtWidgets.QCheckBox("Also export STEP for laser parts")
        self.plates.setToolTip("Default for the laser parts added from now on")
        self.plates.clicked.connect(self._plates_clicked)
        plates.addWidget(self.plates)
        plates.addStretch()
        self._button(plates, "Apply to all rows", "Give this choice to every laser part listed",
                     self.apply_plates)
        layout.addLayout(plates)

        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self.sort_by)
        self.table.horizontalHeader().setToolTip(
            "Click Name, Kind, Thickness or Qty to sort the list; click again to reverse")
        self._sorted = None  # (column, descending) of the last sort
        self.table.itemChanged.connect(self._cell_changed)
        self.table.cellClicked.connect(lambda row, _column: self.highlight(row))
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        layout.addWidget(self.table)

        edit = QtWidgets.QHBoxLayout()
        self._button(edit, "Add selection", "Selected face: DXF. Selected body: STEP",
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
        usable = False
        try:
            if doc:
                self.config = core.load_config(doc.FileName)
                usable = True
            self.say("" if doc else "No document open")
        except core.ExportError as error:
            self.say(str(error))
        # A list that could not be read must not be edited: saving it would lose the file.
        self.widget().setEnabled(usable)
        self.fill(unsorted=True)

    def save(self):
        try:
            core.save_config(self.doc.FileName, self.config)
        except OSError as error:
            self.say(f"List not saved: {error}", error=True)

    def fill(self, unsorted=False):
        if unsorted:  # rows added or another document: the list is no longer in sort order
            self._sorted = None
            self.table.horizontalHeader().setSortIndicatorShown(False)
        self.table.blockSignals(True)
        self.folder.setText(self.config["output_dir"])
        self.plates.setChecked(bool(self.config["plates_also_step"]))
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
        self._cell(row, KIND, item["kind"].upper()).setToolTip(
            "Right-click: STEP only (no DXF), or laser part (DXF)")
        self._cell(row, FACE, item.get("face", "auto") if dxf else "")
        self._cell(row, THICKNESS, "" if thickness is None else f"{thickness:g}")
        self._cell(row, QUANTITY, str(item.get("quantity", 1)), editable=True)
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
        """Sort the list by a column, name as tie-break; the new order is saved with the list."""
        if column not in SORT_KEYS or not self.widget().isEnabled():
            return
        descending = self._sorted == (column, False)
        key = SORT_KEYS[column]
        self.config["items"].sort(key=lambda item: (key(item), _natural(_name(item))),
                                  reverse=descending)
        self._sorted = (column, descending)
        self.save()
        self.fill()
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, QtCore.Qt.DescendingOrder if descending
                                else QtCore.Qt.AscendingOrder)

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
        elif cell.column() == QUANTITY and text.isdecimal() and int(text) > 0:
            item["quantity"] = int(text)
        self.save()
        self.fill()

    def _folder_edited(self):
        text = self.folder.text().strip() or core.CONFIG_DEFAULTS["output_dir"]
        if self.doc and text != self.config["output_dir"]:
            self.config["output_dir"] = text
            self.save()
        self.folder.setText(text)

    def _plates_clicked(self, checked):
        self.config["plates_also_step"] = bool(checked)
        self.save()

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
                    item = core.make_item(self.doc, part, face, None if face else "step",
                                          self.config["plates_also_step"])
                    core.add_item(self.config, item)
                    done += 1
                except core.ExportError as error:
                    errors.append(str(error))
        if done:
            self.save()
            self.fill(unsorted=True)
        if not done and not errors:
            errors = ["Select faces (DXF) or bodies (STEP) first"]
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
            self.save()
        self.fill(unsorted=True)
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
        lines.append("Right-click: show in tree, zoom to part, STEP only / DXF")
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
        menu.addSeparator()
        rows = self.selected_rows() if row in self.selected_rows() else [row]
        menu.addAction("STEP only (no DXF)", lambda: self.set_kind(rows, "step"))
        menu.addAction("Laser part (DXF)", lambda: self.set_kind(rows, "dxf"))
        menu.exec_(self.table.viewport().mapToGlobal(position))

    def set_kind(self, rows, kind):
        for row in rows:
            core.set_kind(self.config["items"][row], kind)
            self.results.pop(id(self.config["items"][row]), None)
        self.save()
        self.fill()
        self.say(f"{len(rows)} row(s) set to {'STEP only' if kind == 'step' else 'DXF'}")

    def show_in_tree(self, row):
        """Select the part, then unfold and scroll the tree view down to it."""
        if self.highlight(row):
            Gui.runCommand("Std_TreeSelection", 0)

    def zoom_to(self, row):
        if self.highlight(row):
            Gui.runCommand("Std_ViewFitSelection", 0)

    # --- Export ---

    def export_all(self):
        self._export(None)

    def export_selected(self):
        rows = self.selected_rows()
        if rows:
            self._export([self.config["items"][row] for row in rows])
        else:
            self.say("Select the rows to export first")

    def _export(self, items):
        try:
            with _Busy(self):
                results = core.export_all(self.doc, self.config, items, self._progress)
        except core.ExportError as error:
            self.say(str(error), error=True)
            return
        self.save()
        self.results.update({id(result.item): result for result in results})
        self.fill()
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
        "Add selection to batch export", "Selected face: DXF. Selected body: STEP",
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
