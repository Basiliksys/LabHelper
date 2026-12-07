# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

hidden_imports = [
    "pyaudiowpatch",
    "keyring.backends.Windows",
    "dotenv",
    "docx",
    "PIL",
    "pypdf",
]
hidden_imports += collect_submodules("keyring.backends")
for _pkg in ("win32ctypes", "proctap"):
    try:
        hidden_imports += collect_submodules(_pkg)
    except Exception:
        pass

datas = collect_data_files("certifi")
binaries = []
for _pkg in ("proctap",):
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
        "scipy.io",
        "scipy.cluster",
        "scipy.odr",
        "scipy.datasets",
    ],
    noarchive=False,
)

_DROP_BINARIES = (
    "opengl32sw.dll",
    "d3dcompiler_47.dll",
    "libegl.dll",
    "libglesv2.dll",
    "qt5network.dll",
    "qt5qml.dll",
    "qt5quick.dll",
    "qt5svg.dll",
    "qt5dbus.dll",
    "qt5websockets.dll",
    "qt5sql.dll",
    "qt5multimedia.dll",
    "pil/_avif",
    "imageformats/qwebp.dll",
    "imageformats/qtiff.dll",
    "imageformats/qtga.dll",
    "imageformats/qwbmp.dll",
    "imageformats/qicns.dll",
    "imageformats/qsvg.dll",
    "imageformats/qgif.dll",
)
a.binaries = [
    item for item in a.binaries
    if not any(drop in item[0].replace("\\", "/").lower() for drop in _DROP_BINARIES)
]
a.datas = [
    item for item in a.datas
    if "pyqt5/qt5/translations/" not in item[0].replace("\\", "/").lower()
]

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
