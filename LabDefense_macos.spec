# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

hidden_imports = [
    "keyring.backends.macOS",
    "dotenv",
    "docx",
    "PIL",
    "pypdf",
    "sounddevice",
    "pynput.keyboard._darwin",
    "objc",
    "AppKit",
]
hidden_imports += collect_submodules("keyring.backends")
for _pkg in ("sounddevice", "pynput"):
    try:
        hidden_imports += collect_submodules(_pkg)
    except Exception:
        pass

datas = collect_data_files("certifi")
binaries = []
for _pkg in ("_sounddevice_data", "sounddevice"):
    try:
        binaries += collect_dynamic_libs(_pkg)
    except Exception:
        pass
    try:
        datas += collect_data_files(_pkg)
    except Exception:
        pass

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=binaries,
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
    [],
    exclude_binaries=True,
    name="LabDefense",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch="arm64",
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="LabDefense",
)

app = BUNDLE(
    coll,
    name="LabDefense.app",
    icon=None,
    bundle_identifier="com.basiliksys.labdefense",
    info_plist={
        "CFBundleName": "LabDefense",
        "CFBundleDisplayName": "LabDefense Copilot",
        "CFBundleShortVersionString": "1.1.6",
        "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "LabDefense використовує мікрофон для прослуховування питань та голосового диктування.",
        "NSScreenCaptureUsageDescription": "LabDefense використовує захоплення екрана для аналізу коду чи завдань на скріншоті.",
    },
)
