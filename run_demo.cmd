@echo off
setlocal
set "PYTHONPATH=%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" (
  set "PYEXE=%~dp0.venv\Scripts\python.exe"
) else if defined CITEFLOW_PYTHON (
  set "PYEXE=%CITEFLOW_PYTHON%"
) else (
  set "PYEXE=python"
)
echo Starting CiteFlow v2.0 Workbench at http://127.0.0.1:8790 ...
"%PYEXE%" -m citeflow.server
