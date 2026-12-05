# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden_imports = [
    "pyaudiowpatch",
    "keyring.backends.Windows",
    "dotenv",
    "docx",
    "PIL",
]
hidden_imports += collect_submodules("keyring.backends")
try:
    hidden_imports += collect_submodules("win32ctypes")
except Exception:
    pass

datas = collect_data_files("certifi")

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "_pytest",
        "tkinter",
        "matplotlib",
        "scipy",
        "pandas",
        "fitz",
        "pymupdf",
        "pygame",
        "IPython",
        "jupyter",
        "notebook",
        "unittest",
        "test",
        "PyQt5.QtWebEngine",
        "PyQt5.QtWebEngineCore",
        "PyQt5.QtWebEngineWidgets",
        "PyQt5.QtQml",
        "PyQt5.QtQuick",
        "PyQt5.QtQuickWidgets",
        "PyQt5.QtSql",
        "PyQt5.QtMultimedia",
        "PyQt5.QtMultimediaWidgets",
        "PyQt5.QtBluetooth",
        "PyQt5.QtNfc",
        "PyQt5.QtPositioning",
        "PyQt5.QtLocation",
        "PyQt5.QtSensors",
        "PyQt5.QtSerialPort",
        "PyQt5.QtTest",
        "PyQt5.QtXml",
        "PyQt5.QtXmlPatterns",
        "PyQt5.QtDesigner",
        "PyQt5.QtHelp",
        "PyQt5.QtOpenGL",
        "PyQt5.QtDBus",
        "PyQt5.QtNetwork",
        "PyQt5.QtPrintSupport",
        "PyQt5.QtSvg",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="LabDefense",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
