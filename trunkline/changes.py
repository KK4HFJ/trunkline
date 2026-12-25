"""What a new version of a text file changes, for a person to approve."""
import difflib

LIMIT = 2_000_000            # characters, old and new together
CLOSE = 5_000                # lines compared one by one, between the first and last change
AROUND = 2                   # unchanged lines shown on each side


def _ops(a, b):
    """Changed stretches only, after skipping what both ends share."""
    lo, hi, end = 0, 0, min(len(a), len(b))
    while lo < end and a[lo] == b[lo]:
        lo += 1
    while hi < end - lo and a[-1 - hi] == b[-1 - hi]:
        hi += 1
    if len(a) + len(b) - 2 * (lo + hi) > CLOSE:
        return [(lo, len(a) - hi, lo, len(b) - hi)]      # as one block: still right, and quick
    m = difflib.SequenceMatcher(None, a[lo:len(a) - hi], b[lo:len(b) - hi], autojunk=False)
    return [(i1 + lo, i2 + lo, j1 + lo, j2 + lo) for tag, i1, i2, j1, j2 in m.get_opcodes() if tag != "equal"]


def _lines(n):
    return f"{n:,} line{'' if n == 1 else 's'}"


def compare(old, new, show=str):
    """(summary, text). Each changed line reads "  12 - old" or "  12 + new"."""
    if old == new:
        return "Nothing changes: the file already has exactly this content.", ""
    raw_a, raw_b = old.split("\n"), new.split("\n")
    a, b = ([x[:-1] if x.endswith("\r") else x for x in raw] for raw in (raw_a, raw_b))
    ops, notes = _ops(a, b), []
    if ("\r\n" in old or "\r\n" in new) and [x.endswith("\r") for x in raw_a[:-1]] != [x.endswith("\r") for x in raw_b[:-1]]:
        was, now = (_style(r) for r in (raw_a, raw_b))
        if was != now:
            notes.append(f"Line endings change from {was} to {now}.")
        elif not ops:
            notes.append("Some line endings change.")
    if old.endswith("\n") != new.endswith("\n") and old and new:
        notes.append("The last line " + ("loses" if old.endswith("\n") else "gains") + " its line ending.")
    gone, come = sum(i2 - i1 for i1, i2, _, _ in ops), sum(j2 - j1 for _, _, j1, j2 in ops)
    if ops:
        notes.insert(0, f"{_lines(come)} added, {_lines(gone)} removed. Unchanged lines are left out.")
    out, at = [], 0                              # `at`: first old line not shown yet
    for n, (i1, i2, j1, j2) in enumerate(ops):
        top = max(at, i1 - AROUND)
        if top > at:
            out.append("      ...")
        out += [f"{k + 1:>5}   {show(a[k])}" for k in range(top, i1)]
        out += [f"{k + 1:>5} - {show(a[k])}" for k in range(i1, i2)]
        out += [f"{k + 1:>5} + {show(b[k])}" for k in range(j1, j2)]
        at = min(len(a), i2 + AROUND, ops[n + 1][0] if n + 1 < len(ops) else len(a))
        out += [f"{k + 1:>5}   {show(a[k])}" for k in range(i2, at) if a[k] or k < len(a) - 1]
    if ops and at < len(a):
        out.append("      ...")
    return " ".join(notes), "\n".join(out)


def _style(raw):
    n = sum(x.endswith("\r") for x in raw[:-1])
    return "Linux style" if not n else "Windows style" if n == len(raw) - 1 else "mixed"
