"""One file pane. Either pane can show this computer or the server."""
import stat
import time

from PySide6.QtCore import (QAbstractTableModel, QFile, QMimeData, QModelIndex, Qt,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileIconProvider,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QStyle, QToolButton, QTreeView,
                               QVBoxLayout, QWidget)

from . import work
from .archive import kind
from .core import LocalFS

COLS = ("Name", "Size", "Modified", "Mode")


def nice_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def message(parent, title, text, icon=QMessageBox.Icon.Warning,
            buttons=QMessageBox.StandardButton.Ok, default=None, details=""):
    box = QMessageBox(icon, title, text, buttons, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)   # file names are not markup
    if default:
        box.setDefaultButton(default)
    if details:
        box.setDetailedText(details)
    return box.exec()


class Model(QAbstractTableModel):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane
        self.rows = []
        self.order = (0, Qt.SortOrder.AscendingOrder)
        icons = QFileIconProvider()
        self.dir_icon = icons.icon(QFileIconProvider.IconType.Folder)
        self.file_icon = icons.icon(QFileIconProvider.IconType.File)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLS)

    def headerData(self, i, way, role=Qt.ItemDataRole.DisplayRole):
        if way == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLS[i]

    def data(self, ix, role=Qt.ItemDataRole.DisplayRole):
        e, c = self.rows[ix.row()], ix.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 0:
                return e.name
            if c == 1:
                return "" if e.is_dir else nice_size(e.size)
            if c == 2:
                return time.strftime("%Y-%m-%d %H:%M", time.localtime(e.mtime)) if e.mtime else ""
            return stat.filemode(e.mode) if e.mode else ""
        if role == Qt.ItemDataRole.DecorationRole and c == 0:
            return self.dir_icon if e.is_dir else self.file_icon
        if role == Qt.ItemDataRole.TextAlignmentRole and c == 1:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

    def flags(self, ix):
        f = super().flags(ix)
        return f | Qt.ItemFlag.ItemIsDragEnabled if ix.isValid() else f

    def mimeTypes(self):
        return ["text/uri-list", "application/x-trunkline"]

    def mimeData(self, indexes):
        m = QMimeData()
        m.setData("application/x-trunkline", b"1")
        if not self.pane.fs().remote:            # so Explorer or Finder can take it
            m.setUrls([QUrl.fromLocalFile(p) for p in self.pane.selected()])
        return m

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self._sort()
        self.endResetModel()

    def _sort(self):
        c, way = self.order
        key = [lambda e: e.name.lower(), lambda e: e.size, lambda e: e.mtime,
               lambda e: e.mode][c]
        self.rows.sort(key=key, reverse=way == Qt.SortOrder.DescendingOrder)
        self.rows.sort(key=lambda e: not e.is_dir)

    def sort(self, col, way=Qt.SortOrder.AscendingOrder):
        self.order = (col, way)
        self.set_rows(self.rows)


class View(QTreeView):
    """The list of files. Name takes the space that is left, and every divider can
    be dragged. (Qt's own Stretch mode does the first, but locks that divider.)"""
    dropped = Signal(object, list)               # source view or None, local paths
    NAME_MIN = 120

    def set_columns(self, widths):
        """Call once, with the model in place. widths: the columns after Name."""
        self.extra = 0                           # how far the user made the columns differ from the list's width
        self.fitting = False
        self.header().setStretchLastSection(False)
        for c, w in enumerate(widths, 1):
            self.setColumnWidth(c, w)
        self.header().sectionResized.connect(self._resized)
        self.fit()

    def fit(self):
        others = self.header().length() - self.columnWidth(0)
        self.fitting = True
        self.setColumnWidth(0, max(self.NAME_MIN, self.viewport().width() - others + self.extra))
        self.fitting = False

    def show_column(self, c, on):
        if on == self.isColumnHidden(c):
            self.fitting = True                  # hiding counts as a resize, but it isn't the user's
            self.setColumnHidden(c, not on)
            self.fit()

    def _resized(self, *_):
        if not self.fitting:
            self.extra = self.header().length() - self.viewport().width()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "extra") and ev.size().width() != ev.oldSize().width():
            self.fit()

    def _ok(self, ev):
        return (isinstance(ev.source(), View) and ev.source() is not self) or (
            ev.source() is None and ev.mimeData().hasUrls())

    def dragEnterEvent(self, ev):
        if self._ok(ev):
            ev.setDropAction(Qt.DropAction.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, ev):
        if not self._ok(ev):
            return ev.ignore()
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()
        paths = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        self.dropped.emit(ev.source(), paths)


