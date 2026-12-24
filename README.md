# Batch Export for FreeCAD

Pick the faces to laser-cut and the bodies to print once; regenerate every DXF and STEP in one
click, or from the command line. The list is a small text file next to your document.

- **DXF** is made from the selected face itself, not from a projected view: outline and holes at
  true scale in mm, circles and arcs kept as circles and arcs, whatever the depth in the assembly.
  Flat plates only; folded sheet metal is out of scope.
- **STEP** (and STL, 3MF) holds the part in its own frame, not where the assembly puts it.
- **Your `.FCStd` is never saved nor modified** by the addon.

## Install

Clone this repository, start FreeCAD once if you never did, then run `install.cmd` (Windows) or
`./install.sh` (Linux). It links the clone into the `Mod` folder of each FreeCAD found, so
updating the clone updates the addon. Restart FreeCAD.

## Use the panel

*Batch Export* is a menu and a toolbar, in every workbench. The document has to be saved once.

![Batch Export toolbar](docs/buttons.png)

The three buttons, left to right: show or hide the panel, add the selection to the list, export
all.

![Batch Export panel](docs/panel.png)

1. Select a body and click *Add selection*: a plate becomes a DXF of its largest flat face,
   anything else a STEP (the same test as auto-fill). Select a face instead to choose the
   outline: it becomes a DXF of that face. A body already listed is left as it is.
   *Auto-fill from document* lists every PartDesign body and guesses which ones are plates.
2. Check the list. Clicking a row highlights the part. The name can be edited.
3. *Export all*, or *Export selected rows*.

To change the face of a part already listed, select the new face and click *Add selection* again.

- **Where is this part?** Hover a name: the tooltip gives its path in the tree
  (`Grorobo27 › Systeme bras gauche › Platine › Platine rail`). Right-click a row for
  *Show in tree* (unfolds the tree down to the part), *Zoom to part* and *Copy tree path*.
- **Renamed part:** the row follows at once; the files get the new name at the next export (the
  old ones stay unless you clean). A name typed in the *Name* column is kept.
- **Part rebuilt or moved to another document:** its row is in error. Select the new part, or
  one of its faces, then right-click the row, *Point at the selected part*. On/off, quantity,
  name, group and STEP choice are kept.
- **STEP only:** right-click a laser part and choose *STEP only (no DXF)*, for a flat part that
  is 3D printed. *Laser part (DXF)* turns it back, with the same face. Works on several selected
  rows at once, and auto-fill keeps the choice.
- **Tick or untick many rows:** click the *On* header to untick every row (or tick them all when
  none is ticked). Right-click selected rows to tick or untick them, or to tick only them.
- **Subfolders:** *Subfolder levels* sorts the files into folders named after the assemblies, on 1
  or 2 levels: `impression/Roof/Mast/Arm.step`. The top assembly is left out, and the parts of
  other documents go to `Commun`. The *Group* column shows the folder; type another one to choose
  it for that part, empty it to follow the tree again. Renaming an assembly, or moving a part,
  changes the folder at the next export; the old files stay unless you clean.
- **Sort:** the list is sorted by name ("Coin 2" before "Coin 10"), new parts included. Click
  the *Name*, *Group*, *Kind* or *Thickness* header to sort by it; click again to reverse. The
  choice is saved in the list.
- **Max laser thickness:** auto-fill lists thicker plates as STEP. Laser parts above it show their
  thickness in orange and export with the status *too thick* (the DXF is still written).
  *Thicker parts to STEP* switches them all to STEP only. 0 means no limit.
- **Clean output folder before Export all:** first deletes the `.dxf`, `.step`, `.stl` and `.3mf`
  files in the `laser` and `impression` subfolders, at any depth, after asking. Other files are
  left alone. It is never remembered: unchecked when the panel opens and after each export. It
  does nothing with *Export selected rows*, and is refused when the output folder is the
  document's folder or one above it.

