"""Run slow work off the GUI thread and bring the result back to it."""
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, Signal, Slot


class _Hop(QObject):
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._do, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _do(self, fn):
        fn()


_hop = None


def on_gui(fn):
    _hop.call.emit(fn)


def start():
    global _hop
    _hop = _Hop()


def pool(name):
    return ThreadPoolExecutor(1, thread_name_prefix=name)


def run(where, job, done=lambda r: None, failed=lambda e: None):
    def body():
        try:
            r = job()
        except BaseException as e:
            on_gui(lambda e=e: failed(e))
        else:
            on_gui(lambda: done(r))
    where.submit(body)
