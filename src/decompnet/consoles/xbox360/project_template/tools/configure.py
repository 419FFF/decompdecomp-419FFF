"""Split orig/default.xex and write build.ninja and objdiff.json.
usage: configure.py X360/<version> --jeff JEFF --compilers PACK

The first run lets jeff analyse the program, then cuts its code into small units (make_units.py). config.yml,
symbols.txt and splits.txt are the project's after that: rename functions in symbols.txt and run this again."""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--jeff", required=True)
p.add_argument("--compilers", required=True)
p.add_argument("compiler", nargs="?")
p.add_argument("--compiler", dest="named")  # the same, as an option
p.add_argument("--cflags", default="-O2 -GR")
a = p.parse_args()
a.compiler = a.compiler or a.named or p.error("name the compiler")
root = Path(__file__).resolve().parent.parent
build = root / "build"


def split():
    subprocess.run([a.jeff, "--no-color", "xex", "split", "config.yml", "build"], cwd=root, check=True)


if not (root / "config.yml").exists():
    (root / "config.yml").write_text(
        "object: orig/default.xex\nsymbols: symbols.txt\nsplits: splits.txt\nquick_analysis: false\n"
        "detect_objects: true\ndetect_strings: true\nwrite_asm: false\n", encoding="utf-8", newline="\n")
if not (root / "splits.txt").exists():
    split()
    exe = next((root / "orig").glob("*.exe"), None)  # jeff leaves the program it took out of the XEX beside it
    if exe is None:
        sys.exit("jeff left no program beside orig/default.xex")
    subprocess.run([sys.executable, str(root / "tools" / "make_units.py"), str(exe), str(root / "symbols.txt"),
                    str(root / "splits.txt")], check=True)
    shutil.rmtree(build)
if not (build / "obj").is_dir():
    split()

units = re.findall(r"(?m)^auto/(\S+)\.cpp:", (root / "splits.txt").read_text(encoding="utf-8"))
listed = []
for name in units:
    source = root / "src" / "auto" / f"{name}.cpp"
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("/* Functions of this unit, found by jeff. Define each as extern \"C\" under its name. */\n"
                          '#include "common.h"\n', encoding="utf-8", newline="\n")
    if (build / "obj" / "auto" / f"{name}.obj").exists():
        listed.append({"name": name, "target_path": f"build/obj/auto/{name}.obj",
                       "base_path": f"build/src/auto/{name}.obj",
                       "metadata": {"source_path": f"src/auto/{name}.cpp", "complete": False}})

(root / "objdiff.json").write_text(json.dumps({
    "custom_make": "ninja", "build_target": False, "build_base": True,
    "watch_patterns": ["*.c", "*.cpp", "*.h", "*.hpp"], "units": listed}, indent=1), encoding="utf-8")


def esc(path: str) -> str:
    return path.replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


cl = Path(a.compilers) / a.compiler / "cl.exe"
lines = ["ninja_required_version = 1.10", "msvc_deps_prefix = Note: including file:", f"cflags = {a.cflags}", "",
         "rule cl",
         f'  command = "{cl}" -nologo -c -TP $cflags -showIncludes -I include $in -Fo$out',
         "  deps = msvc", "  description = CL $in", ""]
for name in units:
    lines.append(f"build {esc(f'build/src/auto/{name}.obj')}: cl {esc(f'src/auto/{name}.cpp')}")
lines += ["", "build all_source: phony " + " ".join(esc(f"build/src/auto/{n}.obj") for n in units),
          "default all_source", ""]
(root / "build.ninja").write_text("\n".join(lines), encoding="utf-8", newline="\n")
print(f"{len(listed)} units")
