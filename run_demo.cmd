@echo off
setlocal
set "PYTHONPATH=%~dp0"
if not defined CITEFLOW_USE_PERSISTENT_STORE set "CITEFLOW_USE_PERSISTENT_STORE=1"
if exist "%~dp0.venv\Scripts\python.exe" (
  set "PYEXE=%~dp0.venv\Scripts\python.exe"
) else if defined CITEFLOW_PYTHON (
  set "PYEXE=%CITEFLOW_PYTHON%"
) else (
  set "PYEXE=python"
)
echo Starting CiteFlow v3.0 Workbench (SQLite WAL + FTS5) at http://127.0.0.1:8790 ...
"%PYEXE%" -m citeflow.cli serve
