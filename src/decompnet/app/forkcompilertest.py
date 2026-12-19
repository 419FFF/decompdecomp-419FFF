"""Find better compiler settings for a project whose source files each have a compiler (DS, GameCube/Wii, Xbox/PC).

A ROM project tests each function's saved C with every installed compiler (app/engine/compilers.py). A project's
code is in source files its own build compiles, so the file is the unit here: each file that still has unmatched
functions is built with each candidate compiler (and, where the console gives each file its own flags, a few flag
variations of its own compiler) in turn, ForkEngine.file_scores putting the file's own settings back after each try.
The answer is kept per function in the same table and shape the ROM comparison uses (compiler_tests), so the results
drawer lists them alike: a function's profile is its file's compiler and flags.

Applying a profile changes the whole file's settings, and only when every function of the file that matched still
matches with them (ForkEngine.set_file_compiler_by_hand). Nothing else changes while testing.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from .. import consoles
from ..network import NetworkError
from .forkengine import profile_trials_in

# flag variations tried on a file's own compiler (a console's whole sweep can be long: a build takes seconds)
MAX_FLAG_VARIANTS = 12
MAX_WORKERS = 128  # (the setting's top: each worker keeps its own copy of the project)


def _context(net, slug: str):
    proj, fp, cfg = net.forks.get(slug)
    console = consoles.get(cfg.get("platform"))
    if not console.file_compilers:
        raise NetworkError(f"{console.name or 'This console'} projects set their compilers in their own build: "
                           "there is nothing to compare here.")
    return proj, fp, cfg, console


def _digest(text: str, own: tuple[str, tuple[str, ...]], candidates) -> str:
    return hashlib.sha256(json.dumps([text, own, [[tc, list(fl)] for tc, fl in candidates]],
                                     sort_keys=True).encode()).hexdigest()


def _own(console, fp, source: str) -> tuple[str, tuple[str, ...]]:
    return console.file_compiler(fp, source), tuple(console.file_flags(fp, source) or ())


def _candidates(net, fp, console, source: str, own, *, flags_only: bool, used_only: bool, used: set):
    """(compiler, flags) pairs to build `source` with, its own first."""
    can_flag = console.file_flags(fp, source) is not None
    compilers = [c.id for c in console.project_compilers(fp)]
    out = [own]
    if not flags_only and not used_only:
        out += [(c, own[1]) for c in compilers if c != own[0]]
    if not used_only and can_flag:
        out += [(own[0], tuple(v)) for v in console.flag_variants(list(own[1]), fp, source)[:MAX_FLAG_VARIANTS]]
    if used_only:
        out += sorted(p for p in used if p[0] in compilers)
    return list(dict.fromkeys(out))


def _files(net, proj, fp, console):
    """{source: [unmatched functions whose code is in it]}, with what each needs to be judged."""
    forks = net.forks
    by_file: dict[str, list] = {}
    for fn in net.store.all("SELECT * FROM functions WHERE project_id=? AND status NOT IN ('matched','asm','nosource') "
                            "ORDER BY best_score IS NULL, best_score, id", proj["id"]):
        meta = forks._meta(fn)
        if meta.get("source") and meta.get("symbol"):
            by_file.setdefault(meta["source"], []).append(fn)
    out = {}
    for source, fns in by_file.items():
        if console.file_compiler(fp, source) is None or not fp.units_for(source) or not (fp.root / source).is_file():
            continue
        text = (fp.root / source).read_text(errors="replace", encoding="utf-8")
        has_code = [fn for fn in fns if forks._find(text, forks._names(forks._meta(fn), fn))[1]]
        if has_code:
            out[source] = (text, has_code)
    return out


def find_better(net, slug: str, log=print, *, flags_only=False, used_profiles_only=False, untested_only=True,
                auto_apply=False, workers: int = 1, folder: str = "", apply_best=False, function: str = "") -> dict:
    """`function`: only its source file, and its result alone. `apply_best`: apply the best safe setting of each file
    even when nothing is byte-exact."""
    if any(type(v) is not bool for v in (flags_only, used_profiles_only, untested_only, auto_apply, apply_best)):
        raise NetworkError("Choose valid compiler comparison options.")
    if flags_only and used_profiles_only:
        raise NetworkError("Choose either flag variations or used profiles, not both.")
    proj, fp, cfg, console = _context(net, slug)
    forks = net.forks
    progress = getattr(log, "progress", lambda value: None)
    check_cancel = getattr(log, "check_cancel", lambda: None)
    files = _files(net, proj, fp, console)
    if function:
        wanted = net._function(function, slug)
        files = {source: (text, only) for source, (text, fns) in files.items()
                 if (only := [fn for fn in fns if fn["id"] == wanted["id"]])}
        if not files:
            raise NetworkError(f"{wanted['name']} has no saved C in a source file whose compiler can be chosen. "
                               "It needs to be unmatched, with code saved in its file.")
        untested_only = False
    used = {_own(console, fp, s) for s in {m["source"] for m in (forks._meta(r) for r in net.store.all(
        "SELECT meta FROM functions WHERE project_id=?", proj["id"])) if m.get("source")}
        if console.file_compiler(fp, s) is not None}
    if flags_only and not any(console.file_flags(fp, s) is not None for s in files):
        raise NetworkError(f"{console.name} projects set their flags in their own build: only the compiler of "
                           "each file can be compared here. Untick Flag variations only.")
    prior = {r["function_id"]: r["input_digest"] for r in net.store.all(
        "SELECT t.function_id,t.input_digest FROM compiler_tests t JOIN functions f ON f.id=t.function_id "
        "WHERE f.project_id=?", proj["id"])} if untested_only else {}
    pending, skipped = [], 0
    for scanned, (source, (text, fns)) in enumerate(files.items(), 1):
        check_cancel()
        own = _own(console, fp, source)
        candidates = _candidates(net, fp, console, source, own, flags_only=flags_only,
                                 used_only=used_profiles_only, used=used)
        if len(candidates) < 2:
            continue
        digest = _digest(text, own, candidates)
        if all(prior.get(fn["id"]) == digest for fn in fns):
            skipped += len(fns)
        else:
            pending.append((source, fns, candidates, digest))
        progress({"phase": "eligibility", "checked": scanned, "scan_total": len(files),
                  "eligible": len(pending), "skipped": skipped})
    improved = exact = applied = 0
    workers = max(1, min(int(workers or 1), len(pending), MAX_WORKERS))
    done = 0

    def report(source: str, n: int, total: int) -> None:
        progress({"phase": "testing", "function": source, "tested": n, "combinations": total, "completed": done,
                  "total": len(pending), "improved": improved, "exact": exact, "skipped": skipped})

    def trials_serial():
        """Each file's trials in the project itself, one file at a time."""
        for item in pending:
            check_cancel()
            source, _, candidates, _ = item

            def step(n: int, source=source, candidates=candidates) -> None:
                check_cancel()
                report(source, n, len(candidates))

            try:  # every candidate in one pass over the file (ForkEngine.file_profile_trials)
                before, trials = forks.file_profile_trials(slug, source, candidates, step)
            except (NetworkError, OSError) as error:  # (a file held open by another program: skip it, go on)
                log(f"{source}: skipped, {error}")
                continue
            yield (*item, before, trials)

    def trials_parallel():
        """Files in private copies of the project, `workers` at a time: builds in one project take turns, in copies
        they run side by side. Results come back in the order they finish, to be judged and applied here."""
        import queue
        import shutil
        import tempfile
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from ..forks.project import ForkProject

        parent = Path(folder).expanduser() if folder else None
        if parent is not None:
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise NetworkError(f"The folder for the workers' copies can't be used: {error}") from error
        keep = shutil.ignore_patterns(".git", "*.tmp", ".ninja_lock")  # (the lock comes and goes mid-copy)
        size = sum(f.stat().st_size for d, dirs, names in os.walk(fp.root) if ".git" not in Path(d).parts
                   for f in map(lambda n, d=d: Path(d) / n, names) if f.is_file())
        free = shutil.disk_usage(parent or tempfile.gettempdir()).free
        if size * workers * 1.1 > free:
            raise NetworkError(f"{workers} workers need about {size * workers * 1.1 / 2**30:.1f} GiB for their copies "
                               f"of the project, and {free / 2**30:.1f} GiB is free there. Use fewer workers or "
                               "another folder (Settings).")
        base = Path(tempfile.mkdtemp(prefix="decomp-compare-", dir=parent))
        copies: queue.Queue = queue.Queue()
        made = []
        lock = threading.Lock()
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="compare")
        try:
            log(f"Testing {len(pending)} files with {workers} workers, each in its own copy of the project "
                f"({size / 2**20:.0f} MiB each, in {base}).")

            def a_copy():
                """A free copy; a worker with none makes its own (at most one per worker, all at once)."""
                try:
                    return copies.get_nowait()
                except queue.Empty:
                    with lock:
                        dest = base / f"w{len(made)}"
                        made.append(dest)
                    shutil.copytree(fp.root, dest, ignore=keep)
                    return ForkProject(dest, fp.platform)

            def work(item):
                check_cancel()
                source, _, candidates, _ = item
                copy = a_copy()
                try:
                    def step(n: int) -> None:
                        check_cancel()
                        report(source, n, len(candidates))

                    return item, profile_trials_in(copy, console, source, candidates, step)
                except (NetworkError, OSError) as error:
                    log(f"{source}: skipped, {error}")
                    return item, None
                finally:
                    copies.put(copy)

            for future in as_completed([pool.submit(work, item) for item in pending]):
                check_cancel()
                item, got = future.result()
                if got is not None:
                    yield (*item, *got)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            shutil.rmtree(base, ignore_errors=True)

    for source, fns, candidates, digest, before, trials in (trials_parallel() if workers > 1 else trials_serial()):
        done += 1
        index = done
        own = _own(console, fp, source)
        ranked: dict[int, list] = {fn["id"]: [] for fn in fns}
        baseline: dict[int, float | None] = {}
        best: dict[int, tuple[float | None, list | None]] = {}
        symbols = {fn["id"]: forks._meta(fn)["symbol"] for fn in fns}
        held = sorted(name for name, pct in before.items() if (pct or 0) >= 100)  # (matched: must stay)
        for tc, flags in candidates:
            scores = trials.get((tc, tuple(flags)), {})
            # a profile that stops a matched function of the file matching can't be applied: say which
            breaks = [name for name in held if (scores.get(name) or 0) < 100]
            for fn in fns:
                sym = symbols[fn["id"]]
                if fn["id"] not in baseline:
                    baseline[fn["id"]] = before.get(sym)
                    best[fn["id"]] = (before.get(sym), None)
                percent = scores.get(sym)
                ranked[fn["id"]].append({"toolchain": tc, "flags": list(flags), "percent": percent,
                                         "exact": percent is not None and percent >= 100, "breaks": breaks[:12],
                                         "breaks_count": len(breaks)})
                top = best[fn["id"]][0]
                if (percent is not None and not breaks and (top is None or percent > top + 0.001)
                        and (tc, tuple(flags)) != own):
                    best[fn["id"]] = (percent, [tc, list(flags)])
        file_best = None
        saved: dict[int, dict] = {}
        for fn in fns:
            rows = sorted(ranked[fn["id"]], key=lambda r: (not r["exact"], r["percent"] is None,
                                                           -(r["percent"] or 0), r["toolchain"], r["flags"]))
            top, profile = best.get(fn["id"], (None, None))
            result = {"function": fn["name"], "file": source, "before": baseline.get(fn["id"]), "best": top,
                      "before_profile": [own[0], list(own[1])], "profile": profile, "improved": profile is not None,
                      "exact": any(r["exact"] and not r["breaks_count"] for r in rows), "ranked": rows,
                      "candidates": [[tc, list(fl)] for tc, fl in candidates],
                      "flags_only": flags_only, "used_profiles_only": used_profiles_only,
                      "applied": False, "apply_error": ""}
            with net.store.tx() as db:
                db.execute("INSERT OR REPLACE INTO compiler_tests VALUES(?,?,?,?)",
                           (fn["id"], digest, time.time(), json.dumps(result)))
            if profile:
                improved += 1
                was = f"{result['before']:.2f}% → " if result["before"] is not None else ""
                log(f"{fn['name']} ({source}): {was}{top:.2f}% with {profile[0]} {' '.join(profile[1])}".rstrip())
            exact += bool(result["exact"] and profile)
            if profile and result["exact"] and (file_best is None or top > file_best[0]):
                file_best = (top, profile)
            saved[fn["id"]] = result
        if apply_best:
            # the safe setting with the most exact functions, then the most gained over them all
            own_key, top_score = (own[0], tuple(own[1])), (0, 0.001)
            file_best = None
            for tc, flags in candidates:
                scores = trials.get((tc, tuple(flags)), {})
                if (tc, tuple(flags)) == own_key or any((scores.get(name) or 0) < 100 for name in held):
                    continue
                pairs = [((scores.get(symbols[f["id"]]) or 0), (before.get(symbols[f["id"]]) or 0)) for f in fns]
                score = (sum((now >= 100) - (was >= 100) for now, was in pairs), sum(now - was for now, was in pairs))
                if score > top_score:
                    top_score, file_best = score, (None, [tc, list(flags)])
        if (auto_apply or apply_best) and file_best:
            # a profile that makes functions match is kept only if none that matched stops matching
            progress({"phase": "applying", "function": source, "completed": index - 1, "total": len(pending),
                      "improved": improved, "exact": exact, "skipped": skipped, "applied": applied})
            try:
                forks.set_file_compiler_by_hand(slug, source, file_best[1][0], list(file_best[1][1])
                                                if console.file_flags(fp, source) is not None else None)
                applied += 1
                for result in saved.values():
                    result["applied"] = result["profile"] == file_best[1]
            except NetworkError as error:
                for result in saved.values():
                    result["apply_error"] = str(error)
                log(f"{source}: auto-apply skipped: {error}")
            with net.store.tx() as db:
                for fid, result in saved.items():
                    db.execute("UPDATE compiler_tests SET result=? WHERE function_id=?",
                               (json.dumps(result), fid))
        progress({"phase": "testing", "completed": index, "total": len(pending), "improved": improved,
                  "exact": exact, "applied": applied, "skipped": skipped})
    log(f"Finished: {len(pending)} source files tested; {skipped} unchanged functions skipped; "
        f"{improved} functions improved, {exact} exact, {applied} files changed.")
    return {"tried": len(pending), "skipped": skipped, "total": len(pending),
            "improved": improved, "confirmed": exact, "applied_count": applied}


