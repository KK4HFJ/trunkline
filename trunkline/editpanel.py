"""The window's side of editing server files: choosing an editor, watching for
saves, and saying what happened."""
import os
import time

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMenu, QMessageBox, QToolButton

from . import editing, work
from .panes import message

B, I = QMessageBox.StandardButton, QMessageBox.Icon
OTHER = "Another program…"
HANDED_ON = 10           # an editor that ends sooner than this has passed the file to a window it already had


class Edits(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        self.items, self.opening, self.programs = [], set(), []
        self.pool = work.pool("edit")            # with a channel of its own, so a long copy can't hold up a save
        self.button = QToolButton(autoRaise=True)
        self.button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.list = QMenu(self.button)
        self.list.aboutToShow.connect(self.fill)
        self.button.setMenu(self.list)
        self.button.hide()
        self.clock = QTimer(self, interval=700)
        self.clock.timeout.connect(self.look)

    # -- which editor
    def command(self):
        """The chosen editor, asking the first time if there is more than one."""
        saved = self.w.settings.value("editor", "")
        if saved and os.path.exists(saved):
            return editing.command_for(saved)
        found = editing.editors()
        if len(found) == 1:
            return found[0][1]
        return self.choose()

    def chosen(self):
        """True once the user has picked an editor."""
        return os.path.exists(self.w.settings.value("editor", "") or "")

    def choose(self):
        found = editing.editors()
        names = [n for n, _ in found] + [OTHER]
        saved = self.w.settings.value("editor", "")
        now = next((i for i, (_, c) in enumerate(found) if c[-1] == saved), 0)
        name, ok = QInputDialog.getItem(self.w, "Choose editor", "Open files for editing in:", names, now, False)
        if not ok:
            return None
        if name == OTHER:
            path, _ = QFileDialog.getOpenFileName(self.w, "Choose an editor", "",
                                                  "Programs (*.exe)" if os.name == "nt" else "")
            if not path:
                return None
            self.w.settings.setValue("editor", path)
            return editing.command_for(path)
        command = dict(found)[name]
        self.w.settings.setValue("editor", command[0] if len(command) == 1 else "")
        return command

    def start(self, path, how="text"):
        if how == "view":
            return QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        if command := self.command():
            try:
                self.programs = [p for p in self.programs if p.poll() is None]
                self.programs.append(editing.launch(command, path))
                return self.programs[-1]
            except OSError as e:
                message(self.w, "Couldn't start the editor", f"{command[0]}\n\n{e}\n\nRight-click a file and "
                        "choose \"Choose editor…\" to pick another.")

    def show(self, e):
        """Open a server file's copy, and remember in what."""
        e.closed = e.how == "view"               # a picture isn't being edited
        e.program = self.start(e.local, e.how)
        if e.program:
            e.editor, e.since = e.program.args[0], time.monotonic()
        self.refresh()

    def gone(self):
        """Notice editors that have been closed. One window can hold several files, so when it
        ends, so do the files that were handed on to it."""
        for e in self.items:
            if e.program and e.program.poll() is not None:
                e.program, lasted = None, time.monotonic() - e.since
                if lasted > HANDED_ON:
                    for x in self.items:
                        if x is e or (x.editor == e.editor and not x.program):
                            x.closed = True
                    self.refresh()

    def listed(self):
        return [e for e in self.items if not e.closed or e.busy or e.unsent()]

    # -- opening
    def open(self, pane, path):
        if not pane.is_remote():
            return self.start(path)
        session, site = pane.session, pane.session.id
        if (site, path) in self.opening:
            return
        self.opening.add((site, path))
        name = path.rsplit("/", 1)[-1]
        self.w.statusBar().showMessage(f"Opening {name}…")
        known = list(self.items)

        def job():
            fs = session.open_fs()
            try:
                real = fs.real(path)
                old = next((e for e in known if (e.site, e.path) == (site, real)), None)
                return editing.fetch(fs, real, site, old)
            finally:
                fs.close()

        def done(r):
            edit = r
            self.opening.discard((site, path))
            if not any(e is edit for e in self.items):
                self.items.append(edit)
                self.clock.start()
            self.refresh()
            self.w.statusBar().showMessage(f"{edit.name} is open. Each time you save it, it goes back to "
                                           f"{session.title}.", 10000)
            self.show(edit)

        def failed(e):
            self.opening.discard((site, path))
            self.w.statusBar().clearMessage()
            if isinstance(e, editing.Refused):
                pane.announce(str(e), good=False)
            else:
                message(self.w, "Couldn't open the file", f"{path}\n\n{e or type(e).__name__}")
        work.run(self.pool, job, done, failed)

    # -- saving
    def look(self):
        self.gone()
        for e in self.items:
            if e.poll():
                e.closed = e.how == "view"       # somebody still has it open after all
                self.send(e)

    def send(self, e, force=False):
        session = self.w.login(e.site)
        if session is None or session.browse is None:
            e.tried = editing.digest(e.read())
            self.refresh()
            return self.tell(f"{e.name} is saved on this computer only. It goes to the server when you "
                             f"connect to {e.site} again.", good=False)
        e.busy = True

        def job():
            fs = session.open_fs()
            try:
                editing.push(fs, e, force)
            finally:
                fs.close()

        def done(_):
            e.busy = False
            self.refresh()
            folder = e.path.rsplit("/", 1)[0] or "/"
            said = f"\u2713 Saved {e.name} to {session.title}"
            shown = [p for p in (self.w.left, self.w.right) if p.session is session and p.at(folder)]
            for p in shown:
                p.go(folder, select=e.name, said=said)
            self.w.statusBar().showMessage(said, 8000)

        def failed(x):
            e.busy = False
            try:
                e.tried = x.args[0] if isinstance(x, editing.Conflict) else editing.digest(e.read())
            except OSError:
                pass
            self.refresh()
            if session not in self.w.sessions:    # the link dropped halfway
                return self.tell(f"{e.name} didn't reach the server. It goes when you connect again.", good=False)
            if isinstance(x, editing.Conflict):
                return self.settle(e, x.args[1])
            message(self.w, "Not saved to the server", f"{e.path}\n\n{x or type(x).__name__}\n\n"
                    f"Your version is safe on this computer:\n{e.local}")
        work.run(self.pool, job, done, failed)

    def settle(self, e, gone):
        what = "was deleted from the server" if gone else "changed on the server"
        box = QMessageBox(I.Warning, "The server's copy changed", f"{e.name} {what} after you opened it, so your save "
                          f"wasn't sent.\n\nYour version is safe on this computer:\n{e.local}", parent=self.w)
        use = box.addButton("Put it back" if gone else "Replace it with mine", QMessageBox.ButtonRole.DestructiveRole)
        leave = box.addButton("Leave the server alone", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(leave)
        QApplication.alert(self.w)
        box.exec()
        if box.clickedButton() is use:
            self.send(e, force=True)

    def back_online(self, session):
        """Send what was saved while the connection was down."""
        for e in self.items:
            if e.site == session.id and not e.busy and e.unsent():
                self.send(e)

    # -- saying so
    def tell(self, text, good=True):
        self.w.active.announce(text, good)
        self.w.statusBar().showMessage(text, 10000)
        QApplication.alert(self.w)

    def refresh(self):
        n, late = len(self.listed()), sum(e.unsent() for e in self.items)
        self.button.setVisible(n > 0)
        self.button.setText(f"Editing {n} file{'' if n == 1 else 's'}" + (f", {late} not on the server" if late else ""))
        self.button.setStyleSheet("QToolButton{color:white;background:#a85d00;font-weight:bold;padding:1px 8px}"
                                  if late else "QToolButton{padding:1px 8px}")
        if not self.items:
            self.clock.stop()

    def fill(self):
        self.list.clear()
        for e in self.listed():
            m = self.list.addMenu(f"{e.name}  ({e.site})" + ("  not on the server" if e.unsent() else ""))
            m.addAction("Open again", lambda e=e: self.show(e))
            m.addAction("Save to the server now", lambda e=e: self.send(e))
            m.addAction("Done editing", lambda e=e: self.finish(e))

    def finish(self, e):
        if e.busy or (e.unsent() and message(
                self.w, "Done editing", f"{e.name} has changes that aren't on the server. Throw them away?",
                I.Warning, B.Discard | B.Cancel, B.Cancel) != B.Discard):
            return
        self.items = [x for x in self.items if x is not e]
        e.forget()
        self.refresh()

    def may_close(self):
        """Ask before closing with files open: later saves would go nowhere."""
        self.gone()
        late = [e for e in self.items if e.busy or e.unsent()]
        open_ = [e for e in self.listed() if e not in late]
        text = []
        if open_:
            text.append("Opened for editing, with every save so far on the server:\n" + "\n".join(
                f"{e.path}  ({e.site})" for e in open_) + "\n\nIf you have closed "
                f"{'it' if len(open_) == 1 else 'them'} in the editor, nothing is lost. Saves made after Trunkline "
                "closes don't go to the server.")
        if late:
            text.append("Changes that aren't on the server. They stay on this computer:\n" + "\n".join(
                e.local for e in late))
        text = "\n\n".join(text)
        if text and message(self.w, "Close Trunkline?", text, I.Question, B.Close | B.Cancel, B.Cancel) != B.Close:
            return False
        self.clock.stop()
        for e in self.items:
            if e not in late:
                e.forget()
        self.items = []
        return True
