# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
"""Command line, run by freecadcmd: see batch_export.cmd and batch_export.sh.

The `.FCStd` is only read; only its `.export.json` and the exported files are written.
"""

import argparse
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from batch_export import core


def describe(item):
    text = f"{'x' if item.get('enabled', True) else ' '} {item['kind']:<4} "
    text += f"{item.get('name') or item.get('label', ''):<36} {item['object']:<12} "
    if item["kind"] == "dxf":
        thickness = item.get("thickness")
        size = "" if thickness is None else f"{thickness:g} mm"
        text += f"{item.get('face', 'auto'):<8} {size:<9} "
    else:
        text += " " * 19
    return text + f"x{item.get('quantity', 1)}  {item.get('file', '')}".rstrip()


def init(doc, options):
    config = core.load_config(doc.FileName)
    if options.plates_also_step:
        config["plates_also_step"] = True
    if options.max_laser_thickness is not None:
        if options.max_laser_thickness <= 0:
            raise core.ExportError("--max-laser-thickness must be more than 0")
        config["max_laser_thickness"] = options.max_laser_thickness
    if options.subfolder_levels is not None:
        config["subfolder_levels"] = options.subfolder_levels
    config, added, skipped = core.build_config(doc, config, options.linked)
    for item in added:
        print("added  ", describe(item))
    for message in skipped:
        print("skipped", message)
    if not config["items"]:
        print("No body found: nothing written. Add parts from the FreeCAD panel instead.")
        return 1
    path = core.save_config(doc.FileName, config)
    print(f"{len(added)} added, {len(config['items'])} in {path}")
    return 0


def _existing_config(doc_path):
    path = core.config_path(doc_path)
    if not os.path.exists(path):
        raise core.ExportError(f"{path} does not exist: run init first")
    return core.load_config(doc_path)


def export(doc, options):
    config = _existing_config(doc.FileName)
    clean = options.clean
    if clean:
        for path in core.files_to_clean(doc, config):
            print("delete ", path)
    results = core.export_all(doc, config, clean=clean)
    core.save_config(doc.FileName, config)
    for result in results:
        print(describe(result.item), "|", result)
        for path in result.files:
            print("       ", path)
    errors = sum(result.status == core.ERROR for result in results)
    print(f"{len(results) - errors} exported, {errors} in error, to {core.output_dir(doc, config)}")
    return 1 if errors else 0


def list_items(doc_path):
    for item in _existing_config(doc_path)["items"]:
        print(describe(item))
    return 0


def parse(arguments):
    parser = argparse.ArgumentParser(prog="batch_export", description="DXF and STEP batch export")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function, text in (
        ("init", init, "list the bodies of the document; keeps the items already listed"),
        ("export", export, "export every enabled item"),
        ("list", None, "show the items"),
    ):
        command = commands.add_parser(name, help=text)
        command.set_defaults(function=function)
        command.add_argument("file", help="the .FCStd document")
        if name == "export":
            command.add_argument("--clean", action="store_true",
                                 help="first delete the old .dxf/.step/.stl/.3mf of the output "
                                      "subfolders")
        if name == "init":
            command.add_argument("--linked", action="store_true",
                                 help="also list the bodies of the linked documents")
            command.add_argument("--plates-also-step", action="store_true",
                                 help="also export the STEP of the plates")
            command.add_argument("--max-laser-thickness", type=float, metavar="MM",
                                 help="plates thicker than this are listed as STEP")
            command.add_argument("--subfolder-levels", type=int,
                                 choices=range(core.MAX_SUBFOLDER_LEVELS + 1),
                                 help="assembly levels turned into subfolders")
    return parser.parse_args(arguments)


def main(arguments):
    options = parse(arguments)
    try:
        path = os.path.abspath(options.file)
        if options.command == "list":
            return list_items(path)  # no need to open the document
        with core.DocumentPool() as pool:
            return options.function(pool.open(path), options)
    except core.ExportError as error:
        print("Error:", error)
        return 1
    except Exception:
        traceback.print_exc(file=sys.stdout)
        return 1


def _run():
    # freecadcmd keeps its own arguments in sys.argv; ours come after "--"
    arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    try:
        code = main(arguments)
    except SystemExit as error:  # argparse
        code = error.code or 0
    # freecadcmd neither flushes Python's output nor leaves without an explicit exit
    sys.stdout.flush()
    sys.stderr.flush()
    sys.exit(code)


# freecadcmd imports the script instead of running it, so __name__ is "cli"
if __name__ in ("__main__", "cli"):
    _run()
