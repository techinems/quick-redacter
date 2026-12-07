# PyInstaller spec for the macOS app bundle.  Build with scripts/build_macos_app.sh
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

# Leave out every Qt module that can talk to a network (or that we don't use),
# so the shipped app physically lacks networking code beyond the OS itself.
EXCLUDES = [
    "PySide6.QtNetwork", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.QtMultimedia", "PySide6.QtPositioning",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtSql", "PySide6.QtDBus",
    "tkinter", "urllib3", "requests", "http.server", "xmlrpc", "ftplib", "smtplib",
    "pymupdf4llm", "pymupdf_layout",
]

a = Analysis(
    [os.path.join(ROOT, "scripts", "launcher.py")],
    pathex=[ROOT],
    excludes=EXCLUDES,
    noarchive=False,
)
# The TUIO touch plugin listens on UDP and is the only thing pulling in
# QtNetwork; drop both so the bundle contains no Qt networking at all.
_DROP = ("QtNetwork", "libqtuiotouchplugin")
a.binaries = [b for b in a.binaries if not any(d in b[0] for d in _DROP)]
a.datas = [d for d in a.datas if not any(x in d[0] for x in _DROP)]

pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Quick Redacter",
          console=False, argv_emulation=False, target_arch=None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Quick Redacter")
app = BUNDLE(
    coll,
    name="Quick Redacter.app",
    bundle_identifier="com.techinems.quickredacter",
    version="0.1.0",
    info_plist={
        "CFBundleDisplayName": "Quick Redacter",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
        "NSHumanReadableCopyright": "Copyright 2026 Tech in EMS, Inc. Licensed under AGPL-3.0.",
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "PDF Document",
            "CFBundleTypeRole": "Editor",
            "LSHandlerRank": "Alternate",
            "LSItemContentTypes": ["com.adobe.pdf"],
        }],
    },
)
