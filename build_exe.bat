@echo off
setlocal
python -m PyInstaller --clean --noconfirm LabDefense.spec
if errorlevel 1 (
    echo [ERROR] Build failed.
    exit /b 1
)
echo [OK] Built dist\LabDefense.exe
