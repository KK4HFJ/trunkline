# PyInstaller: the window and the AI helper, side by side in one folder.
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

HERE = Path(SPECPATH)
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from trunkline import __version__  # noqa: E402

datas = [(str(ROOT / "trunkline/assets"), "trunkline/assets"), (str(HERE / "build-licenses"), "licenses")]
binaries, hidden = [], collect_submodules("keyring.backends") + collect_submodules("uvicorn") + collect_submodules("mcp.server")
for name in ("mcp", "keyring"):
    datas += copy_metadata(name)
if sys.platform == "win32":
    d, b, h = collect_all("winpty")
    datas, binaries, hidden = datas + d, binaries + b, hidden + h


def program(script, name, console):
    a = Analysis([str(HERE / script)], pathex=[str(ROOT)], datas=datas, binaries=binaries, hiddenimports=hidden,
                 excludes=["tkinter", "pytest", "PySide6.QtQuick3D", "PySide6.Qt3DCore", "PySide6.QtCharts"])
    icon = ROOT / "trunkline/assets" / ("icon.ico" if sys.platform == "win32" else "icon.png")
    return a, EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=console, icon=str(icon))


app, app_exe = program("run_app.py", "trunkline", False)
mcp, mcp_exe = program("run_mcp.py", "trunkline-mcp", True)
# PyInstaller brings all of Qt's QML side along. The terminal's web view doesn't use it.
EXTRA = re.compile(r"(^|/)Qt6?/qml/|(^|/)qml/|qtwebengine_devtools|/translations/(?!qtwebengine_locales/en-US)|(?:Qt6?|/Qt)(Quick3D|"
                   r"QuickControls|QuickDialogs|QuickEffects|QuickParticles|QuickShapes|QuickTest|QuickTimeline|QuickVectorImage|"
                   r"QuickTemplates|QuickLayouts|Labs|VirtualKeyboard|Charts|DataVis|Graphs|Pdf|Sql|Test|Sensors|Scxml|StateMachine|"
                   r"RemoteObjects|SpatialAudio|Multimedia|3D|WebEngineQuick|WebSockets|WebView)")
for a in (app, mcp):
    a.binaries = [x for x in a.binaries if not EXTRA.search(x[0].replace("\\", "/"))]
    a.datas = [x for x in a.datas if not EXTRA.search(x[0].replace("\\", "/"))]
both = COLLECT(app_exe, app.binaries, app.datas, mcp_exe, mcp.binaries, mcp.datas, name="Trunkline")
if sys.platform == "darwin":
    BUNDLE(both, name="Trunkline.app", icon=str(ROOT / "trunkline/assets/icon.png"),
           bundle_identifier="com.kk4hfj.trunkline", version=__version__,
           info_plist={"NSHighResolutionCapable": True, "LSMinimumSystemVersion": "14.0",
                       "NSHumanReadableCopyright": "Copyright 2026 Steve Spence (KK4HFJ). MIT license."})
