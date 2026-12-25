"""Drives the real window under Xvfb."""
import os, sys, time
import keyring, pytest
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from trunkline import app as A, core, panes, sites, work
from test_core import server   # noqa: F401
from test_sites import Mem
from test_tunnel import picky   # noqa: F401

SHOT = os.environ.get("SHOT")


@pytest.fixture(scope="module")
def qapp():
    a = QApplication.instance() or QApplication(sys.argv); work.start(); yield a


def until(f, t=15):
    end = time.time() + t
    while time.time() < end:
        QApplication.processEvents()
        if f(): return
        time.sleep(.01)
    raise AssertionError("timed out")


def js(w, code):
    out = []; getattr(w, "term", w).page().runJavaScript(code, 0, out.append); until(lambda: out); return out[0]


SCREEN = "(()=>{const b=term.buffer.active;let s='';for(let i=0;i<b.length;i++)s+=b.getLine(i).translateToString(true)+'\\n';return s})()"


def pick(pane, *names):
    until(lambda: set(names) <= {e.name for e in pane.model.rows}); s = pane.view.selectionModel(); s.clear()
    for i, e in enumerate(pane.model.rows):
        if e.name in names: s.select(pane.model.index(i, 0), s.SelectionFlag.Select | s.SelectionFlag.Rows)


