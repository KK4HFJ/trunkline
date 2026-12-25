import io, os, stat, subprocess, tarfile, threading, zipfile
import pytest
from trunkline import archive as ar, core
from test_core import L, server, sess, tree   # noqa: F401


@pytest.fixture(params=["local", "remote"])
def fs(request): return L if request.param == "local" else request.getfixturevalue("sess").transfer


def run(*a): return subprocess.run(a, capture_output=True, text=True)


@pytest.mark.parametrize("end,pw", [(".zip", ""), (".zip", "corr\u00e9ct horse"), (".tar.gz", "")])
def test_round_trip(fs, tmp_path, end, pw):
    src = tmp_path / "-odd 'name"; tree(src); out = tmp_path / ("pack" + end)
    assert ar.compress(fs, [str(src)], str(out), pw) == []
    assert not list(tmp_path.glob("*.part"))
    if end == ".zip":                                   # a second program agrees
        assert run("7z", "t", f"-p{pw}", str(out)).returncode == 0
        info = run("7z", "l", "-slt", f"-p{pw}", str(out)).stdout
        assert ("AES-256" in info) == bool(pw)
        if pw: assert run("7z", "t", "-pwrong", str(out)).returncode != 0
    got, bad = ar.extract(fs, str(out), pw); assert bad == [] and got == str(tmp_path / "pack")
    assert run("diff", "-r", str(src), f"{got}/{src.name}").returncode == 0
    assert stat.S_IMODE(os.stat(f"{got}/{src.name}/sub/run me's.sh").st_mode) == 0o750
    assert ar.extract(fs, str(out), pw)[0].endswith("pack (2)")
    with pytest.raises(FileExistsError): ar.compress(fs, [str(src)], str(out))


def test_password_rules(fs, tmp_path):
    f = tmp_path / "f"; f.write_text("secret text"); z = tmp_path / "f.zip"
    ar.compress(fs, [str(f)], str(z), "pw"); assert b"secret text" not in z.read_bytes()
    assert stat.S_IMODE(z.stat().st_mode) == 0o600
    for pw in ("", "nope"):
        with pytest.raises(ar.NeedPassword): ar.extract(fs, str(z), pw)
    os.rename(f, tmp_path / "g"); assert sorted(os.listdir(tmp_path))[-2:] == ["f.zip", "g"]


def test_7zip_made(fs, tmp_path):
    (tmp_path / "a.txt").write_text("hello"); z = str(tmp_path / "x.zip")
    run("7z", "a", "-ppw", "-mem=AES256", z, str(tmp_path / "a.txt"))
    assert open(ar.extract(fs, z, "pw")[0] + "/a.txt").read() == "hello"


def test_hostile_archives(fs, tmp_path):
    box = tmp_path / "box"; box.mkdir(); z = box / "e.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../evil", "x"); f.writestr("/tmp/evil-abs", "x"); f.writestr("ok", "fine")
        i = zipfile.ZipInfo("ln"); i.create_system = 3; i.external_attr = 0o120777 << 16; f.writestr(i, "/etc")
    out, bad = ar.extract(fs, str(z)); assert os.listdir(out) == ["ok"] and len(bad) == 3
    t = box / "e.tar.gz"
    with tarfile.open(t, "w:gz") as f:
        for n in ("ok", "../evil"): i = tarfile.TarInfo(n); i.size = 1; f.addfile(i, io.BytesIO(b"x"))
    try: ar.extract(fs, str(t))
    except OSError: pass
    assert not (box / "evil").exists() and not (tmp_path / "evil").exists() and not os.path.exists("/tmp/evil-abs")


def test_junk_and_cancel(fs, tmp_path):
    for n in ("j.zip", "j.tar.gz"):
        (tmp_path / n).write_bytes(b"not an archive")
        with pytest.raises(OSError): ar.extract(fs, str(tmp_path / n))
    big = tmp_path / "big"; big.write_bytes(os.urandom(4_000_000)); ev = threading.Event(); ev.set()
    for n in ("b.zip", "b.tar.gz"):
        with pytest.raises(core.Cancelled): ar.compress(fs, [str(big)], str(tmp_path / n), cancel=ev)
    assert sorted(set(os.listdir(tmp_path)) - {"app"}) == ["big", "j.tar.gz", "j.zip"]
