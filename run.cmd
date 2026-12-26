@echo off
setlocal
set "HERE=%~dp0"
set "PY="
if exist "%HERE%.venv\Scripts\pythonw.exe" set "PY=%HERE%.venv\Scripts\pythonw.exe"
if not defined PY if exist "%HERE%..\..\osint\.venv\Scripts\pythonw.exe" set "PY=%HERE%..\..\osint\.venv\Scripts\pythonw.exe"
if not defined PY for /f "delims=" %%I in ('where pythonw.exe 2^>nul') do if not defined PY set "PY=%%I"
if not defined PY (
  echo Python 3.12 not found. Create .venv and install requirements first.
  pause
  exit /b 1
)
start "" "%PY%" "%HERE%start.py"
