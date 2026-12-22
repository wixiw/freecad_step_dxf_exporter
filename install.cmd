@echo off
rem SPDX-License-Identifier: LGPL-2.1-or-later
rem SPDX-FileCopyrightText: 2026 William Lambert
rem Links this repository into the Mod folder of every FreeCAD version, so they all use it live.
setlocal
set "HERE=%~dp0"
set "HERE=%HERE:~0,-1%"
set "FOUND="
for /d %%D in ("%APPDATA%\FreeCAD\v*") do call :link "%%~D"
if not defined FOUND (
    echo No %APPDATA%\FreeCAD\v* folder: start FreeCAD once first 1>&2
    exit /b 1
)
exit /b 0

:link
set "FOUND=1"
if exist "%~1\Mod\BatchExport" (
    echo already there: %~1\Mod\BatchExport
    exit /b 0
)
if not exist "%~1\Mod" mkdir "%~1\Mod"
mklink /J "%~1\Mod\BatchExport" "%HERE%"
exit /b 0
