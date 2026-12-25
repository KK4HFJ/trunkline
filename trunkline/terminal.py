"""Terminal pane: xterm.js in a web view, wired to an SSH shell channel."""
import base64
import queue
import threading
import time
from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView

ASSETS = Path(__file__).parent / "assets"
# Leave full-screen, mouse, and paste modes that a dropped program left on.
CALM = "\x1b[?1049l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[!p"
HIGH_WATER = 1_000_000      # unread bytes before we stop reading the server


class _Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main_frame):
        return url.isLocalFile() and url.fileName() == "terminal.html"


class Bridge(QObject):
    output = Signal(str)
    pasteText = Signal(str)
    focus = Signal()
    cwdChanged = Signal(str)
    closed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.chan = None
        self.size = (80, 24)
        self.is_ready = False
        self.early = []
        self.pending = 0
        self.room = threading.Condition()
        self.outbox = None
        self.pasted = 0.0

    def attach(self, chan):
        self.chan = chan
        self.outbox = queue.Queue()
        with self.room:
            self.pending = 0
        chan.resize_pty(*self.size)
        threading.Thread(target=self._read, args=(chan,), daemon=True).start()
        threading.Thread(target=self._write, args=(chan, self.outbox), daemon=True).start()

    def detach(self):
        chan, self.chan = self.chan, None
        if self.outbox:
            self.outbox.put(None)
        with self.room:
            self.room.notify_all()
        if chan:
            chan.close()

    def show_text(self, text):
        self._emit(text.encode())

    def _emit(self, data):
        s = base64.b64encode(data).decode()
        with self.room:
            if self.is_ready:
                self.output.emit(s)
            else:
                self.early.append(s)

    def _read(self, chan):
        try:
            while data := chan.recv(32768):
                with self.room:
                    self.pending += len(data)
                    self._emit(data)
                    while self.pending > HIGH_WATER and self.chan is chan:
                        self.room.wait(1)
        except OSError:
            pass
        except RuntimeError:                     # the tab was closed under us
            return
        try:
            self.closed.emit(chan)
        except RuntimeError:
            pass

    def _write(self, chan, box):
        while (text := box.get()) is not None:
            try:
                chan.sendall(text.encode())
            except OSError:
                return

    def send(self, text):
        if self.chan:
            self.outbox.put(text)

    # Called from the page.
    @Slot()
    def ready(self):
        with self.room:
            self.is_ready = True
            early, self.early = self.early, []
            for s in early:
                self.output.emit(s)

    @Slot(str)
    def input(self, text):
        self.send(text)

    @Slot(int)
    def ack(self, n):
        with self.room:
            self.pending = max(0, self.pending - n)
            self.room.notify_all()

    @Slot(int, int)
    def resize(self, cols, rows):
        self.size = (max(cols, 2), max(rows, 1))
        if self.chan:
            try:
                self.chan.resize_pty(*self.size)
            except Exception:
                pass

    @Slot(str)
    def copy(self, text):
        QGuiApplication.clipboard().setText(text)

    @Slot()
    def paste(self):
        now = time.monotonic()
        if now - self.pasted < 0.3:              # one paste per click or key press
            return
        self.pasted = now
        # Escape codes in pasted text could end the paste early and run as typing.
        self.pasteText.emit(QGuiApplication.clipboard().text().replace("\x1b", ""))

    @Slot(str)
    def cwd(self, path):
        self.cwdChanged.emit(path)


class Terminal(QWebEngineView):
    def __init__(self, title, session=None, parent=None):
        super().__init__(parent)
        self.title, self.remote, self.session = title, session is not None, session
        self.started = time.monotonic()
        self.pid = self.at = None                # the shell on the server, and its folder when last seen
        self.reports = self.looking = False      # it says itself which folder it is in; being asked now
        self.quiet = QTimer(self, singleShot=True, interval=250)     # the output has stopped for a moment
        self.setPage(_Page(self))
        self.bridge = Bridge(self)
        self.bridge.output.connect(self._said)
        channel = QWebChannel(self)
        channel.registerObject("bridge", self.bridge)
        self.page().setWebChannel(channel)
        f = QFile(":/qtwebchannel/qwebchannel.js")
        f.open(QIODevice.OpenModeFlag.ReadOnly)
        script = QWebEngineScript()
        script.setSourceCode(bytes(f.readAll()).decode())
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        self.page().scripts().insert(script)
        self.bridge.closed.connect(self._ended)
        self.setUrl(QUrl.fromLocalFile(str(ASSETS / "terminal.html")))

    ended = Signal(object)

    def live(self):
        return self.bridge.chan is not None

    def start(self, chan):
        self.started = time.monotonic()
        self.bridge.attach(chan)

    def stop(self, why=""):
        self.bridge.detach()
        if why:
            self.bridge.show_text(f"{CALM}\r\n[{why}]\r\n")

    @Slot(str)
    def _said(self, _):
        if self.pid:
            self.quiet.start()

    def take_focus(self):
        self.setFocus()
        self.bridge.focus.emit()

    def _ended(self, chan):
        if chan is self.bridge.chan:             # not one we closed ourselves
            self.ended.emit(self)
