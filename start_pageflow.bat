@echo off
set PYTHONPATH=%~dp0src
start "" "%~dp0.venv\Scripts\pythonw.exe" -m pageflow.main
