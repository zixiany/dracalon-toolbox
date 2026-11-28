@echo off
cd /d "%~dp0"

rem Prefer the local venv (if dependencies were installed there), then the py
rem launcher's windowless interpreter, then pythonw, then python.
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "dracalon_gui.pyw"
    exit /b
)

where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw "dracalon_gui.pyw"
    exit /b
)

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "dracalon_gui.pyw"
    exit /b
)

python "dracalon_gui.pyw"
if errorlevel 1 pause