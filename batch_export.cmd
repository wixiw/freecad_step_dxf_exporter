@echo off
rem SPDX-License-Identifier: LGPL-2.1-or-later
rem SPDX-FileCopyrightText: 2026 William Lambert
rem Usage: batch_export init|export|list <file.FCStd>   (set FREECADCMD to choose the FreeCAD)
setlocal
if defined FREECADCMD goto run
for %%N in (freecadcmd.exe) do set "FREECADCMD=%%~$PATH:N"
if defined FREECADCMD goto run
for /d %%D in ("%ProgramFiles%\FreeCAD*" "%LOCALAPPDATA%\Programs\FreeCAD*") do (
    if exist "%%~D\bin\freecadcmd.exe" set "FREECADCMD=%%~D\bin\freecadcmd.exe"
)
if defined FREECADCMD goto run
echo freecadcmd.exe not found: set FREECADCMD to its path 1>&2
exit /b 1
:run
"%FREECADCMD%" "%~dp0batch_export\cli.py" -- %* <nul
exit /b %ERRORLEVEL%
