# PyInstaller spec. Build with:  pyinstaller --noconfirm opendive.spec
#   macOS   -> dist/OpenDive.app   (then packaging/macos/make_dmg.sh)
#   Windows -> dist/OpenDive/      (then packaging/windows/OpenDive.iss with Inno Setup)
# The app is windowed: no terminal window opens.
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH)
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "opendive" / "__init__.py").read_text()).group(1)
ASSETS = ROOT / "packaging" / "assets"

# pynput picks its backend at runtime, so name it explicitly (collect_submodules skips backends
# that can't be imported on the build machine, e.g. without a display)
_PYNPUT = {"darwin": "darwin", "win32": "win32"}.get(sys.platform, "xorg")
hidden = collect_submodules("pynput") + [
    f"pynput.keyboard._{_PYNPUT}", f"pynput.mouse._{_PYNPUT}", f"pynput._util.{_PYNPUT}",
    "opendive.brains.claude_brain", "opendive.brains.local_brain",
]
if sys.platform == "win32":
    hidden += ["pyttsx3.drivers", "pyttsx3.drivers.sapi5", "comtypes.stream"]

datas = collect_data_files("faster_whisper") + [
    (str(ROOT / "opendive" / "tray.png"), "opendive"),
]
for extra in ("THIRD_PARTY_NOTICES.txt", "LICENSE.txt"):
    if (ROOT / extra).exists():
        datas.append((str(ROOT / extra), "."))
# Speech model shipped inside the app so voice works offline on first launch
# (scripts/fetch_models.py downloads it before the build).
model_dir = ROOT / "models" / "faster-whisper-base"
if (model_dir / "model.bin").exists():
    datas.append((str(model_dir), "models/faster-whisper-base"))

binaries = collect_dynamic_libs("ctranslate2")

# Qt is huge; OpenDive only needs Core/Gui/Widgets. Leaving the rest out cuts the download by ~60%.
QT_EXCLUDES = [f"PySide6.{m}" for m in (
    "QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "QtWebChannel", "QtWebSockets",
    "QtQml", "QtQuick", "QtQuick3D", "QtQuickWidgets", "QtQuickControls2", "Qt3DCore", "Qt3DRender",
    "Qt3DExtras", "Qt3DInput", "Qt3DLogic", "Qt3DAnimation", "QtCharts", "QtDataVisualization",
    "QtGraphs", "QtMultimedia", "QtMultimediaWidgets", "QtSpatialAudio", "QtPdf", "QtPdfWidgets",
    "QtSql", "QtTest", "QtDesigner", "QtHelp", "QtBluetooth", "QtNfc", "QtPositioning", "QtLocation",
    "QtSensors", "QtSerialPort", "QtSerialBus", "QtRemoteObjects", "QtScxml", "QtStateMachine",
    "QtTextToSpeech", "QtVirtualKeyboard", "QtOpenGL", "QtOpenGLWidgets", "QtSvgWidgets", "QtUiTools",
    "QtHttpServer", "QtConcurrent", "QtXml", "QtNetworkAuth", "QtAxContainer",
)]

a = Analysis(
    [str(ROOT / "opendive" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    # mouseinfo is an optional pyautogui helper that needs tkinter (exits on Linux without it)
    excludes=["tkinter", "mouseinfo", "matplotlib", "IPython", "pytest"] + QT_EXCLUDES,
)
# drop Qt translation files and QML plugins that sneak in as data
a.datas = [d for d in a.datas if not re.search(r"(Qt6?/translations|/qml/|Qt6?/resources/qtwebengine)", d[0].replace("\\", "/"))]

pyz = PYZ(a.pure)

version_file = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    nums = tuple(int(x) for x in (VERSION.split(".") + ["0", "0", "0"])[:4])
    version_file = VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "OpenDive"),
                StringStruct("FileDescription", "OpenDive"),
                StringStruct("FileVersion", VERSION),
                StringStruct("ProductName", "OpenDive"),
                StringStruct("ProductVersion", VERSION),
                StringStruct("OriginalFilename", "OpenDive.exe"),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="OpenDive",
    console=False,                       # no terminal window
    icon=str(ASSETS / ("OpenDive.ico" if sys.platform == "win32" else "OpenDive.icns")),
    version=version_file,
    target_arch=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="OpenDive")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="OpenDive.app",
        icon=str(ASSETS / "OpenDive.icns"),
        bundle_identifier="dev.opendive.app",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "OpenDive",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,              # lives in the menu bar, no Dock icon
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "OpenDive listens so you can talk to it.",
            "NSAppleEventsUsageDescription": "OpenDive controls apps on your behalf when you ask it to.",
        },
    )
