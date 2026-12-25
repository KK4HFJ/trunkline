"""Gathers the license of every library that goes into the installer."""
import importlib.metadata as md
import re
import shutil
import sys
import sysconfig
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "build-licenses"
SKIP = {"trunkline", "pyinstaller", "pyinstaller-hooks-contrib", "pip", "setuptools", "wheel", "pytest", "iniconfig",
        "pluggy", "altgraph", "macholib", "pefile", "pywin32-ctypes-build"}


def needed():
    """Trunkline's requirements, and theirs, that are installed here."""
    todo, seen = ["trunkline"], {}
    while todo:
        name = re.sub(r"[-_.]+", "-", todo.pop()).lower()
        if name in seen:
            continue
        try:
            seen[name] = d = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        for r in d.requires or []:
            if "extra ==" not in r:
                todo.append(re.match(r"[\w.-]+", r)[0])
    return {n: d for n, d in sorted(seen.items()) if n not in SKIP}


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    rows, missing = [], []
    for name, d in needed().items():
        kind = d.metadata.get("License-Expression") or (d.metadata.get("License") or "").split("\n")[0][:80] or ", ".join(
            c.split(" :: ")[-1] for c in d.metadata.get_all("Classifier") or [] if c.startswith("License"))
        if kind == "UNKNOWN":
            kind = ""
        files = [f for f in d.files or [] if re.search(r"licen[cs]e|copying|notice|authors", f.name, re.I)
                 and f.suffix not in (".py", ".pyc")]
        for f in files:
            shutil.copy(d.locate_file(f), OUT / f"{name}-{f.name}{'' if f.suffix else '.txt'}")
        if not files and not name.startswith(("pyside6", "shiboken6")):
            missing.append(name)
        rows.append(f"{name} {d.version}: {kind or 'see its project page'}")
    here = [p for p in (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt",
                        Path(sys.base_prefix) / "LICENSE") if p.is_file()]
    if here:
        shutil.copy(here[0], OUT / "Python-LICENSE.txt")
    else:
        missing.append("Python itself")
    rows.append(f"Python {sys.version.split()[0]}: PSF-2.0")
    for f in (HERE / "licenses").iterdir():
        shutil.copy(f, OUT / f.name)
    shutil.copy(HERE.parent / "LICENSE", OUT / "Trunkline-LICENSE.txt")
    shutil.copy(HERE.parent / "trunkline/assets/XTERM-LICENSE", OUT / "xterm.js-LICENSE.txt")
    (OUT / "README.txt").write_text((HERE / "THIRD-PARTY.txt").read_text("utf-8") + "\n" + "\n".join(rows) + "\n", "utf-8")
    print("\n".join(rows))
    print("No license file in the package, named in README.txt only:", missing or "none")


if __name__ == "__main__":
    main()
