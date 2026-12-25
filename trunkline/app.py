"""The window: two panes, a terminal, and the connection."""
import os
import secrets
import shlex
import sys
import threading
import time

import paramiko
from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
                               QProgressBar, QPushButton, QSpinBox, QSplitter,
                               QTabBar, QTabWidget, QToolBar, QToolButton, QVBoxLayout,
                               QWidget)

from . import TAGLINE, __version__, aiconfig, aihost, aitunnel, archive, core, editing, shortcut, sites, work
from .aipanel import ApprovalBar, SetupDialog
from .editpanel import Edits
from .localshell import LocalShell, shells
from .panes import Pane, message, nice_size
from .terminal import ASSETS, Terminal

STORE = {"win32": "Windows Credential Manager", "darwin": "the macOS Keychain"}.get(
    sys.platform, "the system keyring")
B, I = QMessageBox.StandardButton, QMessageBox.Icon
HOME = "https://github.com/KK4HFJ/trunkline"


# One per server, on its tabs and in the panes' lists. The name is always there too.
COLORS = ("#2f7de1", "#e07b1a", "#2e9e4f", "#a24bd1", "#d13b4b", "#12a3a3", "#b89400", "#7a7f87")


def dot(color):
    p = QPixmap(16, 16)
    p.fill(Qt.GlobalColor.transparent)
    q = QPainter(p)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    q.setPen(Qt.PenStyle.NoPen)
    q.setBrush(QColor(color))
    q.drawEllipse(3, 3, 10, 10)
    q.end()
    return QIcon(p)


