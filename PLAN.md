# FreeCAD batch exporter addon (DXF faces for laser + STEP for printing)

## Context

Exporting laser-cut plans from `MCAD/Grorobo27/0_Grorobo27_ass.FCStd` is done part
by part with Draft's 2D projection, which now fails on this file (28 bodies
nested in 20 sub-assemblies), and STEP files for printing are exported by hand
one at a time. No existing addon covers it: the Multi Export macro and Batch
STEP Exporter do STEP/STL only, ExportSelectionToDxf does one view-projected
DXF per run, none keeps a per-project list.

Goal: an addon where you pick faces (-> DXF) and bodies (-> STEP) once, the list
and output folder are stored in a text file next to the `.FCStd`, and one click
(or one command line) regenerates everything. Decisions taken with the user:

- Addon with a panel, in its own shareable repo `D:\dev\freecad_step_dxf_exporter`
  (exists, empty git repo). UI and docs in English since it is shared.
- Output in subfolders with clean names; thickness in DXF names.
- First config for `0_Grorobo27_ass` auto-classified, then reviewed by the user.

## Approach

DXF is built **from the selected face itself**, not from a projection: take the
face, rotate its normal onto +Z, move it to z = 0 with its bounding-box corner
at the origin, write its outer wire and holes. No hidden-line pass, so it does
not depend on the assembly, and circles/arcs stay true circles/arcs. Flat
plates only; folded sheet metal is out of scope.

The addon never saves the `.FCStd` (no binary churn in git, no risk to GUI
data); everything it remembers is in the sidecar file.

### Config: `<document>.export.json` next to the `.FCStd`

```json
{
  "version": 1,
  "output_dir": "fabrication",
  "dxf_subdir": "laser",
  "step_subdir": "impression",
  "items": [
    {"object": "Body023", "label": "Platine rail", "kind": "dxf",
     "face": "Face12",
     "face_hint": {"normal": [0, 0, 1], "area": 4210.5, "center": [12.0, 40.0, 3.0]},
     "thickness": 3.0, "quantity": 1, "enabled": true},
    {"object": "Body040", "label": "Bras flipper", "kind": "step",
     "formats": ["step"], "quantity": 1, "enabled": true},
    {"file": "../Grorobo/base_roulante/Grorobo_bloc_moteur.FCStd",
     "object": "Body", "label": "Grorobot_plaque_moteur", "kind": "dxf", "face": "auto"}
  ]
}
```

- `output_dir` relative to the `.FCStd` (absolute allowed).
- `object` is the internal name (stable across label renames); `label` gives
  the file name and is refreshed on export. Optional `name` overrides it.
- `file` only for parts that live in a linked document.
- `face`: a face name, or `"auto"` = largest flat face. Face numbers can shift
  when a part is edited, so `face_hint` (normal, area, centre in the part's own
  frame) is stored too: on export, if the named face no longer matches the
  hint, the matching face is looked up; if none matches, the item is reported
  as an error instead of exporting a wrong outline.
- Output names: `laser/<label>_ep<thickness>[_x<quantity>].dxf`,
  `impression/<label>[_x<quantity>].step`. `formats` may also hold `stl`, `3mf`.
- **STEP of 2D parts**: a DXF item can also carry `"formats": ["dxf", "step"]`;
  the STEP of the full 3D plate is then written beside its DXF with the same
  base name (`laser/<label>_ep3.step`). A top-level `"plates_also_step": false`
  sets the default for newly added / auto-filled plate items; the panel has
  one global checkbox for it ("Also export STEP for laser parts", with an
  "apply to all rows" action) and a per-row STEP tick box.

### Repo layout (`D:\dev\freecad_step_dxf_exporter`)

