@echo off
rem Abre o JARVIS. Opcoes: run.bat --text  (terminal)   run.bat --check
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo O JARVIS ainda nao foi instalado. De dois cliques no setup.bat primeiro.
    pause
    exit /b 1
)
if not "%~1"=="" (
    ".venv\Scripts\python.exe" main.py %*
    pause
    exit /b
)
start "" ".venv\Scripts\pythonw.exe" main.py
