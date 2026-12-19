"""Write build.ninja and objdiff.json for the units in units.txt. usage: configure.py TOOLSET_FOLDER [--cflags ...]"""
import argparse
import json
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("toolset")
p.add_argument("--cflags", default="/O2 /GS-")
a = p.parse_args()
root = Path(__file__).resolve().parent.parent
units = (root / "units.txt").read_text(encoding="utf-8").split()


def esc(path: str) -> str:
    return path.replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


cl = Path(a.toolset) / "bin" / "Hostx64" / "x64" / "cl.exe"
lines = ["ninja_required_version = 1.10", "msvc_deps_prefix = Note: including file:", f"cflags = {a.cflags}", "",
         "rule cl", f'  command = "{cl}" /nologo /c /Gy $cflags /showIncludes /I include $in /Fo$out',
         "  deps = msvc", "  description = CL $in", ""]
for name in units:
    lines.append(f"build {esc(f'build/src/{name}.obj')}: cl {esc(f'src/{name}.cpp')}")
lines += ["", "build all_source: phony " + " ".join(esc(f"build/src/{n}.obj") for n in units), "default all_source", ""]
(root / "build.ninja").write_text("\n".join(lines), encoding="utf-8", newline="\n")
(root / "objdiff.json").write_text(json.dumps({
    "custom_make": "ninja", "build_target": False, "build_base": True, "watch_patterns": ["*.cpp", "*.h"],
    "units": [{"name": n, "target_path": f"build/obj/{n}.obj", "base_path": f"build/src/{n}.obj",
               "metadata": {"source_path": f"src/{n}.cpp", "complete": False}} for n in units]}, indent=1), encoding="utf-8")
print(f"{len(units)} units")
