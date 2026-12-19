# PC Unity IL2CPP: byte-matching plan

Draft, 2026-12-19. Nothing built or tested yet. Each stage has a pass check; if it fails, stop there.

**Goal:** import a Windows IL2CPP game into decompdecomp; agents write C++ until each of the game's own functions
compiles to the same bytes. Unity and library code is set aside.

## What is on this PC

| Game | Size of `GameAssembly.dll` | Visual C++ used (linker) | Metadata |
|---|---|---|---|
| Bluey's Quest for the Gold Pen (`<your folder>\gold pen undecompiled game`) | 81 MB | 14.44, build 35225 | v31 |
| The same game, later copy | 79 MB | 14.50, build 35724 | v31 |
| Back To The Dawn 1.2.26 | 40 MB | 14.40, build 33812 | v27 |

All x64. Installed now: Visual C++ 14.51, which is none of these. Parts of each DLL come from prebuilt libraries with
other build numbers. PC Bluey: The Videogame is a Mono build, so this plan does not apply to it.

First target: **Gold Pen, the 14.44 copy**.

## Already in the app
- PC games: splitting into COFF objects, scoring, agents, autopilot with Ghidra drafts.
- Using your own installed Visual C++ as a compiler (`kits/visualcpp.py`).

## Stages
1. **Compiler:** add the 14.44 toolset with the Visual Studio Installer. Pass: its build number matches the game's.
2. **Gate:** 10 hand-written functions from the game's own code. Pass: at least 7 match exactly, with one set of
   options.
3. **Names and bounds:** method names from `global-metadata.dat`, function bounds from the program's `.pdata`.
   Pass: every game method has a name, address and size.
4. **Set aside:** everything outside `Assembly-CSharp` (and known packages inside it), and native runtime code.
   Pass: the counted list holds only game methods; 20 random ones check out.
5. **Import:** built on the PC console, using metadata and `.pdata` rather than a full Ghidra analysis, which would be
   very slow at this size. Pass: import finishes; scoring a function takes under 1 second; stage 2's matches survive a
   clean rebuild.
6. **Autopilot.** Pass: 20 of 200 small functions match from drafts.
7. **Agents** for an hour. Pass: a new match, nothing left broken.

## Stage 1 and 2 results (2026-12-19)
- **1:** Visual C++ 14.44.35207 installed. The game records 35225, a later patch of the same version.
- **2 passed:** 13 of 14 hand-written methods match byte for byte with `/O2 /GS-`, including every call and data
  target. The miss (`AgentLinkMover.NormalSpeed`) differs only in the order of instructions around one field write.
  14.51 gave the same 13. The test methods are small (7 to 113 bytes).
- Files: `%USERPROFILE%\Decomp\goldpen-il2cpp\gate` (`check.py <toolset folder>`).

## What this gives for other games
Stages 3 to 5 are not specific to one game: any Windows IL2CPP game would use them, with its own compiler version.

## Limits
- The result is C++ that matches the compiled code, not the original C#.
- A function compiled with link-time or whole-program optimisation may not match on its own.
