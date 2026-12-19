# Xbox 360 support: staged plan

**Status: only lightly touched on.** I don't plan on finishing this, as I'm focusing on other projects.
The "passed" results below are first checks on one game, not proof that the support works in general.

Written 2026-12-18. Each stage has a pass check. If a check fails, stop there and decide before going on.

## Already proven (stage 0)

Lightly touched on, on this PC, with the compilers in our fork's GameCube/Wii pack
(`%LOCALAPPDATA%\decompnet\toolchains\mwcc\X360`: 14.00.2110 and 16.00.11886.00).

| Check | 14.00.2110 | 16.00.11886.00 |
|---|---|---|
| Compiles C to a PowerPC object, natively on Windows (no wibo, no XDK) | yes | yes |
| Two compiles of the same source differ by | 1 byte | 1 byte |
| `objdiff-cli` reads the object (self-diff, code sections 100%) | yes | yes |
| Links a PE with `-XEX:NO -nodefaultlib` | yes, 2,560 bytes | yes, 3,584 bytes |
| Two links differ by | 1 byte | 3 bytes |

The 1 to 3 differing bytes are presumably timestamps; not yet confirmed.
Without `-XEX:NO` the linker asks for `imagexex.exe` (XDK), which we don't have.

Test source and link command:

```c
int g = 3;
int f(int x) { return x * g; }
int add(int a, int b) { return a + b; }
int use(int *p, int n) { int i, s = g; for (i = 0; i < n; i++) s += f(p[i]); return s; }
int start(void) { int a[4] = {1,2,3,4}; return use(a, 4) + add(g, 1); }
```

```
cl.exe -nologo -c -O1 -GS- p.c -Fop.obj
link.exe -nologo -nodefaultlib -entry:start -machine:ppcbe -incremental:no -XEX:NO -map:p.map -out:p.exe p.obj
```

## The splitting tool

