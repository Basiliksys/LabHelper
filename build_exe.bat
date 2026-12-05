@echo off
setlocal
set "PY_CMD=python"
if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
"%PY_CMD%" -m PyInstaller --clean --noconfirm LabDefense.spec
if errorlevel 1 (
    echo [ERROR] Build failed.
    exit /b 1
)
echo [OK] Built dist\LabDefense.exe
