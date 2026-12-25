"""Approval bar and setup dialog for AI access."""
import json
import re
import shlex
import subprocess
import sys
from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from . import aiconfig, aitunnel


class DiffColors(QSyntaxHighlighter):
    """Red for lines that go, green for lines that come. The - and + say the same."""
    on = False

    def highlightBlock(self, text):
        m = self.on and re.match(r" *\d+ ([-+]) ", text)
        if m:
            f = QTextCharFormat()
            f.setBackground(QColor("#f7c9c9" if m[1] == "-" else "#c4ecc9"))
            f.setForeground(QColor("#000000"))
            self.setFormat(0, len(text), f)


class ApprovalBar(QFrame):
    """Sits in the window and takes no keyboard focus, so typing in a terminal
    can never answer it. Allow also stays off for a moment after it appears."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("approve")
        self.setStyleSheet("#approve{border:2px solid #d08700;border-radius:4px}")
        self.queue, self.now = deque(), None
        self.title = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.title.setStyleSheet("font-weight:bold")
        self.detail = QPlainTextEdit(readOnly=True)
        self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.colors = DiffColors(self.detail.document())
        self.deny = QPushButton("Deny")
        self.once = QPushButton("Allow once")
        self.session = QPushButton("Allow for this session")
        self.scope = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        row = QHBoxLayout()
        row.addWidget(self.scope, 1)
        for b, answer in ((self.deny, "deny"), (self.once, "once"), (self.session, "session")):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, a=answer: self.answer(a))
            row.addWidget(b)
        box = QVBoxLayout(self)
        box.addWidget(self.title)
        box.addWidget(self.detail)
        box.addLayout(row)
        self.arm = QTimer(self, singleShot=True, interval=1000)
        self.arm.timeout.connect(lambda: self.allow(True))
        self.hide()

    def allow(self, on):
        self.once.setEnabled(on)
        self.session.setEnabled(on)

    def add(self, req, reply):
        self.queue.append((req, reply))
        if self.now is None:
            self.next()

    def next(self):
        self.now = self.queue.popleft() if self.queue else None
        self.setVisible(self.now is not None)
        if self.now is None:
            return
        req = self.now[0]
        self.allow(False)
        self.arm.start()
        self.title.setText(req.title)
        self.colors.on = req.diff
        self.detail.setPlainText(req.detail)
        lines = min(max(req.detail.count("\n") + 2, 8), 16) if req.diff else 8
        self.detail.setFixedHeight(self.detail.fontMetrics().lineSpacing() * lines + 12)
        self.session.setVisible(req.grant is not None)
        more = f"{len(self.queue)} more waiting. " if self.queue else ""
        self.scope.setText(more + (f"\"For this session\" covers {req.scope} until AI access is turned off."
                                   if req.grant else "This one is always asked."))
        QApplication.alert(self.window())

    def answer(self, a):
        if self.now:
            self.now[1](a)
            self.next()

    def drop(self, req):
        """The wait is over: timed out or stopped."""
        if self.now and self.now[0] is req:
            self.next()
        else:
            self.queue = deque(x for x in self.queue if x[0] is not req)


class SetupDialog(QDialog):
    def __init__(self, parent=None, site=None):
        super().__init__(parent)
        self.setWindowTitle("Connect an AI app")
        self.site = site
        cfg, cmd = aiconfig.save(), aiconfig.helper()
        desktop = json.dumps({"mcpServers": {"trunkline": {"command": cmd[0], "args": cmd[1:]}}}, indent=2)
        code = "claude mcp add --scope user trunkline -- " + (
            subprocess.list2cmdline(cmd) if sys.platform == "win32" else shlex.join(cmd))
        tabs = QTabWidget()
        for name, before, text, after in (
                ("Claude desktop", "In Claude desktop, open Settings, then Developer, then Edit Config. Merge this into "
                 "the file, save it, then quit Claude desktop completely and open it again.", desktop,
                 "If the file already has an mcpServers section, add only the \"trunkline\" part to it."),
                ("Claude Code", "Run this once in any terminal:", code, "Then check it with: claude mcp list"),
                ("n8n", "Only for n8n on this same computer. In an MCP Client Tool node, choose HTTP Streamable and "
                 "Bearer Auth:", f"Endpoint: http://127.0.0.1:{cfg['port']}/mcp\nToken: {cfg['token']}",
                 "Treat the token like a password. Set the node's timeout to 180000 ms or more, so you have time "
                 "to approve. For n8n on your server, use the next tab.")):
            page, box = QWidget(), QVBoxLayout()
            page.setLayout(box)
            edit = QPlainTextEdit(text, readOnly=True)
            edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            copy = QPushButton("Copy", autoDefault=False)
            copy.clicked.connect(lambda _=False, t=text: QGuiApplication.clipboard().setText(t))
            for w in (QLabel(before, wordWrap=True), edit, copy, QLabel(after, wordWrap=True)):
                box.addWidget(w)
            tabs.addTab(page, name)
        tabs.addTab(self._tunnel_page(cfg), "n8n on the server")
        self.tabs = tabs
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addWidget(tabs)
        box.addWidget(QLabel("AI requests work only while AI access is on in the Trunkline window.", wordWrap=True))
        box.addWidget(close)
        self.resize(640, 420)

    def _tunnel_page(self, cfg):
        page, box = QWidget(), QVBoxLayout()
        page.setLayout(box)
        self.share = QCheckBox("Let n8n on this server reach Trunkline through the SSH login")
        self.address = QLineEdit(cfg.get("tunnels", {}).get(self.site.id if self.site else "", "172.17.0.1"))
        self.address.setAccessibleName("Address on the server")
        self.share.setChecked(bool(self.site and self.site.id in cfg.get("tunnels", {})))
        self.where = QPlainTextEdit(readOnly=True)
        self.where.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.where.setFixedHeight(self.fontMetrics().lineSpacing() * 4)
        self.token, self.port = cfg["token"], cfg["port"]
        copy = QPushButton("Copy", autoDefault=False)
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.where.toPlainText()))
        self.said = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        name = self.site.id if self.site else "No server is connected. Connect first, then open this again."
        for w in (QLabel(name, textFormat=Qt.TextFormat.PlainText), self.share,
                  QLabel("Address on the server. If n8n runs in Docker, use Docker's own address there, usually "
                         "172.17.0.1. If it doesn't, use 127.0.0.1.", wordWrap=True), self.address,
                  QLabel("In n8n's MCP Client Tool node, choose HTTP Streamable and Bearer Auth, with a timeout of "
                         "180000 ms:", wordWrap=True), self.where, copy, self.said):
            box.addWidget(w)
        box.addStretch(1)
        for w in (self.share, self.address):
            w.setEnabled(self.site is not None)
        self.address.textChanged.connect(self._tunnel_text)
        self.address.editingFinished.connect(self._tunnel_save)
        self.share.toggled.connect(self._tunnel_save)
        self._tunnel_text()
        return page

    def _tunnel_text(self):
        self.where.setPlainText(f"Endpoint: http://{self.address.text().strip()}:{self.port}/mcp\nToken: {self.token}")

    def _tunnel_save(self, *_):
        tunnels = dict(aiconfig.load().get("tunnels", {}))
        before = dict(tunnels)
        tunnels.pop(self.site.id, None)
        if self.share.isChecked():
            try:
                tunnels[self.site.id] = aitunnel.check_address(self.address.text())
            except aitunnel.TunnelError as e:
                return self.said.setText(str(e))
        if tunnels != before:
            aiconfig.save(tunnels=tunnels)
            self.said.setText("Saved. It takes effect the next time you turn AI access on.")