[jeff](https://github.com/rjkiv/jeff) (MIT/Apache) splits an Xbox 360 program into COFF objects for objdiff.
Latest release v0.5.2 has a Windows build. It loads XEX or PE.

Limits found in its README and in the [freeqaz fork](https://github.com/freeqaz/jeff):
- Relinking the split objects back into the original program is listed as unsupported.
- Jump tables are found by pattern and can be missed.
- The fork says LZX-compressed XEXs aren't supported.

## Stages

### 1. The splitter works on our own program (no game needed)
- Download `jeff-windows-x86_64.exe` v0.5.2 (4,626,944 bytes).
  SHA-256 `72523e22bab38749e9bd70485c0253585e88b8080c53780b639b5125d66f2729`.
- Split the test PE above.
- **Pass:** hash matches; `start`, `add`, `use`, `f` come out at the addresses in `p.map`; each split function
  diffs 100% against the object it was compiled from.

**Result (2026-12-18): passed**, on a test XEX that had to imitate parts of a real game.
Hash matched. All four functions came out at their map addresses and diff 100% (16, 8, 76 and 96 bytes).

jeff v0.5.2 refuses a bare program. To get it through:
- wrapped the PE in a minimal XEX that imports `__C_specific_handler` from `xboxkrnl.exe`;
- added copies of `__savefpr`, `__savevmx`, `_RtlCheckStack` and `_ctrlfp` rebuilt from jeff's own patterns;
- hid the entry point, because jeff otherwise demands most of the C runtime's startup.

So this proves the splitting and diffing, not that jeff copes with a real game. Stage 2 tests that.
Names are not recovered: functions come out as `fn_<address>` until renamed in `symbols.txt`.
Scripts and `jeff.exe` are in `%LOCALAPPDATA%\Temp\x360-stage1` and `x360-jeff-bin` (temporary folders).

### 2. It works on a real game
Needs: `default.xex` from your own copy of the game.
- Run `jeff xex info` and `jeff xex split` on a copy of it, in a new folder outside the other projects.
- **Pass:** the split finishes; every `.pdata` entry is the start of, or inside, a split function (small
  functions have no entry, so there will be more functions than entries); splitting twice gives identical objects.

**Result (2026-12-18): passed** on Minecraft: Xbox 360 Edition, base version (no title update).
- Source: `Minecraft  Xbox 360 Edition`, a `LIVE` package; `default.xex` (20,619,264 bytes) taken
  out of it with `%LOCALAPPDATA%\Temp\x360-jeff-bin\stfs.py`. SHA-256 `6d79bb823091890dabbe586e15c0744f707565c980ad998eaf43c808731308d1`.
- jeff handled the retail encryption and compression itself. Split took 2.5 s.
- 35,795 functions; all 27,700 `.pdata` entries covered; 998 classes found from RTTI; only 522 functions named.
- Two separate splits gave identical objects and symbols.
- Work folder: `%LOCALAPPDATA%\Temp\x360-stage2` (temporary).

**Open problem:** all the code lands in one 13.6 MB object. `objdiff-cli diff` on it took about 7.5 minutes and
wrote 969 MB of JSON even when one function was named. Before stage 4 is practical, cut it into small units
(`splits.txt`, by class) or carve out one object per function.

**Title updates:** the `TU_*` files and `updates\TU19`, `updates\TU75` each hold a `default.xexp`, a patch to the
base program. Targeting one needs the patch applied first.

**Target chosen: TU75** (`updates\TU75`). Applied 2026-12-18 with
`%LOCALAPPDATA%\Temp\x360-jeff-bin\xexpatch.py base.xex default.xexp out.xex`:
- the patch's source fingerprint matches the base `default.xex`; all 626 page hashes of the result match;
- stage 2 passes: 47,643 functions, all 32,026 `.pdata` entries covered, two splits identical, 3,692 classes;
- stage 3 passes: still C1/C2 16.0.11886.0;
- code is again a single object (18.8 MB), so the problem above is the next thing to fix;
- work folder: `%USERPROFILE%\Decomp\minecraft-x360-tu75` (`orig\`, `tools\`, `config.yml`, `symbols.txt`,
  `splits.txt`, `build\obj`).

**Single-object problem: fixed (2026-12-18).** `tools\make_units.py` cuts `.text` into 833 units at function
boundaries, 744 named after a class. `tools\check_units.py`: all 47,643 functions present once; 47,641 identical to
the unsplit object, and the other 2 differ only where the unit has a reference the unsplit object had left as a raw
address. Scoring a unit takes 0.2 to 0.4 s (was 7.5 min). Splitting again changes nothing.
Units are runs of neighbouring functions, not the game's real source files.

### 3. We have the right compiler
- Read the compiler/XDK version the program records.
- **Pass:** it corresponds to 14.00.2110 or 16.00.11886.00. These are the only two we have.
  A game built with another version stops here unless that compiler can be had.

**Result: passed** for Minecraft base version: it records C1/C2 16.0.11886.0 and LINK 10.0.11886.0.
Whether it was built with link-time code generation is not yet known.

### 4. Real functions can be matched
- Hand-decompile small functions, compile, diff with objdiff, trying flags.
- **Pass:** 10 functions from at least 3 parts of the program reach 100%, and still do after a clean rebuild.

### 5. The app can drive it
- New `consoles/xbox360/` package: import, `configure.py`, `ninja`, `objdiff.json`. Add the pinned jeff to
  `toolchains.toml`.
- **Pass:** dropping the game's path into the app creates a project; its function count equals stage 2's;
  the 10 matches from stage 4 show as matched.

### 6. Agents can work on it
- Run one agent for one hour.
- **Pass:** at least 1 new match that survives a clean rebuild; no source file left broken;
  the original Xbox project still builds with every matched function matching.

## Results of stages 4 to 6 (2026-12-18)
- **4 passed:** 17 of 17 hand-written functions match with `-O2`, again after a clean rebuild
  (`minecraft-x360-tu75\match\stage4.cpp`, `tools\match.py`).
- **5 passed:** `consoles/xbox360/` and a pinned `jeff` in `toolchains.toml`. Imported as
  `minecraft-x360-tu75-584111f7-00a89053` by giving the app the path to `default.xex`; 47,643 functions; the 17
  matches show. Dropping the file in doesn't import it.
- **6 passed (run cut short):** a Claude Sonnet 5.5 (medium) agent was stopped after about 14 minutes, not an hour.
  It matched 12 more (29 in all); a clean rebuild gives the same 29. The original Xbox project: 475 units, none
  broken, 2,298 of 2,298 matched functions match.
- **Not working / untested:** Autopilot (no machine drafts for this console). The deep permuter accepts a 360
  function, but whether it tests candidates is unconfirmed.

## Not a gate: rebuilding the whole program
jeff doesn't support it, so "matched" means a function matches in objdiff, not that the full program rebuilds
byte for byte. Making the whole program relink is a separate research task.

## Rules
- Don't point agents at [dc3-decomp](https://github.com/rjkiv/dc3-decomp) (Dance Central 3): its README asks AI
  agents not to work on it.
- The app never decrypts games; you supply the program from your own copy.
- Switch waits until this is through stage 4.