def results(net, slug: str) -> list[dict]:
    proj, fp, cfg, console = _context(net, slug)
    out = []
    for fn in net.store.all("SELECT f.*,t.input_digest,t.completed_at,t.result AS test FROM functions f "
                            "JOIN compiler_tests t ON t.function_id=f.id WHERE f.project_id=? "
                            "ORDER BY t.completed_at DESC", proj["id"]):
        result = json.loads(fn["test"])
        source = result.get("file")
        stale = True
        if source and (fp.root / source).is_file() and console.file_compiler(fp, source) is not None:
            text = (fp.root / source).read_text(errors="replace", encoding="utf-8")
            candidates = [(tc, tuple(fl)) for tc, fl in result["candidates"]]
            stale = fn["input_digest"] != _digest(text, _own(console, fp, source), candidates)
        out.append({**result, "completed_at": fn["completed_at"], "stale": stale})
    return out


def apply(net, slug: str, function: str, toolchain: str, flags: list[str]) -> dict:
    proj, fp, cfg, console = _context(net, slug)
    fn = net._function(function, slug)
    if fn["status"] in ("matched", "asm", "nosource"):
        raise NetworkError("This function is no longer unmatched. Run a fresh comparison.")
    saved = net.store.one("SELECT input_digest,result FROM compiler_tests WHERE function_id=?", fn["id"])
    if saved is None:
        raise NetworkError("Run a compiler comparison for this function first.")
    result = json.loads(saved["result"])
    source = result.get("file")
    tried = next((r for r in result["ranked"] if r["toolchain"] == toolchain and r["flags"] == flags
                  and r["percent"] is not None), None)
    if tried is None or not source:
        raise NetworkError("Choose a tested compiler profile.")
    if tried.get("breaks_count"):
        raise NetworkError(f"{source} would lose {tried['breaks_count']} matched functions "
                           f"({', '.join(tried['breaks'][:4])}...) with these settings, so they can't be applied.")
    if console.file_compiler(fp, source) is None or not (fp.root / source).is_file():
        raise NetworkError("This file's compiler can no longer be chosen. Run a fresh comparison.")
    text = (fp.root / source).read_text(errors="replace", encoding="utf-8")
    candidates = [(tc, tuple(fl)) for tc, fl in result["candidates"]]
    if saved["input_digest"] != _digest(text, _own(console, fp, source), candidates):
        raise NetworkError("Code or build inputs changed. Run a fresh comparison before applying.")
    if net.store.one("SELECT 1 FROM claims WHERE function_id=?", fn["id"]):
        raise NetworkError("An agent is working on this function. Apply the result after it finishes.")
    net.forks.set_file_compiler_by_hand(slug, source, toolchain,
                                        list(flags) if console.file_flags(fp, source) is not None else None)
    result["applied"] = True
    fresh = net._function(function, slug)
    text = (fp.root / source).read_text(errors="replace", encoding="utf-8")
    with net.store.tx() as db:
        db.execute("UPDATE compiler_tests SET result=?,input_digest=? WHERE function_id=?",
                   (json.dumps(result), _digest(text, _own(console, fp, source), candidates), fn["id"]))
    return {"function": function, "matched": fresh["status"] == "matched"}