class ConnectDialog(QDialog):
    def __init__(self, parent=None, site=None, error="", password=None, keep=False, save=True):
        super().__init__(parent)
        self.setWindowTitle("Connect")
        self.list = QListWidget()
        self.list.setAccessibleName("Saved sites")
        self.list.currentRowChanged.connect(self.pick)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        self.remove = QPushButton("Remove site…", autoDefault=False)
        self.remove.clicked.connect(self.drop)
        left = QVBoxLayout()
        left.addWidget(QLabel("Saved sites"))
        left.addWidget(self.list, 1)
        left.addWidget(self.remove)

        self.host, self.user = QLineEdit(), QLineEdit()
        self.port = QSpinBox(minimum=1, maximum=65535, value=22)
        self.password = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.key = QLineEdit(placeholderText="Optional")
        browse = QPushButton("Browse…", autoDefault=False)
        browse.clicked.connect(self.find_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(browse)
        self.save = QCheckBox("Save this site", checked=True)
        self.keep = QCheckBox(f"Remember the password in {STORE}")
        if not sites.store_ok():
            self.keep.setEnabled(False)
            self.keep.setText("Can't remember passwords: no system password store found")
        form = QFormLayout()
        self.name = QLineEdit(placeholderText="Optional, such as: Workshop Pi", maxLength=40)
        self.filled = ""
        # A saved name must not follow along when the address becomes another server's.
        self.host.textEdited.connect(
            lambda _: self.name.clear() if self.filled and self.name.text() == self.filled else None)
        note = QLabel("Just a label, so you can tell your servers apart. Trunkline always "
                      "connects to the host or IP address above. Leave it empty to show "
                      "the server's own name.",
                      wordWrap=True)
        form.addRow("Host or IP address", self.host)
        form.addRow("Port", self.port)
        form.addRow("User", self.user)
        form.addRow("Password", self.password)
        form.addRow("Key file", key_row)
        form.addRow("Label", self.name)
        form.addRow("", note)
        form.addRow("", self.save)
        form.addRow("", self.keep)
        self.error = QLabel(error, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.error.setStyleSheet("color:#c0392b")
        self.error.setVisible(bool(error))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setAutoDefault(False)
        self.ok = buttons.addButton("Connect", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        right = QVBoxLayout()
        right.addWidget(self.error)
        right.addLayout(form)
        right.addStretch(1)
        right.addWidget(buttons)
        row = QHBoxLayout(self)
        row.addLayout(left, 2)
        row.addLayout(right, 3)
        self.resize(760, 420)
        self.offer_key = True
        self.load()
        if site:
            self.fill(site)
            if password is not None:             # a second try keeps what was typed
                self.password.setText(password)
                self.keep.setChecked(keep and self.keep.isEnabled())
                self.save.setChecked(save)
            self.password.setFocus()
            self.password.selectAll()
        else:
            self.host.setFocus()

    def load(self):
        self.sites = sites.load_sites()
        self.list.clear()
        self.list.addItems([s.shown for s in self.sites])
        self.remove.setEnabled(bool(self.sites))

    def pick(self, i):
        if 0 <= i < len(self.sites):
            self.fill(self.sites[i])

    def fill(self, s):
        self.host.setText(s.host)
        self.name.setText(s.name)
        self.filled = s.name
        self.port.setValue(s.port)
        self.user.setText(s.user)
        self.key.setText(s.key_file)
        self.offer_key = s.offer_key
        saved = sites.get_secret(s) or ""
        self.password.setText(saved)
        self.keep.setChecked(bool(saved))

    def drop(self):
        i = self.list.currentRow()
        if i >= 0 and message(self, "Remove site", f"Remove {self.sites[i].shown} and its saved "
                              "password from this computer?", I.Question, B.Yes | B.Cancel,
                              B.Cancel) == B.Yes:
            sites.drop_site(self.sites[i])
            self.load()

    def find_key(self):
        f, _ = QFileDialog.getOpenFileName(self, "Private key", str(sites.key_path().parent))
        if f:
            self.key.setText(f)

    def accept(self):
        if not self.host.text().strip() or not self.user.text().strip():
            self.error.setText("Enter a host and a user name.")
            self.error.show()
            return
        super().accept()

    def site(self):
        return sites.Site(self.host.text().strip(), self.port.value(),
                          self.user.text().strip(), self.key.text().strip(), self.offer_key,
                          "".join(c for c in self.name.text() if c.isprintable()).strip())


class CompressDialog(QDialog):
    def __init__(self, parent, fs, paths):
        super().__init__(parent)
        self.setWindowTitle("Compress or encrypt")
        first = fs.basename(paths[0])
        self.name = QLineEdit(first if len(paths) == 1 else "Archive")
        self.format = QComboBox()
        self.format.addItems([".zip", ".tar.gz"])
        row = QHBoxLayout()
        row.addWidget(self.name, 1)
        row.addWidget(self.format)
        self.password = QLineEdit(echoMode=QLineEdit.EchoMode.Password, placeholderText="Optional")
        self.again = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.hint = QLabel(wordWrap=True)
        self.hint.setMinimumHeight(self.fontMetrics().lineSpacing() * 4)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignTop)
        form = QFormLayout(self)
        form.addRow("Archive name", row)
        form.addRow("Password", self.password)
        form.addRow("Type it again", self.again)
        form.addRow(self.hint)
        self.box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.box.addButton("Compress", QDialogButtonBox.ButtonRole.AcceptRole)
        self.box.accepted.connect(self.accept)
        self.box.rejected.connect(self.reject)
        form.addRow(self.box)
        if fs.remote and fs.windows:
            self.format.removeItem(1)
        self.fs = fs
        for sig in (self.name.textChanged, self.password.textChanged, self.again.textChanged,
                    self.format.currentIndexChanged):
            sig.connect(lambda _: self.check())
        self.resize(460, 0)
        self.check()

    def check(self):
        zip_ = self.format.currentText() == ".zip"
        for w in (self.password, self.again):
            w.setEnabled(zip_)
            if not zip_ and w.text():
                w.clear()
        pw = self.password.text()
        match = pw == self.again.text()
        if pw and not match:
            t = "The two passwords don't match yet."
        elif pw:
            t = ("Encrypted with AES-256. File names inside stay readable. The other end needs "
                 "7-Zip, WinZip, or Trunkline. A lost password can't be recovered.")
        elif zip_ and self.fs.remote:
            t = "The files come through this computer. For a big folder, .tar.gz runs on the server." \
                if not self.fs.windows else "The files come through this computer."
        elif zip_:
            t = "Add a password to encrypt it."
        else:
            t = "Runs on the server." if self.fs.remote else "Can't be encrypted. Choose .zip for that."
        self.hint.setText(t)
        self.ok.setText("Encrypt" if pw else "Compress")
        self.ok.setEnabled(bool(self.name.text().strip()) and match)

    def file_name(self):
        name, end = self.name.text().strip(), self.format.currentText()
        return name if name.lower().endswith(end) else name + end


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Trunkline")
        self.sessions, self.now = [], None       # every login, and the one used last
        self.busy = 0
        self.net, self.xfer = work.pool("net"), work.pool("transfer")
        self.running = {}                        # each job's cancel event, and the logins it uses

        self.left, self.right = Pane(), Pane()
        self.active = self.left
        for p in (self.left, self.right):
            p.focused.connect(self.set_active)
            p.moved.connect(self.set_active)
            p.copyWanted.connect(self.copy_from)
            p.moveWanted.connect(lambda p: self.copy_from(p, move=True))
            p.cdHere.connect(self.cd)
            p.archiveWanted.connect(self.archive)
            p.status.connect(lambda t: self.statusBar().showMessage(t, 8000))
            p.view.dropped.connect(lambda src, paths, p=p: self.drop(p, src, paths))
            p.clipCopy.connect(self.clip_copy)
            p.clipPaste.connect(self.clip_paste)
            p.editWanted.connect(lambda p, path: self.edits.open(p, path))
            p.editorWanted.connect(lambda: self.edits.choose())
            p.use_editor = lambda path: self.edits.chosen() and editing.notepad_opens(path)
        self.clip = None                         # (mark, fs, paths) from Copy in a pane

        self.files = QSplitter(Qt.Orientation.Horizontal, childrenCollapsible=False)
        self.files.addWidget(self.left)
        self.files.addWidget(self.right)
        self.tabs = QTabWidget(tabsClosable=True, movable=True, documentMode=True)
        self.tabs.tabCloseRequested.connect(lambda i: self.close_tab(self.tabs.widget(i)))
        self.tabs.currentChanged.connect(self.tab_changed)
        plus = QToolButton(text="+", autoRaise=True, toolTip="New terminal")
        plus.setAccessibleName("New terminal")
        plus.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        plus.setStyleSheet("QToolButton{font-size:18px;padding:0 10px}QToolButton::menu-indicator{image:none}")
        menu = QMenu(plus)
        menu.aboutToShow.connect(lambda: self.fill_menu(menu))
        plus.setMenu(menu)
        self.tabs.setCornerWidget(plus)
        self.split = QSplitter(Qt.Orientation.Vertical, childrenCollapsible=False)
        self.split.addWidget(self.files)
        self.split.addWidget(self.tabs)
        self.split.setSizes([420, 330])
        self.approvals = ApprovalBar()
        middle, box = QWidget(), QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.approvals)
        box.addWidget(self.split, 1)
        middle.setLayout(box)
        self.setCentralWidget(middle)
        self.ai = aihost.Host(self.ai_ask, self.ai_show, self.ai_state,
                              lambda: work.on_gui(lambda: (self.left.refresh(), self.right.refresh())))
        self.ai_tab, self.tunnels = None, []

        self.make_menus()
        for key, fn in (("Ctrl+PgDown", lambda: self.step_tab(1)), ("Ctrl+PgUp", lambda: self.step_tab(-1)),
                        ("Ctrl+Shift+T", self.new_like_current)):
            QShortcut(QKeySequence(key), self, fn)

        self.bar = QProgressBar(maximumWidth=220, maximum=1000)
        self.stop = QPushButton("Cancel transfers")
        self.stop.clicked.connect(lambda: [c.set() for c in self.running])
        self.note = QLabel(textFormat=Qt.TextFormat.PlainText)
        for w in (self.note, self.bar, self.stop):
            self.statusBar().addPermanentWidget(w)
        self.settings = QSettings("Trunkline", "Trunkline")
        self.edits = Edits(self)
        self.statusBar().addPermanentWidget(self.edits.button)
        self.ai_light = QLabel("AI access is ON")
        self.ai_light.setStyleSheet("color:white;background:#a85d00;font-weight:bold;padding:1px 8px;border-radius:3px")
        self.ai_light.hide()
        self.statusBar().addPermanentWidget(self.ai_light)
        self.show_jobs()
        self.buttons()
        self.resize(1180, 800)
        if g := self.settings.value("geometry"):
            self.restoreGeometry(g)
        if self.settings.value("split", "true") in (False, "false"):
            self.split_box.setChecked(False)
        QApplication.instance().focusChanged.connect(self.focus_moved)
        self.left.go(None)
        self.right.go(None)
        self.new_local()

    def make_menus(self):
        """No Alt+letter shortcuts, and keys only as hints after a tab: a key that belongs to
        a menu would be taken from the shell in the terminal."""
        A = lambda text, fn, tip="": QAction(text, self, triggered=lambda _=False: fn(), toolTip=tip)
        self.a_connect = A("Connect…", self.ask_connect)
        self.a_disconnect = A("Disconnect", self.disconnect_)
        self.a_key = A("Set up key login…", self.key_login)
        self.a_copy = A("Copy to other pane", lambda: self.copy_from(self.active), "Ctrl+Enter")
        self.a_move = A("Move to other pane", lambda: self.copy_from(self.active, move=True), "Ctrl+Shift+Enter")
        self.a_ai = A("Turn on AI access", self.ai_toggle)
        self.a_stop = A("Stop AI access", self.ai_toggle)
        self.a_stop.setVisible(False)
        self.a_about = A("About Trunkline", self.about)
        self.follow = QAction("Pane follows terminal", self, checkable=True, checked=True)
        self.follow.triggered.connect(self.follow_clicked)
        self.split_box = QAction("Terminal", self, checkable=True, checked=True)
        self.split_box.toggled.connect(self.set_split)
        self.menus = {}
        for name, fill in (("Connections", self.fill_connections), ("Files", self.fill_files),
                           ("Terminal", self.fill_terminal), ("View", self.fill_view), ("AI", self.fill_ai),
                           ("Help", self.fill_help)):
            m = self.menus[name] = self.menuBar().addMenu(name)
            m.setToolTipsVisible(True)
            m.aboutToShow.connect(lambda m=m, fill=fill: (m.clear(), fill(m)))
            fill(m)                                  # a Mac shows no menu that starts out empty
        bar = QToolBar("Main", movable=False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        bar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)    # or a right click could hide it
        bar.addActions([self.a_connect, self.a_disconnect])
        bar.addSeparator()
        bar.addActions([self.a_copy, self.a_move])
        bar.addSeparator()
        bar.addAction(self.a_stop)
        self.addToolBar(bar)

    def fill_connections(self, m):
        m.addAction(self.a_connect)
        here = {s.id for s in self.sessions}
        for site in sites.load_sites():
            if site.id not in here:
                m.addAction(f"Connect to {site.name or site.id}".replace("&", "&&"),
                            lambda site=site: self.connect_saved(site)).setEnabled(not self.busy)
        if self.sessions:
            m.addSeparator()
        for s in self.sessions:
            m.addAction(dot(s.color), f"Disconnect {self.short(s)}".replace("&", "&&"), lambda s=s: self.disconnect_(s))
        m.addSeparator()
        m.addActions([self.a_key])
        m.addSeparator()
        m.addAction("Quit", self.close).setMenuRole(QAction.MenuRole.QuitRole)

    def fill_files(self, m):
        p = self.active
        n = len(p.entries())
        m.addAction(f"{self.short(p.session) if p.session else 'This computer'}: "
                    f"{n or 'nothing'} selected".replace("&", "&&")).setEnabled(False)
        m.addSeparator()
        p.fill(m)

    def fill_terminal(self, m):
        self.fill_menu(m)
        m.addSeparator()
        more = self.tabs.count() > 1
        m.addAction("Another like this one\tCtrl+Shift+T", self.new_like_current)
        m.addAction("Next tab\tCtrl+PgDn", lambda: self.step_tab(1)).setEnabled(more)
        m.addAction("Previous tab\tCtrl+PgUp", lambda: self.step_tab(-1)).setEnabled(more)
        m.addSeparator()
        self.follow.setToolTip("When you cd in a server's terminal, the file pane showing that server goes along.")
        m.addAction(self.follow)

    def fill_view(self, m):
        self.split_box.setToolTip("Checked: terminals below the files. Unchecked: the files fill the window, and each "
                                  "terminal is a full-size tab next to them.")
        m.addAction(self.split_box)
        m.addSeparator()
        m.addAction("Refresh both panes", lambda: (self.left.refresh(), self.right.refresh()))

    def fill_ai(self, m):
        m.addAction(self.a_ai)
        m.addSeparator()
        m.addAction("AI setup…", lambda: SetupDialog(self, self.site).exec())

    def fill_help(self, m):
        m.addAction("Trunkline on the web", lambda: QDesktopServices.openUrl(QUrl(HOME)))
        m.addAction("Report a problem", lambda: QDesktopServices.openUrl(QUrl(HOME + "/issues")))
        m.addSeparator()
        m.addAction(self.a_about)
        self.a_about.setMenuRole(QAction.MenuRole.AboutRole)

    def connect_saved(self, site):
        """One click for a saved server. A login that needs something asks for it."""
        password = sites.get_secret(site) or ""
        self.connect_to(site, password, keep=bool(password))

    def about(self):
        message(self, "About Trunkline", f"Trunkline {__version__}\n\n{TAGLINE}\n\n"
                "Copyright 2026 Steve Spence (KK4HFJ). MIT license.\n\n"
                "Built with Python, Qt for Python (LGPL), Paramiko (LGPL), and xterm.js (MIT).", I.NoIcon)

    # -- AI access
    def ai_toggle(self):
        if self.ai.on():
            return self.ai_off("You turned AI access off")
        saved = aiconfig.load().get("tunnels", {})
        wanted = {s.id: saved[s.id] for s in self.sessions if s.id in saved}
        try:
            self.ai.start(wanted)
        except Exception as e:
            return message(self, "AI access", f"Couldn't turn it on: {e}\n\nIf another Trunkline window has it on, "
                           f"turn it off there. Otherwise something else is using port {aiconfig.PORT}.")
        self.a_ai.setText("Stop AI access")
        self.a_stop.setVisible(True)
        self.ai_light.show()
        where = ", ".join(s.label for s in self.sessions) or "this computer only"
        self.ai_show(f"AI access is on: {where}. Changes and commands will ask you first.\n")
        for s in self.sessions:
            if s.id in wanted:
                self.open_tunnel(s, wanted[s.id])

    def open_tunnel(self, session, address):
        stop, port, target = self.ai.stop_flag, aiconfig.load()["port"], self.ai.tunnel_ports[session.id]

        def done(tunnel):
            if stop.is_set():                        # turned off while it was opening
                return work.run(session.net, tunnel.close)
            self.tunnels.append((session, tunnel))
            self.ai_light.setText("AI access is ON, with tunnel")
            self.ai_show(f"n8n on {session.label} can reach Trunkline at http://{address}:{port}/mcp\n")

        def failed(e):
            if not stop.is_set():
                self.ai_show(f"The tunnel for n8n isn't open: {e}\n")
                message(self, "n8n tunnel", f"The tunnel for n8n isn't open.\n\n{e}\n\n"
                        "AI access still works from this computer.")
        work.run(session.net, lambda: aitunnel.Tunnel(session, address, port, target), done, failed)

    def ai_off(self, why):
        if self.ai.on():
            self.ai.stop()
            for session, tunnel in self.tunnels:
                work.run(session.net, tunnel.close)
            self.tunnels = []
            self.ai_light.setText("AI access is ON")
            self.a_ai.setText("Turn on AI access")
            self.a_stop.setVisible(False)
            self.ai_light.hide()
            self.ai_show(f"AI access is off. {why}.\n")
            self.statusBar().showMessage(f"AI access is off. {why}.", 8000)

    def ai_show(self, text):
        """Write to the AI's own tab. Callable from any thread. Takes plain text only."""
        def put():
            if self.ai_tab is None or self.ai_tab not in self.terms():
                self.ai_tab = self.add_tab("AI activity")
            self.ai_tab.bridge.show_text(text.replace("\n", "\r\n"))
        work.on_gui(put)

    def ai_state(self):
        got, ev = {}, threading.Event()

        def look():
            try:
                got.update(sessions=list(self.sessions),
                           roots=[(p.session, p.path) for p in (self.left, self.right) if p.ready()])
            finally:
                ev.set()
        work.on_gui(look)
        if not ev.wait(10):
            raise OSError("Trunkline's window isn't responding")
        return got

    def ai_ask(self, req, stop):
        """Called on a worker thread. Waits for a click, a stop, or the time limit."""
        got, ev = [None], threading.Event()

        def reply(answer):
            got[0] = answer
            ev.set()
        work.on_gui(lambda: self.approvals.add(req, reply))
        until = time.monotonic() + aihost.WAIT
        while not ev.wait(0.1):
            if stop.is_set() or time.monotonic() > until:
                work.on_gui(lambda: self.approvals.drop(req))
                return None
        return got[0]

    # -- tabs
    def terms(self, remote=None):
        ws = (self.tabs.widget(i) for i in range(self.tabs.count()))
        return [w for w in ws if isinstance(w, Terminal) and remote in (None, w.remote)]

    @property
    def term(self):
        """The remote terminal in use, or whichever terminal there is."""
        now = self.tabs.currentWidget()
        live = [t for t in self.terms(True) if t.live()]
        return now if now in live else (live or self.terms() or [None])[0]

    def add_tab(self, title, session=None):
        names, base, n = {t.title for t in self.terms()}, title, 2
        while title in names:
            title, n = f"{base} ({n})", n + 1
        t = Terminal(title, session)
        t.ended.connect(self.shell_ended)
        i = self.tabs.addTab(t, title.replace("&", "&&"))
        if session:
            # Only here: a local terminal can be logged in to some other host.
            t.bridge.cwdChanged.connect(lambda path: self.follow_cwd(t, path, True))
            t.quiet.timeout.connect(lambda: self.look(t))
            self.tabs.setTabIcon(i, dot(session.color))
            self.tabs.setTabToolTip(i, session.label)
        return t

    def show_tab(self, t):
        self.tabs.setCurrentWidget(t)
        t.take_focus()
        if t.session in self.sessions:
            self.use(t.session)

    def new_local(self, folder=None, name=None, command=None):
        if command is None:
            found = shells()
            if not found:
                return self.statusBar().showMessage("No shell was found on this computer", 8000)
            name, command = found[0]
        t = self.add_tab(f"Local: {name}")
        try:
            t.start(LocalShell(command, folder))
        except Exception as e:
            t.stop(f"Couldn't start {name}: {e}")
        if folder or self.tabs.count() > 1:
            self.show_tab(t)

    def new_remote(self, session=None, folder=None):
        session = session or self.session
        if session is None:
            return

        def done(chan):
            if session not in self.sessions:
                return chan.close()
            t = self.add_tab(self.short(session), session)
            t.start(chan)
            self.watch(t)
            self.show_tab(t)
            if folder:
                self.cd_in(t, folder)
        work.run(session.net, session.shell, done,
                 lambda e: message(self, "New terminal", f"The server wouldn't open another terminal: {e}"))

    def new_like_current(self):
        now = self.tabs.currentWidget()
        if isinstance(now, Terminal) and now.session in self.sessions:
            self.new_remote(now.session)
        else:
            self.new_local()

    def close_tab(self, t):
        if t is self.files:
            return
        t.stop()
        self.tabs.removeTab(self.tabs.indexOf(t))
        t.deleteLater()

    def step_tab(self, by):
        if n := self.tabs.count():
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + by) % n)
            self.tab_changed(self.tabs.currentIndex())

    def tab_changed(self, i):
        w = self.tabs.widget(i)
        if isinstance(w, Terminal):
            w.take_focus()
            if w.session in self.sessions:
                self.use(w.session)
        elif w is self.files:
            self.active.view.setFocus()

    def set_split(self, on):
        """Move the file panes between the top half and a tab of their own."""
        if on:
            self.split.insertWidget(0, self.files)
            self.files.show()
            self.split.setSizes([420, 330])
        else:
            self.tabs.insertTab(0, self.files, "Files")
            for side in (QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide):
                self.tabs.tabBar().setTabButton(0, side, None)
            self.tabs.setCurrentIndex(0)

    def buttons(self):
        s = self.session
        self.a_connect.setEnabled(not self.busy)
        self.a_disconnect.setEnabled(s is not None)
        self.a_disconnect.setText(f"Disconnect {self.short(s)}" if len(self.sessions) > 1 else "Disconnect")
        self.follow.setText("Pane follows terminal" + (" (set up…)" if self.follow_missing() else ""))
        self.a_key.setEnabled(bool(s and s.browse and not s.by_key and not s.site.key_file and not self.busy))
        self.setWindowTitle(f"{s.label} - Trunkline" if s else "Trunkline")

    def set_active(self, pane):
        self.active = pane
        if pane.session:
            self.use(pane.session)

    # -- the servers
    @property
    def session(self):
        """The server in use: the one last touched in a terminal or a pane."""
        return self.now if self.now in self.sessions else self.sessions[-1] if self.sessions else None

    @property
    def site(self):
        return self.session.site if self.session else None

    @property
    def jobs(self):
        return len(self.running)

    def use(self, session):
        if self.now is not session:
            self.now = session
            self.buttons()

    def focus_moved(self, _, now):
        """Clicking or typing in a terminal makes its server the one in use."""
        for t in self.terms(True) if now else ():
            if (t is now or t.isAncestorOf(now)) and t.session in self.sessions:
                self.use(t.session)

    def login(self, site_id):
        return next((s for s in self.sessions if s.id == site_id), None)

    def short(self, session):
        """Its name, with the address when two servers share a name."""
        same = [s for s in self.sessions if s.title == session.title]
        return session.label if len(same) > 1 else session.title

    def fill_menu(self, menu):
        menu.clear()
        for s in self.sessions:
            menu.addAction(dot(s.color), f"Terminal on {self.short(s)}".replace("&", "&&"), lambda s=s: self.new_remote(s))
        if self.sessions:
            menu.addSeparator()
        for name, cmd in shells():
            menu.addAction(f"Local terminal ({name})", lambda n=name, c=cmd: self.new_local(None, n, c))
        menu.addSeparator()
        menu.addAction("Connect to a server…", lambda: self.ask_connect()).setEnabled(not self.busy)

    def servers_changed(self):
        for p in (self.left, self.right):
            p.set_sessions(self.sessions, self.short, lambda s: dot(s.color))
        self.buttons()

    # -- connecting
    def ask_connect(self, site=None, error="", password=None, keep=False, save=True):
        d = ConnectDialog(self, site, error, password, keep, save)
        if d.exec():
            self.connect_to(d.site(), d.password.text(), d.save.isChecked(), d.keep.isChecked())

    def ask_host_key(self, host, kind, print_):
        """Called on the network thread. Waits for the user's answer."""
        answer, ev = [False], threading.Event()

        def ask():
            try:
                answer[0] = message(
                    self, "New server", f"First connection to {host}.\n\n{kind}\n{print_}\n\n"
                    "Trust this key and remember it? If you can, compare it with the "
                    "fingerprint shown on the server.", I.Question,
                    B.Yes | B.No, B.No) == B.Yes
            finally:
                ev.set()
        work.on_gui(ask)
        ev.wait()
        return answer[0]

    def connect_to(self, site, password, save=True, keep=False, passphrase=None):
        if here := self.login(site.id):
            self.statusBar().showMessage(f"Already connected to {here.label}. Here is another terminal.", 8000)
            return self.new_remote(here)
        if passphrase is None and site.key_file:
            passphrase = sites.get_secret(site, "passphrase")
        self.statusBar().showMessage(f"Connecting to {site.shown}…")
        self.busy += 1
        self.buttons()

        def job():
            s = core.Session(site.host, site.port, site.user, password, site.key_file,
                             passphrase, self.ask_host_key)
            try:
                chan = s.shell()
                if not site.name:
                    site.name = s.host_name()
                    if site.name in {o.name for o in sites.load_sites() if o.id != site.id}:
                        site.name += f" at {site.host}" + (f":{site.port}" if site.port != 22 else "")
                s.name_it(site.name)
                s.site = site
                # One thread per file channel, and one for shells, so a slow server holds up only itself.
                s.pool, s.net = work.pool("remote"), work.pool("shell")
                return s, chan
            except BaseException:
                s.close()
                raise

        def done(r):
            self.ai_off("The connection changed")
            self.busy -= 1
            session, chan = r
            used = [s.color for s in self.sessions]
            session.color = next((c for c in COLORS if c not in used), COLORS[len(used) % len(COLORS)])
            session.follows, session.since = False, time.monotonic()
            QTimer.singleShot(3500, self.buttons)
            self.sessions.append(session)
            self.now = session
            self.statusBar().showMessage(f"Connected to {session.label}", 5000)
            if save:
                sites.put_site(site)
                if password and keep:
                    if not sites.set_secret(site, password):
                        self.statusBar().showMessage("Connected, but the password couldn't be saved", 8000)
                elif not keep:
                    sites.forget_secret(site)
            self.servers_changed()
            old = [t for t in self.terms(True) if not t.live() and t.session.id == session.id]
            t = old[0] if old else self.add_tab(self.short(session), session)
            t.session = session
            self.tabs.setTabIcon(self.tabs.indexOf(t), dot(session.color))
            t.start(chan)
            self.watch(t)
            self.show_tab(t)
            if session.browse is None:
                message(self, "Terminal only", "This server has no SFTP, so only the "
                        "terminal is available.", I.Information)
                return
            self.right.show_session(session)
            self.edits.back_online(session)
            if password and not site.key_file and site.offer_key:
                self.offer_key(session, save)

        def failed(e):
            self.busy -= 1
            self.statusBar().clearMessage()
            self.buttons()
            if isinstance(e, paramiko.PasswordRequiredException):
                text, ok = QInputDialog.getText(self, "Key passphrase", "Passphrase for the key file:",
                                                QLineEdit.EchoMode.Password)
                if ok:
                    self.connect_to(site, password, save, keep, text)
                return
            if isinstance(e, paramiko.BadHostKeyException):
                message(self, "Server key changed", f"{site.host} is presenting a different key "
                        "than last time, so Trunkline did not log in.\n\nThis happens after a "
                        "reinstall, and also when something is posing as your server. If you know "
                        "why it changed, remove the old line for this host from "
                        f"{core.KNOWN_HOSTS} or your ~/.ssh/known_hosts, then connect again.",
                        I.Critical)
                return
            self.ask_connect(site, core.explain(e, password, site.key_file), password, keep, save)
        work.run(self.net, job, done, failed)

    def offer_key(self, session, save):
        site = session.site
        box = QMessageBox(I.Question, "Skip the password next time?",
                          "Trunkline can set up key login for this server. It makes a key on this "
                          "computer, adds the public half to the server, and tests it.\n\n"
                          "Password login on the server stays as it is.", parent=self)
        yes = box.addButton("Set up key login", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        never = box.addButton("Don't ask for this site", QMessageBox.ButtonRole.DestructiveRole)
        box.exec()
        if box.clickedButton() is yes:
            self.key_login(session)
        elif box.clickedButton() is never and save:
            site.offer_key = False
            sites.put_site(site)

    def key_login(self, session=None):
        session = session or self.session
        if session is None:
            return
        exists = sites.key_path().exists()
        text, ok = QInputDialog.getText(
            self, f"Set up key login on {session.title}",
            "Passphrase for your existing Trunkline key (blank if it has none):" if exists else
            "Passphrase for the new key. Leave it blank for none, but then anyone\n"
            "who can read your files on this computer can use the key:",
            QLineEdit.EchoMode.Password)
        if not ok:
            return
        if text and not exists:
            again, ok = QInputDialog.getText(self, "Set up key login", "Type it again:",
                                             QLineEdit.EchoMode.Password)
            if not ok:
                return
            if again != text:
                message(self, "Set up key login", "Those didn't match, so no key was made.")
                return
        self.run_key_setup(session, text)

    def run_key_setup(self, session, text, admin=False):
        site = session.site
        self.statusBar().showMessage(f"Setting up key login on {session.label}…")
        self.busy += 1
        self.buttons()

        def done(path):
            self.busy -= 1
            sites.forget_secret(site)
            site.key_file = path
            sites.put_site(site)
            kept = not text or sites.set_secret(site, text, "passphrase")
            self.statusBar().clearMessage()
            self.buttons()
            message(self, "Key login works", f"Tested. {site.id} now connects with\n{path}\n\n"
                    "Any saved password for this site was removed from this computer."
                    + ("" if kept else "\n\nThe passphrase couldn't be saved, so you'll be asked for it."),
                    I.Information)

        def failed(e):
            self.busy -= 1
            self.statusBar().clearMessage()
            self.buttons()
            if isinstance(e, sites.AdminKeyNeeded):
                if message(self, "Windows administrator account",
                           f"{site.user} looks like an administrator. Windows keeps administrator "
                           f"keys in one shared file:\n{sites.ADMIN_KEYS}\n\nA key in that file can "
                           "log in as any administrator account on that computer. Add it there?",
                           I.Question, B.Yes | B.Cancel, B.Cancel) == B.Yes and session in self.sessions:
                    self.run_key_setup(session, text, admin=True)
                return
            if isinstance(e, paramiko.PasswordRequiredException):
                why = "Your existing Trunkline key has a passphrase. Try again and enter it."
            elif isinstance(e, paramiko.AuthenticationException):
                why = ("The key was added, but the server wouldn't accept it. The usual causes are "
                       "PubkeyAuthentication turned off, a different AuthorizedKeysFile, or a home "
                       "folder that others can write to.")
            else:
                why = str(e)
            message(self, "Key login isn't set up", f"{why}\n\nYour password login still works.")
        work.run(self.net, lambda: sites.set_up_key(session, site, text, self.ask_host_key, admin), done, failed)

    def disconnect_(self, session=None):
        """Log out of one server. The others stay."""
        s = session or self.session
        if s not in self.sessions:
            return
        for cancel, used in self.running.items():
            if s in used:
                cancel.set()
        self.ai_off("The connection changed")
        self.sessions.remove(s)
        for t in self.terms(True):
            if t.live() and t.session is s:
                t.stop("Disconnected")
        if self.clip and self.clip[1].remote and self.clip[1].session is s:
            self.clip = None
        self.servers_changed()
        s.close()

    def shell_ended(self, t):
        """The shell itself went away: `exit`, or a lost connection."""
        s = t.session
        if not t.remote:
            if time.monotonic() - t.started < 1:
                t.stop("The shell ended right away")   # leave its message on screen
            else:
                self.close_tab(t)
        elif s not in self.sessions:
            t.stop("Disconnected")
        elif not s.alive():
            self.disconnect_(s)
        elif any(o.live() for o in self.terms(True) if o is not t and o.session is s):
            self.close_tab(t)
        elif any(s in used for used in self.running.values()):
            t.stop("Shell closed. Transfers are still running.")
        else:
            self.disconnect_(s)                  # the last one: `exit` logs out

    # -- terminal and panes
    def cd(self, pane):
        s = pane.session
        if s is None:
            return self.new_local(pane.path or None)
        live = [t for t in self.terms(True) if t.live() and t.session is s]
        now = self.tabs.currentWidget()
        if live:
            t = now if now in live else live[0]
            self.cd_in(t, pane.path)
            self.show_tab(t)
        else:
            self.new_remote(s, pane.path)

    def cd_in(self, t, path):
        if any(ord(c) < 32 or ord(c) == 127 for c in path):
            return self.statusBar().showMessage("That folder name has control characters in it", 8000)
        if t.session.windows:
            path = path.lstrip("/").replace("/", "\\")
            if any(c in path for c in '"$`%') or not path:
                return self.statusBar().showMessage("Can't open a terminal in that folder", 8000)
            path += "\\" if path.endswith(":") else ""
            t.bridge.send(f'pushd "{path}"\r')   # same in cmd and PowerShell
        else:
            t.bridge.send(f" cd {shlex.quote(path)}\r")

    def follow_missing(self):
        """The server in use has had time to say which folder its shell is in, and hasn't."""
        s = self.session
        return bool(s and s.browse and not s.windows and not s.follows and time.monotonic() - s.since > 3)

    def follow_clicked(self):
        """A box that is ticked but can't work should say so, and offer to put it right."""
        s = self.session
        if not self.follow_missing():
            return
        self.follow.setChecked(True)
        if message(self, "Pane follows terminal", f"{s.title}'s shell doesn't say which folder it is in, so the file "
                   "pane can't follow it yet.\n\nTrunkline can add a few lines to the end of your shell's startup file "
                   "there (~/.bashrc or ~/.zshrc). Terminals you open after that will work. Add them?",
                   I.Question, B.Yes | B.Cancel, B.Cancel, core.FOLLOW_BASH) != B.Yes:
            return

        def done(path):
            self.statusBar().showMessage(f"Added to {path} on {s.title}. The new terminal uses it.", 10000)
            if s in self.sessions:
                self.new_remote(s)
        work.run(s.net, lambda: core.follow_setup(s), done,
                 lambda e: message(self, "Pane follows terminal", str(e) or type(e).__name__))

    def watch(self, t):
        """Find out which process the shell is, so its folder can be looked up. A Linux server
        needs no setup for that."""
        s, chan = t.session, t.bridge.chan
        t.pid, t.reports = None, False
        if s.browse is None or s.windows:
            return

        def found(pid):
            if pid:                              # its folder is asked on the panes' thread: one channel, one job
                work.run(s.pool, lambda: s.shell_folder(pid) and s.browse.home(), lambda home: ready(pid, home))

        def ready(pid, home):
            if home and t.bridge.chan is chan:
                t.pid, t.at = pid, home
                s.follows = True
                self.buttons()
                t.quiet.start()
        work.run(s.net, s.find_shell, found)

    def look(self, t):
        """The shell has finished something. If that took it to another folder, so goes the pane."""
        s, pid = t.session, t.pid
        if t.looking or t.reports or not pid or not self.follow.isChecked() or t is not self.tabs.currentWidget() \
                or s not in self.sessions:
            return
        t.looking = True

        def done(path):
            t.looking = False
            if path and path != t.at and t.pid == pid and not t.reports:
                self.follow_cwd(t, path)

        def failed(e):
            t.looking = False
        work.run(s.pool, lambda: s.shell_folder(pid), done, failed)

    def follow_cwd(self, t, path, reported=False):
        """Only the terminal in front moves a pane, and only one on the same server."""
        t.at = path
        t.reports = t.reports or reported
        if not t.session.follows:
            t.session.follows = True
            self.buttons()
        if self.follow.isChecked() and t is self.tabs.currentWidget():
            for p in (self.right, self.left):
                if p.session is t.session and p.ready():
                    if p.path != path:
                        p.go(path)
                    return

    # -- transfers
    def clip_copy(self, pane):
        paths = pane.selected()
        if not paths:
            return
        mark = secrets.token_bytes(8)
        self.clip = (mark, pane.transfer_fs(), paths)
        m = pane.model.mimeData([])              # local files paste into Explorer too
        m.setData("application/x-trunkline", mark)
        if not any(ord(c) < 32 or ord(c) == 127 for p in paths for c in p):
            quote = (lambda p: f'"{p}"') if pane.fs().windows else shlex.quote
            m.setText(" ".join(map(quote, paths)))   # what a terminal gets
        QGuiApplication.clipboard().setMimeData(m)
        self.statusBar().showMessage(f"{len(paths)} item{'s' if len(paths) > 1 else ''} ready to paste", 5000)

    def clip_paste(self, pane):
        m = QGuiApplication.clipboard().mimeData()
        mark = bytes(m.data("application/x-trunkline"))
        if mark:
            if self.clip and self.clip[0] == mark:
                self.copy(self.clip[1], self.clip[2], pane)
            elif not m.hasUrls():
                self.statusBar().showMessage("Those files came from a connection that has closed", 8000)
            else:
                mark = b""
        if not mark:
            self.copy(core.LocalFS(), [u.toLocalFile() for u in m.urls() if u.isLocalFile()], pane)

    def drop(self, target, source_view, paths):
        if source_view is not None:
            source = self.left if source_view is self.left.view else self.right
            self.copy(source.transfer_fs(), source.selected(), target)
        elif paths:
            self.copy(core.LocalFS(), paths, target)

    def copy_from(self, source, move=False):
        target = self.right if source is self.left else self.left
        if not source.selected():
            return source.announce(f"Nothing is selected here. Click a file, then {'move' if move else 'copy'}.", good=False)
        self.copy(source.transfer_fs(), source.selected(), target, source if move else None)

    def copy(self, src_fs, paths, target, moved_from=None):
        """With `moved_from`, the pane the files leave, this is a move."""
        verb, done = ("move", "Moved") if moved_from else ("copy", "Copied")
        if not paths:
            return self.statusBar().showMessage(f"No files to {verb}", 5000)
        if not target.ready():
            return target.announce("This folder is still loading. Try again in a moment.", good=False)
        dst_fs, folder = target.transfer_fs(), target.path
        cancel = self.begin("Checking…", src_fs, dst_fs)

        def failed(e):
            self.end(cancel, target)
            if moved_from:
                moved_from.refresh()
            if isinstance(e, core.Cancelled):
                self.statusBar().showMessage("Transfer cancelled", 5000)
            else:
                message(self, "Transfer stopped", str(e) or type(e).__name__)

        def planned(plan):
            overwrite = False
            if n := len(plan.conflicts):
                box = QMessageBox(I.Question, "Files already exist",
                                  f"{n} file{'s' if n > 1 else ''} already exist{'' if n > 1 else 's'} "
                                  f"in the target.", parent=self)
                box.setDetailedText("\n".join(i.dst for i in plan.conflicts[:500]))
                over = box.addButton("Overwrite", QMessageBox.ButtonRole.DestructiveRole)
                skip = box.addButton("Skip existing", QMessageBox.ButtonRole.AcceptRole)
                box.addButton(B.Cancel)
                box.setDefaultButton(skip)
                box.exec()
                if box.clickedButton() not in (over, skip):
                    return failed(core.Cancelled())
                overwrite = box.clickedButton() is over

            def finished(r):
                copied, problems = r
                self.end(cancel)
                if moved_from:
                    moved_from.refresh()
                if target.at(folder) and target.transfer_fs() is dst_fs:
                    names = arriving
                    target.go(folder, select=names if copied else None, said=(
                        f"\u2713 {done} {copied} file{'' if copied == 1 else 's'} here" if copied else
                        f"\u2713 {done} here" if folders and not problems else f"Nothing was {done.lower()}"))
                self.statusBar().showMessage(f"{done} {copied} file{'' if copied == 1 else 's'}", 8000)
                if problems:
                    n = len(problems)
                    message(self, f"Some items weren't {done.lower()}", f"{copied} {done.lower()}, {n} not {done.lower()}.\n\n"
                            + "\n".join(problems[:5]) + ("\n…" if n > 5 else ""),
                            details="\n".join(problems))
            folders = any(i.is_dir and not i.exists for i in plan.items)
            arriving = {dst_fs.basename(i.dst) for i in plan.items if dst_fs.parent(i.dst) == folder}

            def job():
                quick = core.rename_plan(plan, paths, src_fs, cancel) if (
                    moved_from and src_fs.key() == dst_fs.key()) else 0
                n, problems = core.run_plan(plan, src_fs, dst_fs, overwrite, self.progress(), cancel,
                                            move=bool(moved_from))
                return quick + n, problems
            work.run(self.xfer, job, finished, failed)
        work.run(self.xfer, lambda: core.make_plan(src_fs, paths, dst_fs, folder, cancel), planned, failed)

    def begin(self, text, *file_systems):
        cancel = threading.Event()
        self.running[cancel] = {fs.session for fs in file_systems if fs.remote}
        self.show_jobs(text)
        return cancel

    def end(self, cancel, pane=None):
        self.running.pop(cancel, None)
        self.show_jobs()
        if pane:
            pane.refresh()

    def progress(self):
        last = [0.0]

        def report(done, total, name):
            now = time.monotonic()
            if now - last[0] > 0.1:
                last[0] = now
                work.on_gui(lambda: self.show_progress(done, total, name))
        return report

    # -- archives
    def archive(self, pane, what, password=""):
        fs, paths, folder = pane.transfer_fs(), pane.selected(), pane.path
        if not paths:
            return
        if what == "compress":
            d = CompressDialog(self, fs, paths)
            if not d.exec():
                return
            try:
                out = fs.join(folder, d.file_name())
            except ValueError as e:
                return message(self, "Compress", str(e))
            password = d.password.text()

            def job():
                return out, archive.compress(fs, paths, out, password, self.progress(), cancel)
        else:
            def job():
                return archive.extract(fs, paths[0], password, self.progress(), cancel)
        cancel = self.begin("Compressing…" if what == "compress" else "Extracting…", fs)

        def done(r):
            self.end(cancel, pane)
            self.statusBar().showMessage(f"Created {fs.basename(r[0])}", 8000)
            if r[1]:
                message(self, "Some items were skipped", "\n".join(r[1][:5]), details="\n".join(r[1]))

        def failed(e):
            self.end(cancel, pane)
            if isinstance(e, core.Cancelled):
                self.statusBar().showMessage("Cancelled", 5000)
            elif isinstance(e, archive.NeedPassword):
                text, ok = QInputDialog.getText(
                    self, "Encrypted archive", "That password didn't work. Try again:" if password
                    else "Password for this archive:", QLineEdit.EchoMode.Password)
                if ok and text and pane.transfer_fs() is fs and pane.selected() == paths:
                    self.archive(pane, what, text)
            else:
                message(self, "Archive", str(e) or type(e).__name__)
        work.run(self.xfer, job, done, failed)

    def show_jobs(self, text=""):
        on = self.jobs > 0
        self.bar.setVisible(on)
        self.stop.setVisible(on)
        if not on:
            self.bar.setMaximum(1000)
            self.bar.setValue(0)
        self.note.setText(text if on else "")

    def show_progress(self, done, total, name):
        if self.jobs:
            self.bar.setMaximum(1000 if total else 0)      # 0 shows a busy bar
            self.bar.setValue(int(1000 * done / total) if total else 0)
            more = f" (+{self.jobs - 1} queued)" if self.jobs > 1 else ""
            size = f"  {nice_size(done)} of {nice_size(total)}" if total else ""
            self.note.setText(f"{name[:40]}{size}{more}")

    def closeEvent(self, ev):
        if self.jobs and message(self, "Trunkline", "A transfer is still running. Stop it and quit?",
                                 I.Question, B.Yes | B.Cancel, B.Cancel) != B.Yes:
            return ev.ignore()
        if not self.edits.may_close():
            return ev.ignore()
        self.settings.setValue("geometry", self.saveGeometry())
        self.ai_off("Trunkline closed")
        self.settings.setValue("split", self.split_box.isChecked())
        QApplication.instance().focusChanged.disconnect(self.focus_moved)
        for t in self.terms(False):
            t.stop()
        for s in list(self.sessions):
            self.disconnect_(s)
        ev.accept()


def to_front(w):
    """Once, at startup. pip's launchers stand between the Start menu and this process,
    so Windows doesn't see it as the program just clicked and opens it behind the others."""
    w.raise_()
    w.activateWindow()
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        user = ctypes.WinDLL("user32")
        user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        user.SetForegroundWindow.argtypes = [wintypes.HWND]
        for place in (-1, -2):                   # above everything, then an ordinary window again
            user.SetWindowPos(int(w.winId()), place, 0, 0, 0, 0, 0x0003)     # keep its place and size
        user.SetForegroundWindow(int(w.winId()))


def main():
    if os.name == "nt":                          # or the taskbar shows Python's icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("KK4HFJ.Trunkline")
    app = QApplication(sys.argv)
    app.setApplicationName("Trunkline")
    app.setDesktopFileName("trunkline")          # how Wayland finds the icon
    app.setWindowIcon(QIcon(str(ASSETS / "icon.png")))
    app.setApplicationVersion(__version__)
    if "--shortcut" in sys.argv[1:]:
        try:
            message(None, "Trunkline", shortcut.make(), I.Information)
        except OSError as e:
            sys.exit(message(None, "Trunkline", str(e)) and 1)
        return
    work.start()
    if "--check" in sys.argv[1:]:
        from . import check
        good, report = check.run(app)
        where = sys.argv[sys.argv.index("--check") + 1:]
        if where:
            with open(where[0], "w", encoding="utf-8") as f:
                f.write(report + "\n")
        else:
            message(None, "Trunkline check", report, I.Information if good else I.Warning)
        os._exit(0 if good else 1)
    w = Window()
    w.show()
    to_front(w)
    sys.exit(app.exec())