- `package.xml`, `README.md`, `LICENSE`. Licence: **LGPL-2.1-or-later** (same
  as FreeCAD). `LICENSE` holds the full text; `package.xml` declares
  `<license file="LICENSE">LGPL-2.1-or-later</license>`; every source file
  starts with
  `# SPDX-License-Identifier: LGPL-2.1-or-later` and
  `# SPDX-FileCopyrightText: <year> <copyright holder>`.
- `Init.py`, `InitGui.py` — register commands and a "Batch Export" toolbar +
  menu shown in every workbench (no workbench switch needed)
- `batch_export/core.py` — no GUI imports, usable headless:
  - `load_config` / `save_config` (sidecar path from `doc.FileName`)
  - `resolve_item` — find the object (open the linked doc if `file` is set)
  - `find_face` — name, then hint, then `auto`
  - `flatten_face` — rotation normal -> +Z, translate to origin
  - `measure_thickness` — solid extent along the face normal
  - `export_dxf` — `Import.writeDXFShape` (present in 1.1.3, checked), with
    `importDXF.export` on a temporary object as fallback
  - `export_step` — `Import.export([obj], path)`, part in its own frame
  - `classify` — plate if volume ≈ face area × thickness (5 % tolerance, lets
    chamfers through) -> DXF on the largest flat face; otherwise STEP
  - `build_config` — walk all `PartDesign::Body` (optionally linked docs)
  - `export_all` — returns per-item status (ok / face re-matched / error)
- `batch_export/gui.py` — dock panel: table (enabled, label, kind, face,
  thickness, quantity, status), output folder picker, buttons *Add selection*,
  *Remove*, *Auto-fill from document*, *Export all*, *Export selected rows*,
  *Open folder*. Clicking a row highlights the face in the 3D view.
  *Add selection* reads `Gui.Selection.getSelectionEx('', 0)` and resolves the
  sub-object path through assemblies and links to the owning body: a selected
  face -> DXF item, a selected body -> STEP item.
- `batch_export/cli.py` + `batch_export.cmd` launcher — `init <file.FCStd>`
  (write the auto-classified config), `export <file.FCStd>`, `list`; runs with
  `freecadcmd`, read-only on the `.FCStd`.
- `install.cmd` — directory junction from each `%APPDATA%\FreeCAD\v*\Mod\BatchExport`
  to the repo (this PC has `v1-1` and `v26-3`), so both versions use the live repo.
- `tests/run_tests.py` — run with `freecadcmd`: synthetic plates (holes, slots,
  rotated and nested in Parts) -> export -> re-read the DXF and compare
  bounding box, entity counts and total edge length with the source face.

### Changes in `girafe_2027`

- `MCAD/Grorobo27/0_Grorobo27_ass.export.json` generated by `cli.py init`,
  for the user to review in the panel.
- `.claude/CLAUDE.md`: short section on the exporter (where it lives, config
  file name, command to regenerate). `*.step` / `*.dxf` are already ignored by
  `MCAD/.gitignore`, so `fabrication/` needs no new rule.
- Existing hand-exported `0_Grorobo27_ass-*.step/.dxf` files are left alone.

## Verification

1. `tests/run_tests.py` under `freecadcmd` 1.1.3 passes.
2. `cli.py init` then `export` on `0_Grorobo27_ass.FCStd`: every enabled item
   yields a file; report lists each body with kind, face, thickness.
3. Compare generated DXFs with the four hand-made ones
   (`0_Grorobo27_ass-*Plaque laterale.dxf`, `...Coin Lateral v2.dxf`, …):
   same bounding box and hole count.
4. Re-import two generated STEP files and check volume against the body.
5. GUI smoke test, per CLAUDE.md (script run by `FreeCAD.exe`, logs to a file,
   `os._exit(0)`, no `doc.save()`): addon loads, panel opens, a scripted face
   selection inside a nested sub-assembly is added and exported. Repeat the
   load check with the v26.3 build.
6. `git status` in `girafe_2027` shows only the new `.export.json` and the
   CLAUDE.md edit; the `.FCStd` is byte-identical.
