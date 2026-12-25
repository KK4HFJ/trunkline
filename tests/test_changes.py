"""Changed lines, and editing with this computer standing in for the server. Runs everywhere."""
import os, time
import pytest
from trunkline import changes, core, editing

L = core.LocalFS()


def body(a, b): return changes.compare(a, b)[1].split("\n")


def test_changed_lines_only():
    old = "".join(f"line {i}\n" for i in range(1, 501)); new = old.replace("line 250\n", "line two-fifty\nextra\n")
    said, text = changes.compare(old, new); assert said == "2 lines added, 1 line removed. Unchanged lines are left out."
    assert text.split("\n") == ["      ...", "  248   line 248", "  249   line 249", "  250 - line 250", "  250 + line two-fifty", "  251 + extra", "  251   line 251", "  252   line 252", "      ..."]
    # neighbors share context without repeating it; the ends work too
    assert body("a\nb\nc\nd\ne\n", "A\nb\nc\nd\nE\n") == ["    1 - a", "    1 + A", "    2   b", "    3   c", "    4   d", "    5 - e", "    5 + E"]
    assert body("", "x") == ["    1 - ", "    1 + x"] and changes.compare("x\n", "x\n") == ("Nothing changes: the file already has exactly this content.", "")


def test_every_change_is_mentioned():
    c = lambda a, b: changes.compare(a, b)[0]
    assert c("a\nb\n", "a\r\nb\r\n") == "Line endings change from Linux style to Windows style."
    assert "Line endings change from Windows style to mixed" in c("a\r\nb\r\n", "a\r\nb\n")
    assert c("a\r\nb\nc\n", "a\nb\r\nc\n") == "Some line endings change."
    assert "loses its line ending" in c("a\nb\n", "a\nb") and "gains" in c("a", "a\n")
    import random; r = random.Random(4)
    for _ in range(3000):       # what is shown must be enough to rebuild the new file from the old
        mk = lambda: "\n".join(r.choice(["a", "b", "", "c", "  a"]) for _ in range(r.randint(0, 9)))
        a, b = mk(), mk(); rows = body(a, b); A = a.split("\n"); B = b.split("\n"); assert changes.compare(a, b)[0]
        gone = {int(x[:5]): x[8:] for x in rows if x[6:7] == "-"}; come = {int(x[:5]): x[8:] for x in rows if x[6:7] == "+"}
        assert all(A[n - 1] == t for n, t in gone.items()); left = iter(t for i, t in enumerate(A, 1) if i not in gone)
        assert [come[i] if i in come else next(left) for i in range(1, len(A) - len(gone) + len(come) + 1)] == B
    t = time.time(); changes.compare("x\n" * 400_000, "x\n" * 200_000 + "y\n" + "x\n" * 200_000); assert time.time() - t < 5
    mk = lambda: "\n".join(str(r.randint(0, 150)) for _ in range(2400)); t = time.time(); changes.compare(mk(), mk()); assert time.time() - t < 10


def settle(e, n=4): return [e.poll() for _ in range(n)]


def test_edit_and_save(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); f = tmp_path / "server" / "conf.txt"; f.parent.mkdir(); f.write_bytes(b"one\n")
    e = editing.fetch(L, str(f), "s"); assert e.read() == b"one\n" and not any(settle(e)) and not e.unsent() and os.path.basename(e.local) == "conf.txt"
    open(e.local, "wb").write(b"two\n"); assert settle(e) == [False, True, False, False] and e.unsent()        # seen once it is still, and once only
    editing.push(L, e); assert f.read_bytes() == b"two\n" and not e.unsent() and not any(settle(e))
    # an editor that swaps the file in, as vim does
    new = e.local + "~"; open(new, "wb").write(b"three\n"); os.replace(new, e.local); assert any(settle(e)); editing.push(L, e); assert f.read_bytes() == b"three\n"
    # somebody else changed it: refuse, then do as told
    f.write_bytes(b"theirs!\n"); open(e.local, "wb").write(b"mine\n")
    with pytest.raises(editing.Conflict) as x: editing.push(L, e)
    assert x.value.args == (editing.digest(b"mine\n"), False) and f.read_bytes() == b"theirs!\n"; editing.push(L, e, force=True); assert f.read_bytes() == b"mine\n"
    f.unlink(); open(e.local, "wb").write(b"back\n")
    with pytest.raises(editing.Conflict) as x: editing.push(L, e)
    assert x.value.args[1]; editing.push(L, e, True); assert f.read_bytes() == b"back\n"
    # opening it again: a newer server copy comes down, unsent work stays
    f.write_bytes(b"newer one\n"); assert editing.fetch(L, str(f), "s", e) is e and e.read() == b"newer one\n" and not any(settle(e))
    open(e.local, "wb").write(b"unsent\n"); f.write_bytes(b"and newer still\n"); editing.fetch(L, str(f), "s", e); assert e.read() == b"unsent\n"
    e.forget(); assert not os.path.exists(e.local) and not os.listdir(tmp_path / "app/edit")


def test_what_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); f = tmp_path / "x"
    for name, data in (("run.exe", b"MZ\0\0"), ("a.docm", b"PK\0"), ("big", None)):
        f = tmp_path / name; f.write_bytes(data or b"a" * (editing.MAX + 1))
        with pytest.raises(editing.Refused): editing.fetch(L, str(f), "s")
    with pytest.raises(editing.Refused): editing.fetch(L, str(tmp_path), "s")
    f = tmp_path / "p.png"; f.write_bytes(b"\x89PNG\0"); assert editing.fetch(L, str(f), "s").how == "view"
    f = tmp_path / "start.bat"; f.write_bytes(b"del x\r\n"); assert editing.fetch(L, str(f), "s").how == "text"      # shown in an editor, never run
    f = tmp_path / "u.txt"; f.write_bytes("hi".encode("utf-16")); assert editing.fetch(L, str(f), "s").how == "text"
    assert len(os.listdir(tmp_path / "app/edit")) == 3
    monkeypatch.setattr(editing.os, "name", "nt")
    for a, b in (("nul", "_nul"), ("COM1.txt", "_COM1.txt"), ("a:b?.txt", "a_b_.txt"), ("x.exe. ", "x.exe"), ("...", "file"), ("a&b%c.txt", "a_b_c.txt")): assert editing.local_name(a) == b


def test_only_what_notepad_would_open(tmp_path):
    f = lambda n, b=b"x": ((tmp_path / n).write_bytes(b), str(tmp_path / n))[1]
    got = {n: editing.notepad_opens(f(n)) for n in ("a.txt", "a.html", "a.no-such-kind", "a.bat")}; got["binary"] = editing.notepad_opens(f("b.no-such-kind", b"\0")); print("to the editor:", got)
    assert got == {"a.txt": os.name == "nt", "a.html": False, "a.no-such-kind": os.name == "nt", "a.bat": False, "binary": False}


def test_an_editor_is_found():
    found = editing.editors(); print("editors here:", found)
    if os.name == "nt": assert found[0][0] == "Notepad" and os.path.exists(found[0][1][0])
