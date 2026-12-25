"""Most tests need a real sshd, run as root on Linux. Anywhere else, only the
self-check runs."""
import os
import shutil
import sys

full = sys.platform == "linux" and os.geteuid() == 0 and os.path.exists("/usr/sbin/sshd") and shutil.which("7z")
if not full:
    collect_ignore = ["test_core.py", "test_sites.py", "test_archive.py", "test_ai.py", "test_tunnel.py",
                      "test_gui.py", "test_windows_server.py"]
if sys.platform == "linux":
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.geteuid() == 0:
        os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
