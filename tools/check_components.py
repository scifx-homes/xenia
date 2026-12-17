"""Every file belongs to one component, and shipped code never reaches into what has not shipped.

    python tools/check_components.py            # check
    python tools/check_components.py --list     # each component, its status and file count
    python tools/check_components.py --shipped  # the files that ship
"""
import ast
import fnmatch
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = "custom_components/xenia"


def load():
    with open(ROOT / "components.toml", "rb") as f:
        return tomllib.load(f)["component"]


def published():
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return sorted(p for p in out.splitlines() if p and "__pycache__" not in p)


def match(path, pattern):
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch.fnmatchcase(path, pattern)


def rank(c):
    """Shipped is 1; anything else is ordered by its stage."""
    return 1 if c.get("status") == "shipped" else c.get("stage", 99)


def owners(path, comps):
    return [k for k, c in comps.items() if any(match(path, p) for p in c["paths"])]


def imports(path):
    """The package's own modules a file imports (relative imports only)."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"), path)
    here = Path(path).parent
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level == 0:
            continue
        base = here
        for _ in range(node.level - 1):
            base = base.parent
        if node.module:
            target = base.joinpath(*node.module.split("."))
            found.add(target)
        else:
            for a in node.names:
                found.add(base / a.name)
    out = set()
    for t in found:
        t = t.as_posix()
        for cand in (t + ".py", t + "/__init__.py"):
            if (ROOT / cand).exists():
                out.add(cand)
    return out


def main(argv):
    comps = load()
    files = published()
    bad = []

    for k, c in comps.items():
        if c.get("status") == "shipped":
            if "stage" in c or c.get("todo"):
                bad.append(f"{k}: a shipped component has no stage and no todo list")
        elif c.get("status") not in ("building", "planned") or c.get("stage") not in (2, 3, 4):
            bad.append(f"{k}: needs status shipped, or status building|planned with a stage 2-4")

    owner = {}
    for f in files:
        o = owners(f, comps)
        if len(o) != 1:
            bad.append(f"{f}: claimed by {o or 'no component'}")
        else:
            owner[f] = o[0]

    for f, k in owner.items():
        if not f.endswith(".py") or not f.startswith(PKG):
            continue
        for dep in imports(f):
            dk = owner.get(dep)
            if dk and rank(comps[dk]) > rank(comps[k]):
                bad.append(f"{f} ({k}) imports {dep} ({dk}, not shipped) -- use a seam")

    for k, c in comps.items():
        if c["status"] != "planned" and not any(owner.get(f) == k for f in files):
            bad.append(f"{k}: {c['status']} but has no files")

    if "--list" in argv:
        for k, c in sorted(comps.items(), key=lambda kc: (rank(kc[1]), kc[0])):
            n = sum(1 for v in owner.values() if v == k)
            print(f"  {k:<9} {c['status']:<9} {n:>3} files")
    if "--shipped" in argv:
        for f in files:
            if f in owner and comps[owner[f]]["status"] == "shipped":
                print(f)
        return 0 if not bad else 1

    for b in bad:
        print("  FAIL", b)
    print(f"  {len(files)} files, {len(comps)} components, {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