Auto-fill calls a body a plate when its volume is that of its largest flat face times its
thickness, within 5 %, and the thickness is within the laser limit if one is set.

## Use the command line

```
batch_export.cmd init   robot.FCStd     (Linux: ./batch_export.sh)
batch_export.cmd export robot.FCStd
batch_export.cmd list   robot.FCStd
```

`init` adds the bodies not listed yet and keeps the others. Its options are `--linked`, to include
the bodies of linked documents, `--plates-also-step`, `--max-laser-thickness MM` and
`--subfolder-levels N`. `export
--clean` cleans the output subfolders first, as the panel does. `export` returns 1 if an item
failed.
Set `FREECADCMD` to choose which `freecadcmd` runs.

## Files

`robot.export.json`, next to `robot.FCStd`, is worth committing:

```json
{
  "version": 1,
  "output_dir": "fabrication",
  "dxf_subdir": "laser",
  "step_subdir": "impression",
  "subfolder_levels": 0,
  "common_subdir": "Commun",
  "plates_also_step": false,
  "max_laser_thickness": 6,
  "sort_by": "name",
  "sort_descending": false,
  "items": [
    {"object": "Body023", "label": "Rail plate", "kind": "dxf", "face": "Face12",
     "face_hint": {"normal": [0, 0, 1], "area": 4210.5, "center": [12.0, 40.0, 3.0]},
     "thickness": 3.0, "quantity": 2, "enabled": true},
    {"object": "Body040", "label": "Arm", "kind": "step", "formats": ["step", "stl"],
     "quantity": 1, "enabled": true},
    {"file": "../base/motor.FCStd", "object": "Body", "label": "Motor plate",
     "kind": "dxf", "face": "auto"}
  ]
}
```

| Key | Meaning |
| --- | --- |
| `output_dir` | Relative to the document, or absolute |
| `subfolder_levels` | Assembly levels turned into subfolders: 0, 1 or 2 |
| `common_subdir` | Subfolder of the parts of other documents, when `subfolder_levels` is not 0 |
| `max_laser_thickness` | In mm, or `null` for no limit |
| `sort_by`, `sort_descending` | Order of the list: `name`, `group`, `kind` or `thickness` |
| `object`, `file` | Internal name of the part; the document it lives in, when it is another one |
| `label`, `name` | Label, refreshed at each export; optional file name to use instead |
| `group` | Optional subfolder to use instead of the one given by the tree |
| `face` | A face, or `auto` for the largest flat one |
| `face_hint` | What the face looked like, to find it again. Written by the addon |
| `thickness` | Measured at each export |
| `quantity` | For your information: shown by `list`, not in the panel nor in the file names |
| `formats` | Among `dxf`, `step`, `stl`, `3mf`; the default follows `kind` |

This gives `fabrication/laser/Rail_plate_ep3.dxf` and `fabrication/impression/Arm.step`. When
two parts would get the same file name, the internal name is added to both.

**When a part is edited**, FreeCAD may renumber its faces. The face is then searched by its hint:
same place, or same plane and direction with an area and a centre close to the previous ones. The
row says *face re-matched*, which is worth a look. If no single face fits, the row is in error and
nothing is written for it, rather than a wrong outline.

## Tests

```
freecadcmd tests/run_tests.py
freecad -M <this folder> -u <scratch user.cfg> tests/gui_smoke.py
```

The second one drives the panel in a real FreeCAD, writes `gui_smoke.log` in the temporary folder
(or where `BATCH_EXPORT_SMOKE_LOG` says) and ends FreeCAD.

## Discuss

Questions, bugs and ideas are welcome:

- [Robot Maker forum thread](https://www.robot-maker.com/forum/topic/15091-plugin-freecad-export-stepdxf/) (French)
- [The author on Discord](https://discord.com/users/120262435025321991)
- [Eurobot teams Discord server](https://discord.gg/tteC3Cp)

## Licence

LGPL-2.1-or-later, like FreeCAD.
