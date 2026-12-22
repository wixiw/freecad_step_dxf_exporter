#!/bin/sh
# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 William Lambert
# Links this repository into the Mod folder of every FreeCAD found, so they all use it live.
here=$(dirname "$(readlink -f "$0")")
found=0
for data in "${XDG_DATA_HOME:-$HOME/.local/share}"/FreeCAD "${XDG_DATA_HOME:-$HOME/.local/share}"/FreeCAD/v* \
            "$HOME/snap/freecad/common" "$HOME/.var/app/org.freecad.FreeCAD/data/FreeCAD"; do
    [ -d "$data" ] || continue
    found=1
    link="$data/Mod/BatchExport"
    if [ -e "$link" ] || [ -L "$link" ]; then
        echo "already there: $link"
        continue
    fi
    mkdir -p "$data/Mod" && ln -s "$here" "$link" && echo "installed: $link"
done
[ "$found" = 1 ] || { echo "no FreeCAD user folder found; start FreeCAD once first" >&2; exit 1; }