def test_window(qapp, server, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh")
    keyring.set_keyring(Mem()); said = []
    def fake(parent, title, text, *a, **k): said.append((title, text)); return A.B.Yes
    monkeypatch.setattr(A, "message", fake); monkeypatch.setattr(panes, "message", fake)
    loc, rem = tmp_path / "laptop", tmp_path / "server"; loc.mkdir(); rem.mkdir()
    (loc / "site").mkdir(); (loc / "site/index.html").write_text("hi"); (loc / "firmware.bin").write_bytes(os.urandom(5_000_000))
    (rem / "logs").mkdir(); (rem / "config.yaml").write_text("a: 1\n")
    w = A.Window(); w.show(); w.resize(1180, 800)
    until(lambda: w.term.bridge.is_ready)
    site = sites.Site("127.0.0.1", server[0], "root", server[1])
    w.connect_to(site, ""); until(lambda: w.session); until(lambda: w.right.is_remote() and w.right.path)
    assert said[0][0] == "New server" and sites.load_sites()[0].id == site.id
    w.left.go(str(loc)); w.right.go(str(rem)); until(lambda: w.left.path == str(loc) and w.right.path == str(rem))
    # copy up by button, copy down by drag and drop
    pick(w.left, "site", "firmware.bin"); w.copy_from(w.left); until(lambda: w.jobs == 0)
    assert (rem / "firmware.bin").read_bytes() == (loc / "firmware.bin").read_bytes() and (rem / "site/index.html").exists()
    pick(w.right, "config.yaml"); w.drop(w.left, w.right.view, []); until(lambda: (loc / "config.yaml").exists() and w.jobs == 0)
    # real typing in the terminal, and cd both ways
    w.cd(w.right); until(lambda: "cd " in js(w, SCREEN))
    w.term.bridge.input("echo $((6*7))-h\u00e9llo; stty size\r"); until(lambda: "42-h\u00e9llo" in js(w, SCREEN))
    rows, cols = w.term.bridge.size[::-1]; until(lambda: f"{rows} {cols}" in js(w, SCREEN))
    w.term.bridge.input(f"cd logs && printf '\\e]7;file://pi{rem}/logs\\a'\r"); until(lambda: w.right.path == str(rem / "logs"))
    w.right.go(str(rem)); until(lambda: w.right.path == str(rem))
    # flood: flow control must not lose or reorder the end
    w.term.bridge.input("seq 300000; echo END-$((1+1))\r"); until(lambda: "300000\nEND-2" in js(w, SCREEN), 60)
    if SHOT:
        w.term.bridge.input("clear; ls -la --color=always; df -h / | cat\r"); pick(w.left, "firmware.bin")
        until(lambda: "Filesystem" in js(w, SCREEN)); QTest.qWait(500); w.screen().grabWindow(0).save(SHOT)
    # encrypt on the server side, then extract: wrong password first, then right
    def fill(d):
        d.name.setText("backup"); d.password.setText("pw"); assert not d.ok.isEnabled(); d.again.setText("pw")
        assert d.ok.text() == "Encrypt" and d.ok.isEnabled()
        if SHOT: d.show(); QTest.qWait(300); d.grab().save(SHOT.replace(".png", "-zip.png")); d.hide()
        return True
    monkeypatch.setattr(A.CompressDialog, "exec", fill); tries = ["bad", "pw"]
    monkeypatch.setattr(A.QInputDialog, "getText", lambda *a, **k: (tries.pop(0), True))
    pick(w.right, "site"); w.archive(w.right, "compress"); until(lambda: w.jobs == 0 and (rem / "backup.zip").exists())
    pick(w.right, "backup.zip"); w.archive(w.right, "extract"); until(lambda: (rem / "backup/site/index.html").exists() and w.jobs == 0)
    assert tries == [] and (rem / "backup/site/index.html").read_text() == "hi"
    # remote delete, then exit in the shell drops both panes back to local
    pick(w.right, "logs"); w.right.delete(); until(lambda: not (rem / "logs").exists())
    w.term.bridge.input("exit\r"); until(lambda: w.session is None); assert not w.right.is_remote()
    assert len([1 for t, _ in said if t not in ("New server", "Delete")]) == 0, said
    w.close()


def test_tabs(qapp, server, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh")
    keyring.set_keyring(Mem()); said = []
    fake = lambda parent, title, text, *a, **k: said.append((title, text)) or A.B.Yes
    monkeypatch.setattr(A, "message", fake); monkeypatch.setattr(panes, "message", fake); monkeypatch.setenv("SHELL", "/bin/bash")
    a, b = tmp_path / "a b", tmp_path / "b"; a.mkdir(); b.mkdir(); (a / "one.txt").write_text("1")
    w = A.Window(); w.split_box.setChecked(True); w.show(); w.activateWindow(); clip = QApplication.clipboard()
    local = w.terms()[0]; until(lambda: local.bridge.is_ready); C, S = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier
    key = lambda t, k, m=Qt.KeyboardModifier.NoModifier: QTest.keyClick(t.focusProxy(), k, m)
    # real key presses reach a real local shell
    w.show_tab(local); QTest.qWait(300); QTest.keyClicks(local.focusProxy(), "echo hi-$((6*7)); tty"); key(local, Qt.Key.Key_Return)
    until(lambda: "hi-42" in js(local, SCREEN) and "/dev/pts/" in js(local, SCREEN))
    # a new tab takes typing at once, and each way of pasting pastes once
    w.new_local(); n = w.tabs.currentWidget(); until(lambda: n.bridge.is_ready); QTest.qWait(300); got = []; real = n.bridge.send; n.bridge.send = got.append
    QTest.keyClicks(n.focusProxy(), "ab"); until(lambda: "".join(got) == "ab"); clip.setText("PASTE")
    for act in (lambda: key(n, Qt.Key.Key_V, C | S), lambda: key(n, Qt.Key.Key_Insert, S), lambda: QTest.mouseClick(n.focusProxy(), Qt.MouseButton.RightButton)):
        got.clear(); time.sleep(.35); act(); QTest.qWait(500); until(lambda: got); assert "".join(got).count("PASTE") == 1
    n.bridge.send = real; w.close_tab(n)
    # keys that the file panes also use still belong to the shell here
    local.bridge.input("clear; echo ready; cat -v\r"); until(lambda: "ready" in js(local, SCREEN).split("\n")[0:2]); time.sleep(.3); QTest.keyClicks(local.focusProxy(), "abX"); key(local, Qt.Key.Key_Backspace); QTest.keyClicks(local.focusProxy(), "c")
    key(local, Qt.Key.Key_F5); key(local, Qt.Key.Key_F2); key(local, Qt.Key.Key_Delete); key(local, Qt.Key.Key_Return)
    until(lambda: "\nabc^[[15~^[OQ^[[3~\n" in js(local, SCREEN)); QTest.keyClicks(local.focusProxy(), "nl"); key(local, Qt.Key.Key_Return, S); until(lambda: "nl^[\n" in js(local, SCREEN)); key(local, Qt.Key.Key_C, C); QTest.qWait(100)
    QTest.keyClicks(local.focusProxy(), "echo back-$((1+1))"); key(local, Qt.Key.Key_Return); until(lambda: "\nback-2" in js(local, SCREEN))
    # connect, then a second remote terminal on the same login
    log = server[2] / "log"; before = log.read_text().count("Accepted")
    w.connect_to(sites.Site("127.0.0.1", server[0], "root", server[1]), ""); until(lambda: w.session and len(w.terms(True)) == 1)
    import socket; name = socket.gethostname(); assert (w.session.title, w.session.label) == (name, f"{name} (root@127.0.0.1:{server[0]})") and w.terms(True)[0].title == name
    assert w.right.where.itemText(1) == name and sites.load_sites()[0].name == name and name in w.windowTitle() and "127.0.0.1" in w.windowTitle()
    w.new_remote(); until(lambda: len(w.terms(True)) == 2); r1, r2 = w.terms(True); until(lambda: r2.bridge.is_ready and r1.bridge.is_ready)
    assert log.read_text().count("Accepted") - before == 1 and r2.title.endswith("(2)")
    r1.bridge.input("X=first\r"); r2.bridge.input("X=second\r"); r1.bridge.input("echo =$X=\r"); r2.bridge.input("echo =$X=\r")
    until(lambda: "=first=" in js(r1, SCREEN) and "=second=" in js(r2, SCREEN)); assert "second" not in js(r1, SCREEN)
    # copy in the local tab, paste in the remote one, by keyboard
    local.bridge.input("clear; echo carried-over\r"); until(lambda: js(local, SCREEN).startswith("carried-over"))
    w.show_tab(local); js(local, "term.select(0,0,12)"); clip.clear(); key(local, Qt.Key.Key_C, C | S); until(lambda: clip.text() == "carried-over")
    w.show_tab(r2); QTest.qWait(200); r2.bridge.input("echo got-"); key(r2, Qt.Key.Key_V, C | S); QTest.qWait(200); key(r2, Qt.Key.Key_Return)
    until(lambda: "\ngot-carried-over" in js(r2, SCREEN))
    clip.setText("echo pas\x1b[201~ted"); time.sleep(.35); r2.bridge.paste(); until(lambda: "pas[201~ted" in js(r2, SCREEN)); r2.bridge.input("\x03")
    big = "x" * 200_000; r1.bridge.input("wc -c <<'E'\r" + (big[:3000] + "\r") * 60 + "E\r"); until(lambda: "180060" in js(r1, SCREEN), 30)
    i = w.tabs.currentIndex(); key(r2, Qt.Key.Key_PageDown, C); until(lambda: w.tabs.currentIndex() == (i + 1) % 3)
    # files: Ctrl+C in one pane, Ctrl+V in the other
    w.left.go(str(a)); w.right.go(str(b)); until(lambda: w.left.path == str(a) and w.right.path == str(b)); pick(w.left, "one.txt")
    w.left.view.setFocus(); QTest.keyClick(w.left.view, Qt.Key.Key_C, C); assert clip.text() == f"'{a}/one.txt'" and clip.mimeData().hasUrls()
    w.right.view.setFocus(); QTest.keyClick(w.right.view, Qt.Key.Key_V, C); until(lambda: (b / "one.txt").exists() and w.jobs == 0)
    (a / "two.txt").write_text("2"); w.left.refresh(); pick(w.left, "two.txt"); w.left.view.setFocus(); QTest.keyClick(w.left.view, Qt.Key.Key_F5); until(lambda: (b / "two.txt").exists() and w.jobs == 0)
    until(lambda: w.right.info.text() == "\u2713 Copied 1 file here"); assert [e.name for e in w.right.entries()] == ["two.txt"] and not w.a_key.isEnabled()
    if SHOT: QTest.qWait(200); w.screen().grabWindow(0).save(SHOT.replace(".png", "-copied.png"))
    (a / "three.txt").write_text("3"); w.left.refresh(); pick(w.left, "three.txt"); w.left.view.setFocus(); QTest.keyClick(w.left.view, Qt.Key.Key_Return, C); until(lambda: (b / "three.txt").exists() and w.jobs == 0); assert w.left.path == str(a)
    monkeypatch.setattr(core.LocalFS, "has_modes", False); w.left.refresh(); until(lambda: w.left.view.isColumnHidden(3)); assert not w.right.view.isColumnHidden(3); monkeypatch.undo()
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh"); monkeypatch.setattr(A, "message", fake); monkeypatch.setattr(panes, "message", fake); monkeypatch.setenv("SHELL", "/bin/bash")
    w.left.view.selectionModel().clear(); w.left.edit.setFocus(); QTest.keyClick(w.left.edit, Qt.Key.Key_Return, C); until(lambda: "Nothing is selected" in w.left.info.text())
    QTest.keyClick(w.left.edit, Qt.Key.Key_Return); until(lambda: w.left.view.hasFocus())
    pick(w.right, "one.txt"); w.clip_copy(w.right); stale = w.clip
    # Files as a tab, and back
    w.split_box.setChecked(False); assert w.tabs.widget(0) is w.files and w.tabs.count() == 4; w.close_tab(w.files); assert w.tabs.count() == 4
    if SHOT: QTest.qWait(400); w.screen().grabWindow(0).save(SHOT.replace(".png", "-tabs.png"))
    w.split_box.setChecked(True); assert w.tabs.count() == 3 and w.files.isVisible()
    if SHOT: w.show_tab(r2); QTest.qWait(400); w.screen().grabWindow(0).save(SHOT.replace(".png", "-split.png"))
    # terminal here, local, then exit rules
    w.cd(w.left); t = w.tabs.currentWidget(); until(lambda: t.bridge.is_ready); t.bridge.input("pwd -P\r"); until(lambda: str(a) in js(t, SCREEN).replace("\n", ""))
    until(lambda: time.monotonic() - t.started > 1.1); pid = t.bridge.chan.proc.pid; t.bridge.input("exit\r"); until(lambda: t not in w.terms())
    r2.bridge.input("exit\r"); until(lambda: r2 not in w.terms()); assert w.session and r1.live()
    pid = local.bridge.chan.proc; w.disconnect_(); assert not r1.live() and stale and w.clip is None and local.live(); said.clear(); w.about(); assert "Trunkline " + __import__("trunkline").__version__ in said.pop()[1]; said.append(("New server", ""))
    until(lambda: "[Disconnected]" in js(r1, SCREEN))
    w.connect_to(sites.Site("127.0.0.1", server[0], "root", server[1]), ""); until(lambda: w.session and r1.live()); assert w.terms(True) == [r1]
    # the login dying under us ends every remote tab, not the local one
    w.session.client.get_transport().close(); until(lambda: w.session is None); assert local.live()
    w.close_tab(local); until(lambda: not pid.isalive()); assert said == [("New server", said[0][1])]; w.close()


def test_ai_access(qapp, server, tmp_path, monkeypatch):
    import threading
    from trunkline import aibridge, aiconfig, aipanel, aihost
    from test_ai import socket_port
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh"); monkeypatch.setattr(aiconfig, "PORT", socket_port())
    keyring.set_keyring(Mem()); monkeypatch.setattr(A, "message", lambda *a, **k: A.B.Yes); home = tmp_path / "work"; home.mkdir(); (home / "notes.txt").write_text("hi")
    w = A.Window(); w.split_box.setChecked(True); w.show(); w.resize(1180, 800); w.activateWindow(); assert not w.ai.on()
    w.connect_to(sites.Site("127.0.0.1", server[0], "root", server[1]), ""); until(lambda: w.session and w.right.path); w.left.go(str(home)); w.right.go(str(home)); until(lambda: w.left.path == w.right.path == str(home))
    out = []
    def call(tool, **a): out.clear(); threading.Thread(target=lambda: out.append(aibridge.forward(tool, a, "claude-ai")), daemon=True).start()
    call("status"); until(lambda: out); assert out[0] == (aibridge.OFF, True)
    w.a_ai.trigger(); assert w.ai.on() and w.ai_light.isVisible()
    call("read_file", where="server", path=str(home / "notes.txt")); until(lambda: out); assert out[0] == ("hi", False)
    # a request appears while the user is typing: Enter and Space must not answer it
    term = w.term; w.show_tab(term); QTest.qWait(200); bar = w.approvals
    call("run_command", where="server", command=f"cd {home} && df -h / && touch made", timeout=30); until(lambda: bar.isVisible())
    for k in (Qt.Key.Key_Return, Qt.Key.Key_Space, Qt.Key.Key_Return): QTest.keyClick(term.focusProxy(), k)
    assert not bar.once.isEnabled(); QTest.mouseClick(bar.once, Qt.MouseButton.LeftButton); assert not out and bar.now
    until(lambda: bar.once.isEnabled()); assert not out and not (home / "made").exists() and term.focusProxy().hasFocus()
    if SHOT: QTest.qWait(300); w.screen().grabWindow(0).save(SHOT.replace(".png", "-ask.png"))
    QTest.mouseClick(bar.once, Qt.MouseButton.LeftButton); until(lambda: out); assert not out[0][1] and (home / "made").exists() and not bar.isVisible()
    until(lambda: "Exit status 0" in js(w.ai_tab, SCREEN)); assert "touch made" not in js(term, SCREEN)
    if SHOT: w.tabs.setCurrentWidget(w.ai_tab); time.sleep(.2); QTest.qWait(400); w.screen().grabWindow(0).save(SHOT.replace(".png", "-ai.png"))
    # two at once queue up; no answer in time does nothing
    a, b = [], []
    for box, cmd in ((a, "echo A"), (b, "echo B")): threading.Thread(target=lambda box=box, cmd=cmd: box.append(aibridge.forward("run_command", {"where": "local", "command": cmd}, "x")), daemon=True).start()
    until(lambda: len(bar.queue) == 1 and bar.once.isEnabled()); QTest.mouseClick(bar.deny, Qt.MouseButton.LeftButton); until(lambda: bar.once.isEnabled() and not bar.queue)
    QTest.mouseClick(bar.once, Qt.MouseButton.LeftButton); until(lambda: a and b); assert sorted((a[0][1], b[0][1])) == [False, True]
    monkeypatch.setattr(aihost, "WAIT", 1); call("run_command", where="local", command=f"touch {home}/late"); until(lambda: out); until(lambda: not bar.isVisible()); assert out[0][1] and not (home / "late").exists()
    # closing the AI tab is harmless, and a changed connection turns it all off
    w.close_tab(w.ai_tab); call("status"); until(lambda: out); w.disconnect_(); assert not w.ai.on() and not w.ai_light.isVisible()
    call("status"); until(lambda: out); assert out[0][1]; d = aipanel.SetupDialog(w); d.show()
    if SHOT: QTest.qWait(300); d.grab().save(SHOT.replace(".png", "-setup.png"))
    d.close(); w.a_ai.trigger(); assert w.ai.on(); w.close(); assert not w.ai.on() and aiconfig.load()["on"] is False


def test_tunnel_from_window(qapp, picky, server, tmp_path, monkeypatch):
    from trunkline import aiconfig, aipanel
    from test_ai import socket_port
    from test_tunnel import up
    port = socket_port(); monkeypatch.setattr(aiconfig, "PORT", port); monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh")
    keyring.set_keyring(Mem()); said = []; monkeypatch.setattr(A, "message", lambda par, title, text, *a, **k: said.append(title) or A.B.Yes)
    w = A.Window(); w.show()
    for srv, works in ((picky, True), (server, False)):
        w.connect_to(sites.Site("127.0.0.1", srv[0], "root", srv[1]), ""); until(lambda: w.session and w.right.path)
        d = aipanel.SetupDialog(w, w.site); d.show(); d.tabs.setCurrentIndex(3); d.address.setText("0.0.0.0"); d.share.click(); assert "outside" in d.said.text() and not aiconfig.load().get("tunnels")or not works
        d.address.setText("127.0.0.3"); d.address.editingFinished.emit(); assert "Saved" in d.said.text() and f"http://127.0.0.3:{port}/mcp" in d.where.toPlainText()
        if SHOT: QTest.qWait(300); d.grab().save(SHOT.replace(".png", "-tunnel.png"))
        d.close(); assert aipanel.SetupDialog(w, w.site).share.isChecked(); said.clear(); w.a_ai.trigger()
        if works: until(lambda: w.tunnel); assert up("127.0.0.3", port) and "tunnel" in w.ai_light.text() and not said; w.a_ai.trigger(); until(lambda: not up("127.0.0.3", port)); w.a_ai.trigger(); until(lambda: w.tunnel)
        else: until(lambda: said); assert said == ["n8n tunnel"] and w.tunnel is None and w.ai.on()
        w.disconnect_(); assert w.tunnel is None and not w.ai.on(); until(lambda: not up("127.0.0.3", port))
    w.close()


def test_dialog(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path); keyring.set_keyring(Mem())
    s = sites.Site("192.168.1.50", 22, "pi"); sites.put_site(s); sites.set_secret(s, "pw")
    d = A.ConnectDialog(); d.show(); d.list.setCurrentRow(0)
    assert d.site().id == s.id and d.password.text() == "pw" and d.keep.isChecked()
    d.name.setText("n8n Pi"); assert d.site().shown == "n8n Pi  (pi@192.168.1.50:22)" and d.site().id == s.id
    d.fill(sites.Site("192.168.1.50", 22, "pi", name="n8n Pi")); QTest.keyClicks(d.host, "9"); assert d.name.text() == ""     # another server now
    d.name.setText("mine"); QTest.keyClicks(d.host, "9"); assert d.name.text() == "mine"; d.fill(s)
    if SHOT: QTest.qWait(300); d.grab().save(SHOT.replace(".png", "-dialog.png"))
    d.close(); d = A.ConnectDialog(None, s, "No", "typed", True, False); d.show()
    assert (d.password.text(), d.keep.isChecked(), d.save.isChecked()) == ("typed", True, False) and d.ok.isDefault()
    assert [b.text() for b in d.findChildren(A.QPushButton) if b.isDefault()] == ["Connect"]
    if SHOT: QTest.qWait(300); d.grab().save(SHOT.replace(".png", "-retry.png"))
    QTest.keyClick(d.password, Qt.Key.Key_Return); assert d.result() == 1