class Pane(QWidget):
    focused = Signal(object)
    cdHere = Signal(object)
    copyWanted = Signal(object)
    moveWanted = Signal(object)
    status = Signal(str)
    editWanted = Signal(object, str)             # this pane, a file in it
    editorWanted = Signal()
    moved = Signal(object)                       # it now shows another computer

    archiveWanted = Signal(object, str)
    clipCopy = Signal(object)
    clipPaste = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.local = LocalFS()
        self.sessions = []                       # every server this pane could show
        self.shown = None                        # whose files are listed: a session, or self.local
        self.places = {}                         # the last folder on each server
        self.path = ""
        self.ticket = 0
        self.heading = None                      # the folder being opened, or the one on show
        self.local_pool = work.pool("local")     # each server brings a pool of its own

        self.where = QComboBox()
        self.where.addItem("This computer")
        self.where.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.where.currentIndexChanged.connect(lambda _: self.switched())
        self.edit = QLineEdit()
        self.edit.setAccessibleName("Folder path")
        self.edit.returnPressed.connect(lambda: (self.go(self.edit.text()), self.view.setFocus()))
        for key in ("Ctrl+Return", "Ctrl+Enter"):    # pressed while still in the path box
            s = QShortcut(QKeySequence(key), self.edit)
            s.setContext(Qt.ShortcutContext.WidgetShortcut)
            s.activated.connect(lambda: self.copyWanted.emit(self))
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(self.where)
        bar.addWidget(self.edit, 1)
        S = QStyle.StandardPixmap
        for icon, tip, fn in (
                (S.SP_FileDialogToParent, "Up one folder (Backspace)", self.up),
                (S.SP_DirHomeIcon, "Home folder", lambda: self.go(None)),
                (S.SP_BrowserReload, "Refresh (Ctrl+R)", self.refresh)):
            b = QToolButton()
            b.setIcon(self.style().standardIcon(icon))
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            bar.addWidget(b)

        self.model = Model(self)
        self.view = v = View()
        v.setModel(self.model)
        v.setRootIsDecorated(False)
        # Windows 11 draws a selected row in a gray that is easy to miss.
        v.setStyleSheet("QTreeView::item:selected{background:#1a66c2;color:white}")
        v.setUniformRowHeights(True)
        v.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        v.setSortingEnabled(True)
        v.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        v.set_columns((80, 130, 90))
        v.activated.connect(lambda ix: self.open(self.model.rows[ix.row()]))
        v.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        v.customContextMenuRequested.connect(self.menu)
        v.selectionModel().selectionChanged.connect(lambda *_: self.count())
        v.installEventFilter(self)

        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.calm = QTimer(self, singleShot=True, interval=5000)
        self.calm.timeout.connect(self.count)
        box = QVBoxLayout(self)
        box.setContentsMargins(4, 4, 4, 2)
        box.addLayout(bar)
        box.addWidget(v, 1)
        box.addWidget(self.info)

        # Bound to the list only, so the terminal keeps its own keys.
        # Laptops often keep the F keys for themselves, hence Ctrl+Enter.
        for key, fn in (("F5", lambda: self.copyWanted.emit(self)),
                        ("Ctrl+Return", lambda: self.copyWanted.emit(self)),
                        ("Ctrl+Enter", lambda: self.copyWanted.emit(self)),
                        ("F6", lambda: self.moveWanted.emit(self)),
                        ("Ctrl+Shift+Return", lambda: self.moveWanted.emit(self)),
                        ("Ctrl+Shift+Enter", lambda: self.moveWanted.emit(self)), ("F2", self.rename),
                        ("F7", self.mkdir), ("Del", self.delete), ("Backspace", self.up),
                        ("Ctrl+R", self.refresh), ("Ctrl+C", lambda: self.clipCopy.emit(self)),
                        ("Ctrl+V", lambda: self.clipPaste.emit(self))):
            s = QShortcut(QKeySequence(key), v)
            # PySide drops a context= given along with the callback, which makes
            # the key window-wide: dead with two panes, and lost to the terminal.
            s.setContext(Qt.ShortcutContext.WidgetShortcut)
            s.activated.connect(fn)

    def eventFilter(self, obj, ev):
        if ev.type() == ev.Type.FocusIn:
            self.focused.emit(self)
        return super().eventFilter(obj, ev)

    # -- where we are
    @property
    def session(self):
        """The server this pane is on, or None for this computer."""
        i = self.where.currentIndex()
        return self.sessions[i - 1] if 0 < i <= len(self.sessions) else None

    def is_remote(self):
        return self.session is not None

    def ready(self):
        """False while the list still belongs to the place this pane was on before."""
        return self.shown is (self.session or self.local)

    def fs(self):
        return self.session.browse if self.is_remote() else self.local

    def transfer_fs(self):
        return self.session.transfer if self.is_remote() else self.local

    def pool(self):
        return self.session.pool if self.is_remote() else self.local_pool

    def set_sessions(self, sessions, name, icon):
        """Offer these servers. A pane whose server is gone drops back to this computer."""
        now = self.session
        sessions = [s for s in sessions if s.browse]
        self.where.blockSignals(True)
        while self.where.count() > 1:
            self.where.removeItem(1)
        self.sessions = sessions
        for s in sessions:
            self.where.addItem(icon(s), name(s))
            self.where.setItemData(self.where.count() - 1, s.label, Qt.ItemDataRole.ToolTipRole)
        self.where.setCurrentIndex(sessions.index(now) + 1 if now in sessions else 0)
        self.where.blockSignals(False)
        self.places = {k: v for k, v in self.places.items() if k is self.local or k in sessions}
        if now and now not in sessions:
            self.switched()

    def show_session(self, session, path=None):
        if session in self.sessions:
            self.where.blockSignals(True)
            self.where.setCurrentIndex(self.sessions.index(session) + 1)
            self.where.blockSignals(False)
            self.switched(path)

    def switched(self, path=None):
        """Another place is chosen. Empty the list at once, so that nothing in it
        can be taken for a file on the new one."""
        if not self.ready():
            self.path = ""
            self.edit.clear()
            self.model.set_rows([])
        self.go(path or self.places.get(self.session or self.local), fall_back=path is None)
        self.moved.emit(self)

    def go(self, path, select=None, said="", fall_back=False):
        self.ticket += 1
        ticket, fs, source = self.ticket, self.fs(), self.session or self.local
        same = path is not None and path == self.path
        self.heading = path

        def job():
            if fall_back and path is not None:
                try:
                    real = fs.real(path)
                    return real, fs.listdir(real)
                except OSError:                  # that folder is gone, so start at home
                    pass
            real = fs.home() if path is None or fall_back else fs.real(path)
            return real, fs.listdir(real)

        def done(r):
            if ticket != self.ticket:
                return                           # the user has moved on
            keep = {self.model.rows[i.row()].name
                    for i in self.view.selectionModel().selectedRows()} if same else set()
            if select:
                keep = {select} if isinstance(select, str) else set(select)
            self.shown, self.path, self.heading = source, r[0], r[0]
            self.places[source] = r[0]
            self.edit.setText(r[0])
            self.model.set_rows(r[1])
            self.view.show_column(3, fs.has_modes)   # Windows has no such modes
            sel, first = self.view.selectionModel(), None
            found = [self.model.index(i, 0) for i, e in enumerate(self.model.rows) if e.name in keep]
            if select and found:
                first = found[0]
                self.view.setCurrentIndex(first)
            for ix in found:
                sel.select(ix, sel.SelectionFlag.Select | sel.SelectionFlag.Rows)
            if first:
                self.view.scrollTo(first, QAbstractItemView.ScrollHint.PositionAtCenter)
            self.count()
            if said:
                self.announce(said)

        def failed(e):
            if ticket == self.ticket:
                self.edit.setText(self.path)
                self.heading = self.path
                self.info.setText(f"Can't open that folder: {e}")
        self.calm.stop()
        self.info.setStyleSheet("")
        self.info.setText("Loading…")
        work.run(self.pool(), job, done, failed)

    def announce(self, text, good=True):
        """Say it where the user is looking: right under the files."""
        self.info.setText(text)
        self.info.setStyleSheet(f"background:{'#1f7a3d' if good else '#a85d00'};color:white;font-weight:bold;padding:2px 6px;border-radius:3px")
        self.calm.start()

    def at(self, folder):
        """Showing this folder, and not on the way to another."""
        return self.ready() and self.path == folder == self.heading

    def refresh(self):
        if not self.ready():
            self.switched()
        elif self.heading == self.path:          # else the user has just opened another folder
            self.go(self.path)

    def up(self):
        if self.path:
            self.go(self.fs().parent(self.path), select=self.fs().basename(self.path))

    def count(self):
        if self.calm.isActive():                 # leave an announcement up for its few seconds
            return
        self.info.setStyleSheet("")
        n = len(self.view.selectionModel().selectedRows())
        self.info.setText(f"{len(self.model.rows)} item{'' if len(self.model.rows) == 1 else 's'}" + (f", {n} selected" if n else ""))

    def entries(self):
        return [self.model.rows[i.row()] for i in self.view.selectionModel().selectedRows()]

    def selected(self):
        out = []
        for e in self.entries():
            try:
                out.append(self.fs().join(self.path, e.name))
            except ValueError as x:
                self.status.emit(str(x))
        return out

    # -- actions
    def open(self, e):
        try:
            path = self.fs().join(self.path, e.name)
        except ValueError as x:
            return self.status.emit(str(x))
        if e.is_dir:
            self.go(path)
        elif self.is_remote() or self.use_editor(path):
            self.editWanted.emit(self, path)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def use_editor(self, path):
        """Whether double-clicking this file on this computer means the chosen editor. The window decides."""
        return False

    def _change(self, fs, job, select=None):
        """`fs` was taken before any question to the user: the pane may show another
        computer by the time of the answer."""
        path = self.path

        def finish(err=None):
            if self.at(path) and self.fs() is fs:
                self.go(path, select=None if err else select)
            if err:
                message(self, "Trunkline", str(err))
        work.run(fs.session.pool if fs.remote else self.local_pool, job, lambda _: finish(), finish)

    def mkdir(self):
        if not self.ready():
            return
        fs, folder = self.fs(), self.path
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if ok and name:
            self._change(fs, lambda: fs.mkdir(fs.join(folder, name)), name)

    def rename(self):
        es = self.entries()
        if len(es) != 1:
            return
        old, fs, folder = es[0].name, self.fs(), self.path
        name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old)
        if ok and name and name != old:
            self._change(fs, lambda: fs.rename(fs.join(folder, old), fs.join(folder, name)), name)

    def delete(self):
        paths = self.selected()
        if not paths:
            return
        fs = self.fs()
        what = fs.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} items"
        B = QMessageBox.StandardButton
        if fs.remote:
            text = (f"Permanently delete {what} from {self.session.label}?\n\n"
                    "Folders go with everything in them. The server has no trash, "
                    "so this can't be undone.")
        else:
            text = f"Move {what} to the trash?"
        if message(self, "Delete", text, QMessageBox.Icon.Question, B.Yes | B.Cancel,
                   B.Cancel, "\n".join(paths)) != B.Yes:
            return
        if fs.remote:
            self._change(fs, lambda: [fs.remove_tree(p) for p in paths])
        else:
            left = [p for p in paths if not trash(p)]
            self.refresh()
            if left:
                message(self, "Delete", "These couldn't be moved to the trash, so they "
                        "are still there:\n\n" + "\n".join(left))

    def menu(self, pos):
        m = QMenu(self)
        self.fill(m)
        m.exec(self.view.viewport().mapToGlobal(pos))

    def fill(self, m):
        """What can be done here, for the right-click menu and the Files menu."""
        n = len(self.entries())
        for text, fn, on in (
                ("Copy to other pane\tCtrl+Enter", lambda: self.copyWanted.emit(self), n),
                ("Move to other pane\tCtrl+Shift+Enter", lambda: self.moveWanted.emit(self), n),
                ("Copy\tCtrl+C", lambda: self.clipCopy.emit(self), n),
                ("Paste\tCtrl+V", lambda: self.clipPaste.emit(self), True),
                ("Edit", lambda: self.editWanted.emit(self, self.selected()[0]),
                 n == 1 and not self.entries()[0].is_dir and self.selected()),
                ("Choose editor…", self.editorWanted.emit, True), (None, None, 0),
                ("Rename…\tF2", self.rename, n == 1), ("Delete…\tDel", self.delete, n),
                (None, None, 0),
                ("Compress or encrypt…", lambda: self.archiveWanted.emit(self, "compress"), n),
                ("Extract", lambda: self.archiveWanted.emit(self, "extract"),
                 n == 1 and not self.entries()[0].is_dir and kind(self.entries()[0].name)),
                (None, None, 0), ("New folder…\tF7", self.mkdir, True),
                ("Refresh\tCtrl+R", self.refresh, True),
                ("Open terminal here", lambda: self.cdHere.emit(self), True)):
            if text is None:
                m.addSeparator()
            else:
                a = m.addAction(text)
                a.setEnabled(bool(on))
                a.triggered.connect(lambda _=False, fn=fn: fn())


def trash(path):
    r = QFile.moveToTrash(path)
    return r[0] if isinstance(r, tuple) else bool(r)
