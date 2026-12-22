#!/bin/sh
# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
# Usage: batch_export.sh init|export|list <file.FCStd>   (set FREECADCMD to choose the FreeCAD)
here=$(dirname "$(readlink -f "$0")")
if [ -z "$FREECADCMD" ]; then
    for name in freecadcmd FreeCADCmd freecad.cmd; do
        FREECADCMD=$(command -v "$name") && break
    done
fi
if [ -z "$FREECADCMD" ]; then
    echo "freecadcmd not found: set FREECADCMD to its path" >&2
    exit 1
fi
# The output goes through a pipe: the FreeCAD snap may not write to a file it inherits, and then
# does nothing at all while still returning 0. The exit code comes back on descriptor 3.
code=$({ { "$FREECADCMD" "$here/batch_export/cli.py" -- "$@" </dev/null 2>&1 3>&- 4>&-
           echo $? >&3; } | cat >&4; } 3>&1) 4>&1
exit "$code"
