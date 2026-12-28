"""Compilers and tools (Setup), agents: installing them, finding which are installed, starting, stopping and
restarting helpers, and the settings.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from decompnet.hostenv import NO_WINDOW

from ... import agents as kinds
from ... import compiler, hostenv, linuxvm, toolchains
from ...agents import api_anthropic
from ...network import NetworkError
from .. import agents, crossref, deep_permuter
from ..support import MAX_COMPARE_WORKERS, session_options, spread_sessions
from . import App

MAX_ENDPOINT_MODELS = 100  # an endpoint may list hundreds; the launcher shows this many at most


def register(app: App) -> None:
    net, mcp, manager, jobs = app.net, app.mcp, app.manager, app.jobs
    settings, guard, body, call, fail = app.settings, app.guard, app.body, app.call, app.fail

    @mcp.custom_route("/api/linux-vm", methods=["POST"])
    async def api_linux_vm(request: Request) -> Response:
        if (bad := guard(request, write=True)):
            return bad
        return JSONResponse({'job': jobs.start('linux-vm', lambda log: linuxvm.setup(log=log))})

    @mcp.custom_route("/api/toolchain", methods=["POST"])
    async def api_toolchain(request: Request) -> Response:
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        tid, accept = str(data.get("id", "")), bool(data.get("accept_license"))
        folder = str(data.get("folder") or "").strip() or None  # a local toolchain: a copy of the user's own (added to the ones set up)
        if folder:  # as the user wrote it: a Windows path becomes /mnt/c/... in WSL
            folder = hostenv.local_path(folder)
        return JSONResponse({"job": jobs.start("toolchain", lambda log: (toolchains.install(tid, accept_license=accept, log=log,
                                                                                            folder=folder)
                                                                         and {"id": tid}))})

    @mcp.custom_route("/api/toolchain/remove", methods=["POST"])
    async def api_toolchain_remove(request: Request) -> Response:
        """Forget one of the user's own copies of a kit (its files stay where they are)."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        try:
            toolchains.remove_local(str(data.get("id", "")), str(data.get("folder", "")))
        except (toolchains.ToolchainError, KeyError) as e:
            return fail(e)
        return JSONResponse({"ok": True})

    @mcp.custom_route("/api/toolchain/all", methods=["POST"])
    async def api_toolchain_all(request: Request) -> Response:
        """Every compiler of a project's console, then its compiler test again (Engine.install_compilers)."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        slug, accept = str(data.get("slug", "")), bool(data.get("accept_license"))
        return JSONResponse({"job": jobs.start("toolchain", lambda log: net.install_compilers(slug, accept, log=log))})

    @mcp.custom_route("/api/agents/install", methods=["POST"])
    async def api_agent_install(request: Request) -> Response:
        if (bad := guard(request, write=True)):
            return bad
        try:
            kind = kinds.get(str((await body(request)).get("kind", "")))
        except ValueError:
            kind = None
        if kind is None or not kind.install_text():
            return fail(ValueError("nothing to install"))
        if kind.install_text().startswith("npm ") and not shutil.which("npm"):
            return fail(ValueError(f"{kind.name} is installed with npm: install Node.js from https://nodejs.org "
                                   "first (the LTS version), then try again"))

        def work(log):
            log(f"$ {kind.install_text()}")
            proc = subprocess.Popen(kind.install_command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                                    creationflags=NO_WINDOW)
            for line in proc.stdout:
                log(line.rstrip())
            if proc.wait() != 0:
                raise RuntimeError(f"the installer exited with code {proc.returncode}")
            kinds.known_versions.pop(kind.id, None)
            manager.refresh_detected(wait=True)  # the launcher shows it, with its models, when the job is done
            return {"kind": kind.id}
        return JSONResponse({"job": jobs.start("agent-install", work)})

    @mcp.custom_route("/api/agents/detect", methods=["POST"])
    async def api_agents_detect(request: Request) -> Response:
        """Look again which agents are installed and their models (a sign-in since): in the background."""
        if (bad := guard(request, write=True)):
            return bad
        manager.refresh_detected()
        return JSONResponse({"detecting": True})

    @mcp.custom_route("/api/endpoints/models", methods=["GET"])
    async def api_endpoint_models(request: Request) -> Response:
        """List models from one saved endpoint, using its own key and never returning connection details."""
        if (bad := guard(request)):
            return bad
        entry = settings.endpoint(request.query_params.get("id", ""))
        if entry is None:
            return fail(ValueError("that API endpoint is no longer saved; choose it again"))
        url, headers = entry["base_url"].rstrip("/") + "/models", {}
        if entry.get("api_key"):
            headers = {"Authorization": f"Bearer {entry['api_key']}"}
        if api_anthropic.is_native(entry):  # Anthropic's own API lists models with its own headers
            url, headers = api_anthropic.models_request(entry)
        try:
            response = await call(lambda: httpx.get(url, headers=headers, timeout=10))
            response.raise_for_status()
            payload = response.json()
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                rows = []
            models = [{"id": str(row["id"]), "name": str(row.get("name") or row.get("display_name") or row["id"])}
                      for row in rows if isinstance(row, dict) and row.get("id")]
            return JSONResponse({"models": models[:MAX_ENDPOINT_MODELS]})
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError):
            return JSONResponse({"models": [], "unavailable": True})

    @mcp.custom_route("/api/msvc", methods=["GET", "POST"])
    async def api_msvc(request: Request) -> Response:
        """The Visual C++ a program was built with (GET ?build=), installing it, or using the installed one."""
        from ... import msvc_needed as msvc

        if (bad := guard(request, write=request.method == "POST")):
            return bad
        try:
            if request.method == "GET":
                build = int(request.query_params.get("build") or 0)
                if path := request.query_params.get("path"):  # (the path screen: the game is read here, not copied)
                    game = hostenv.local_path(path)
                    game = game / "GameAssembly.dll" if game.is_dir() else game
                    with open(game, "rb") as f:
                        build = msvc.rich_build(f.read(4096)) or 0
                return JSONResponse(await call(msvc.describe, build))
            data = await body(request)
            found = await call(msvc.describe, int(data.get("build", 0)))
            if data.get("action") == "install":
                await call(msvc.install, str(found["toolset"]))
                return JSONResponse({"started": True})
            if not found["installed"]:
                raise ValueError("that toolset isn't installed yet")
            from ...kits.visualcpp import use_installed

            job = jobs.start("msvc", lambda log: use_installed(found["installed"], log=log))
            return JSONResponse({"job": job})
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            return fail(e)

    @mcp.custom_route("/api/agents/start", methods=["POST"])
    async def api_agents_start(request: Request) -> Response:
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        kind, slug = str(data.get("kind", "")), str(data.get("slug", ""))
        given = data.get("options") or {}
        requested_models = given.get("models", [])
        if not isinstance(requested_models, list) or any(
                not isinstance(model, (str, dict)) or
                (not model if isinstance(model, str) else
                 set(model) != {"endpoint", "model"} or
                 any(not isinstance(model.get(key), str) or not model[key] for key in ("endpoint", "model")))
                for model in requested_models):
            return fail(ValueError("models must be a list of model names"))
        seen_models = set()
        unique_models = []
        for model in requested_models:
            key = (model["endpoint"], model["model"]) if isinstance(model, dict) else model
            if key not in seen_models:
                seen_models.add(key)
                unique_models.append(model)
        requested_models = unique_models
        if given.get("multiple_models") and not requested_models:
            return fail(ValueError("choose at least one model"))
        options = {k: v for k, v in given.items() if k in ("model", "per_session", "task", "endpoints")}  # task: "readable" polishes
        options.setdefault("per_session", settings.data.get("per_session", agents.PER_SESSION))
        if given.get("only_sent"):
            options["claim_order"] = agents.ONLY_SENT
        count = max(1, min(int(data.get("count", 1)), agents.MAX_AT_ONCE))
        total = (len(requested_models) if requested_models else 1) * count
        if total > agents.MAX_PER_START:
            return fail(ValueError(
                f"that's {total} helpers at once; one start can begin at most {agents.MAX_PER_START}: "
                "pick fewer models or fewer of each"))
        if requested_models and options.get("model"):
            return fail(ValueError("choose specific models or one model, not both"))
        picked: list[str] = []
        try:
            if given.get("account_id"):
                options.update(settings.account_options(kind, str(given["account_id"])))
            net.project_row(slug)
            net.warm_briefs_soon(slug)  # ready before the helpers' first claims
            if given.get("effort") in kinds.get(kind).efforts:  # an endpoint helper's (the others' rides on the model)
                options["effort"] = given["effort"]
            if kinds.get(kind).uses_endpoints:
                if requested_models:
                    if any(not isinstance(model, dict) or not model.get("endpoint") for model in requested_models):
                        raise ValueError("choose API models from a saved endpoint")
                    choices = [(str(model["endpoint"]), str(model["model"])) for model in requested_models]
                    entries = {eid: settings.endpoint(eid) for eid, _ in choices}
                    if any(entry is None for entry in entries.values()):
                        raise ValueError("an endpoint you picked isn't saved any more: pick again")
                    per_endpoint = {eid: sum(1 for chosen, _ in choices if chosen == eid) * count for eid in entries}
                    for eid, needed in per_endpoint.items():
                        entry = entries[eid]
                        active = sum(1 for sess in list(manager.sessions.values()) if sess.options.get("endpoint") == eid
                                     and sess.state in agents.LIVE and not sess.stop.is_set())
                        if entry.get("max_sessions") and active + needed > int(entry["max_sessions"]):
                            raise ValueError(f"{entry['name']} allows {entry['max_sessions']} sessions at once; reduce the selected models or stop a session")
                    ids = []
                    for eid, model in choices:
                        entry = entries[eid]
                        ids.extend(manager.start(kind, slug, count, options | session_options(entry) | {
                            "model": model, "picked_model": model}))
                    picked = list(dict.fromkeys(eid for eid, _ in choices))
                else:
                    picked = [str(e) for e in (given.get("endpoints") or ([given["endpoint"]] if given.get("endpoint") else []))]
                    plan = spread_sessions(settings, manager, picked, count, given)
                    ids = []
                    for entry, n in plan:
                        entry_options = options | session_options(entry)
                        if given.get("model"):
                            chosen = str(given["model"])
                            entry_options["model"] = chosen
                            entry_options["picked_model"] = chosen
                        ids.extend(manager.start(kind, slug, n, entry_options))
            elif requested_models:
                if any(not isinstance(model, str) for model in requested_models):
                    raise ValueError("API endpoint/model selections are only valid for API agents")
                found = next((row for row in manager.detected() if row["id"] == kind), None)
                model_ids = {str(model["id"]) for model in (found or {}).get("models", [])
                             if isinstance(model, dict) and model.get("id")}
                missing = [model for model in requested_models if model not in model_ids]
                if missing and model_ids:
                    raise ValueError("some selected models are no longer available; look again for installed agents and their models")
                ids = []
                for model in requested_models:
                    if isinstance(model, dict):
                        raise ValueError("API model selections are only valid for API agents")
                    if options.get("effort"):
                        model = f"{model.split('#')[0]}#{options['effort']}"
                    ids.extend(manager.start(kind, slug, count, options | {"model": model}))
            else:
                ids = manager.start(kind, slug, count, options)
        except (NetworkError, ValueError) as e:
            return fail(e)
        # remembered, so the next start is one click; models typed in come back as suggestions
        model = str(options.get("model") or "")
        settings.data["launcher"] = {"kind": kind, "model": model, "models": requested_models,
                                     "multiple": bool(given.get("multiple_models")), "count": count,
                                     "account_id": options.get("account_id") or ""} | (
                                         {"endpoints": picked} if picked else {})
        if kinds.get(kind).uses_endpoints and model and picked:
            settings.data["launcher"]["api_model"] = {"endpoint": picked[0], "model": model}
        if not requested_models and model and not kinds.get(kind).uses_endpoints:
            recent = settings.data.setdefault("recent_models", {}).setdefault(kind, [])
            settings.data["recent_models"][kind] = [model] + [m for m in recent if m != model][:7]
        settings.save()
        return JSONResponse({"started": ids})

    @mcp.custom_route("/api/agents/stop", methods=["POST"])
    async def api_agents_stop(request: Request) -> Response:
        """Stop a helper, remove it, remove paused helpers on a project, or stop every helper there."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        if data.get("remove"):
            await call(manager.remove, str(data.get("id")))
        elif data.get("remove_paused") and data.get("slug"):
            removed = await call(manager.remove_paused, str(data["slug"]))
            return JSONResponse({"ok": True, "removed": removed})
        elif data.get("slug"):
            await call(manager.stop_project, str(data["slug"]))
        elif data.get("id"):
            await call(manager.stop, str(data["id"]))
        return JSONResponse({"ok": True})

    @mcp.custom_route("/api/agents/order", methods=["POST"])
    async def api_agents_order(request: Request) -> Response:
        """Which functions one helper takes first ("": the project's setting)."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        try:
            await call(manager.set_order, str(data.get("id", "")), str(data.get("order", "")))
        except ValueError as e:
            return fail(e)
        return JSONResponse({"ok": True})

    @mcp.custom_route("/api/agents/stars", methods=["POST"])
    async def api_agents_stars(request: Request) -> Response:
        """Whether one helper takes starred functions first."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        try:
            await call(manager.set_takes_stars, str(data.get("id", "")), bool(data.get("on")))
        except ValueError as e:
            return fail(e)
        return JSONResponse({"ok": True})

    @mcp.custom_route("/api/agents/send", methods=["POST"])
    async def api_agents_send(request: Request) -> Response:
        """Give one helper a function to take next, or take it back ({remove: true})."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        try:
            said = await call(manager.send, str(data.get("id", "")), str(data.get("function", "")),
                              bool(data.get("remove")))
        except ValueError as e:
            return fail(e)
        return JSONResponse({"ok": True, "said": said})

    @mcp.custom_route("/api/agents/restart", methods=["POST"])
    async def api_agents_restart(request: Request) -> Response:
        """Start a stopped or paused helper again, or every paused helper on a project."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        if data.get("restart_paused") and data.get("slug"):
            restarted, errors = await call(manager.restart_paused, str(data["slug"]))
            return JSONResponse({"ok": True, "restarted": restarted, "errors": errors})
        try:
            await call(manager.restart, str(data.get("id", "")))
        except ValueError as e:
            return fail(e)
        return JSONResponse({"ok": True})

    @mcp.custom_route("/api/agents/clear-log", methods=["POST"])
    async def api_agents_clear_log(request: Request) -> Response:
        """Clear one helper's in-memory output log."""
        if (bad := guard(request, write=True)):
            return bad
        try:
            seq = await call(manager.clear_feed, str((await body(request)).get("id", "")))
        except ValueError as e:
            return fail(e)
        return JSONResponse({"ok": True, "seq": seq})

    @mcp.custom_route("/api/agent-accounts", methods=["POST"])
    async def api_agent_accounts(request: Request) -> Response:
        """Save or forget a sign-in reference; authentication remains in the agent's own CLI."""
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        try:
            if data.get("remove"):
                aid = str(data["remove"])
                settings.remove_account(aid)
                for sid, sess in list(manager.sessions.items()):
                    if sess.options.get("account_id") == aid and sess.state in agents.LIVE:
                        await call(manager.stop, sid)
            else:
                account = await call(settings.save_account, data)
                await call(manager.rename_account, account["id"], account["name"])
            await call(settings.save)
        except (ValueError, OSError) as e:
            return fail(ValueError(str(e)) if isinstance(e, ValueError) else
                        ValueError("The account could not be saved. Check that its directory is accessible."))
        return JSONResponse(settings.public())

    @mcp.custom_route("/api/settings", methods=["POST"])
    async def api_settings(request: Request) -> Response:
        if (bad := guard(request, write=True)):
            return bad
        data = await body(request)
        if "deep_autopilot_minutes" in data:
            try:
                deep_permuter.validate_minutes(data["deep_autopilot_minutes"])
            except NetworkError as e:
                return fail(e)
            settings.data["deep_autopilot_minutes"] = data["deep_autopilot_minutes"]
        if "project_order" in data:
            order = data["project_order"]
            if not isinstance(order, list) or not all(isinstance(s, str) for s in order):
                return fail(NetworkError("The project order must be a list of projects."))
            settings.data["project_order"] = list(dict.fromkeys(order))
        if "project_colour" in data:
            pick = data["project_colour"] if isinstance(data["project_colour"], dict) else {}
            slug, colour = pick.get("slug"), pick.get("colour")
            preset = type(colour) is int and 0 <= colour < 12
            if not isinstance(slug, str) or not (colour is None or preset or
                                                 isinstance(colour, str) and re.fullmatch("#[0-9a-f]{6}", colour)):
                return fail(NetworkError("That isn't a project colour."))
            colours = dict(settings.data.get("project_colours") or {})
            if colour is None:  # back to the automatic one
                colours.pop(slug, None)
            else:
                colours[slug] = colour
            settings.data["project_colours"] = colours
        if "linked_projects" in data:
            groups = data["linked_projects"]
            if not isinstance(groups, dict) or not all(type(v) is int and 1 <= v <= 9 for v in groups.values()):
                return fail(NetworkError("Linked projects: each project's group is a number from 1 to 9."))
            settings.data["linked_projects"] = groups
            crossref.forget()
        if "auto_lookalike" in data:
            settings.data["auto_lookalike"] = bool(data["auto_lookalike"])
        if "auto_rejudge" in data:
            settings.data["auto_rejudge"] = bool(data["auto_rejudge"])
        if "auto_cross_platform" in data:
            settings.data["auto_cross_platform"] = bool(data["auto_cross_platform"])
        if "auto_deep_permute" in data:
            settings.data["auto_deep_permute"] = bool(data["auto_deep_permute"])
        if "deep_autopilot_parallel" in data:
            try:
                deep_permuter.validate_parallel(data["deep_autopilot_parallel"])
            except NetworkError as e:
                return fail(e)
            settings.data["deep_autopilot_parallel"] = data["deep_autopilot_parallel"]
        if "autopilot_parallel" in data:
            n = data["autopilot_parallel"]
            if type(n) is not int or n < 1:
                return fail(NetworkError("Choose 1 or more functions at once."))
            settings.data["autopilot_parallel"] = n
        if "compile_limit" in data:
            n = data["compile_limit"]
            if type(n) is not int or n < 0:
                return fail(NetworkError("Choose 0 (no limit) or more compiles at once."))
            settings.data["compile_limit"] = n
        if "low_priority_compiles" in data:
            settings.data["low_priority_compiles"] = bool(data["low_priority_compiles"])
        if "compile_limit" in data or "low_priority_compiles" in data:
            settings.apply_build_queue()
        if "compiler_test_workers" in data:
            n = data["compiler_test_workers"]
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_COMPARE_WORKERS:
                return fail(NetworkError(f"Choose from 1 to {MAX_COMPARE_WORKERS} workers."))
            settings.data["compiler_test_workers"] = n
        if "compiler_test_folder" in data:
            folder = data["compiler_test_folder"]
            if not isinstance(folder, str) or len(folder) > 500:
                return fail(NetworkError("Choose a folder."))
            if folder.strip():
                try:
                    probe = Path(folder.strip()).expanduser()
                    probe.mkdir(parents=True, exist_ok=True)
                    if not probe.is_dir() or not os.access(probe, os.W_OK):
                        raise OSError("it isn't a folder this app can write to")
                except OSError as e:
                    return fail(NetworkError(f"That folder can't be used: {e}"))
            settings.data["compiler_test_folder"] = folder.strip()
        try:
            if isinstance(data.get("api"), dict):  # (before 0.10.1: the one endpoint there was) the first one
                first = settings.endpoints()[0]["id"] if settings.endpoints() else ""
                settings.save_endpoint(data["api"] | {"id": first})
            if isinstance(data.get("endpoint"), dict):
                settings.save_endpoint(data["endpoint"])
        except ValueError as e:  # (no address or model typed in: the GUI shows why, not "request failed (500)")
            return fail(e)
        if data.get("remove_endpoint"):
            settings.remove_endpoint(str(data["remove_endpoint"]))
            for sid, sess in list(manager.sessions.items()):  # its sessions stop with it
                if sess.options.get("endpoint") == str(data["remove_endpoint"]) and sess.state in agents.LIVE:
                    manager.stop(sid)
        if "per_session" in data:
            settings.data["per_session"] = max(1, min(int(data["per_session"]), 20))
        if "autopilot" in data:
            settings.data["autopilot"] = bool(data["autopilot"])
        if "budget_usd" in data:
            settings.data["budget_usd"] = max(0.0, float(data["budget_usd"] or 0))
        if "auto_update" in data:
            settings.data["auto_update"] = bool(data["auto_update"])
        if "check_updates" in data:
            settings.data["check_updates"] = bool(data["check_updates"])
        if "auto_compiler" in data:
            settings.data["auto_compiler"] = net.auto_compiler = bool(data["auto_compiler"])
        if "notes_cleared_to" in data:  # the notification centre's Clear all: events up to this id stay hidden
            settings.data["notes_cleared_to"] = max(0, int(data["notes_cleared_to"] or 0))
        if "bridges_removed_seen" in data:  # the notice of what the cleanup removed (cleanup.report), seen
            settings.data["bridges_removed_seen"] = bool(data["bridges_removed_seen"])
        if "rom_library" in data:
            settings.data["rom_library"] = str(data["rom_library"] or "").strip()
        if "compile_dir" in data:
            settings.data["compile_dir"] = compiler.normalize_compile_dir(data["compile_dir"])
            compiler.configure_compile_dir(settings.data["compile_dir"])  # compiles work there from now on
        settings.save()
        return JSONResponse(settings.public())
