"""Small models, one problem at a time: the app holds the function, compiles, and shows the model only the C and the
first place the assembly differs; its edit is kept when the score improves. No tool calls, so any chat model will do.

ROM projects (each function judged by itself). `focused=False` is the control: the whole assembly and diff, and a
rewrite of the whole function."""

from __future__ import annotations

import re

import httpx

from ..network import NetworkError

ROUNDS = 6
AROUND = 4             # diff rows shown before and after the first that differs
WHOLE_DIFF_CHARS = 6000
_MARKED = re.compile(r"^ [rsi|<>o] ")
_BLOCK = re.compile(r"<{5,}[^\n]*\n(.*?)\n?={5,}[^\n]*\n(.*?)\n?>{5,}", re.S)
_CODE = re.compile(r"```[a-zA-Z+]*\n(.*?)```", re.S)
_THOUGHT = re.compile(r"<think>.*?</think>", re.S)

SYSTEM = ("You fix C so that a 1999-2004 compiler produces exactly the target assembly. You change as little as "
          "possible. Typical causes: a type that is signed instead of unsigned or the wrong width, the order of "
          "declarations or statements, an extra or missing temporary variable, an if written the other way round, "
          "a loop form. Never use inline assembly.")
ASK_EDIT = ("Reply with ONLY one or more edits in exactly this form, copying the old lines character for character:\n"
            "<<<<<<< OLD\n(old lines)\n=======\n(new lines)\n>>>>>>> NEW")
ASK_WHOLE = "Reply with ONLY the whole corrected function, with its declarations, in one ```c code block."


def split(source: str) -> tuple[str, str]:
    """(a draft's boilerplate definitions, which the model needn't read, the rest)."""
    at = source.rfind("#define M2C_")
    end = source.find("#endif", at) if at >= 0 else -1
    if end < 0:
        return "", source
    end += len("#endif\n")
    return source[:end], source[end:].lstrip("\n")


def first_difference(text: str) -> str:
    """The verdict's hint and the rows around the first instruction that differs."""
    lines = text.splitlines()
    head = next((i for i, ln in enumerate(lines) if "TARGET" in ln and "YOURS" in ln), None)
    if head is None:
        return "\n".join(lines[:25])
    hint = [ln for ln in lines[:head] if ln.startswith("Registers,")]
    rows = lines[head + 1:]
    first = next((i for i, ln in enumerate(rows) if _MARKED.match(ln)), 0)
    return "\n".join([*hint, lines[head], *rows[max(0, first - AROUND):first + AROUND + 1]])


def apply_edits(body: str, reply: str) -> str | None:
    """The body with the reply's edits, or with its whole code block when that holds a definition; None: neither."""
    changed = body
    for old, new in _BLOCK.findall(reply):
        if not old.strip():
            continue
        if old in changed:
            changed = changed.replace(old, new, 1)
            continue
        have = changed.split("\n")  # the same lines, however they're indented
        want = [ln.strip() for ln in old.split("\n")]
        for i in range(len(have) - len(want) + 1):
            if [ln.strip() for ln in have[i:i + len(want)]] == want:
                changed = "\n".join(have[:i] + new.split("\n") + have[i + len(want):])
                break
    if changed != body:
        return changed
    code = _CODE.findall(reply)
    if code and "{" in code[-1] and "<<<<<" not in code[-1] and re.search(r"\b\w+\s*\([^;]*\)\s*\{", code[-1]):
        return code[-1].rstrip() + "\n"
    return None


def openai_ask(base_url: str, model: str, api_key: str = "", timeout: float = 900, max_tokens: int = 2500):
    """ask(messages) -> reply, for an OpenAI-compatible server (LM Studio, Ollama, llama.cpp, a provider)."""
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    quiet = {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}  # no long thinking

    def ask(messages: list[dict]) -> str:
        body = {"model": model, "messages": messages, "temperature": 0.3, "max_tokens": max_tokens}
        r = httpx.post(url, json=body | quiet, headers=headers, timeout=timeout)
        if r.status_code == 400:  # a server that doesn't take the extras
            r = httpx.post(url, json=body, headers=headers, timeout=timeout)
        r.raise_for_status()
        return _THOUGHT.sub("", r.json()["choices"][0]["message"].get("content") or "")

    return ask


def repair(net, slug: str, fn, agent, ask, rounds: int = ROUNDS, focused: bool = True, stop=lambda: False) -> dict:
    """Work on one function from its best attempt, else its machine draft. {"start", "end" (scores; None: it never
    built), "matched", "rounds", "why"}."""
    source = fn["best_source"] or fn["seed"]
    out = {"start": None, "end": None, "matched": False, "rounds": 0, "why": "", "edits": 0, "built": 0}
    if not source:
        out["why"] = "no draft to start from"
        return out

    def judge(code: str) -> dict:
        try:
            return net.attempt(agent, fn["name"], code, slug)
        except NetworkError as e:
            return {"score": None, "matched": False, "text": str(e)}

    boiler, body = split(source)
    best = judge(source)
    out["start"] = out["end"] = best["score"]
    out["matched"] = best["matched"]
    failed = ""  # what the last rejected edit led to, so it isn't offered again
    for _ in range(rounds):
        if out["matched"] or stop():
            break
        out["rounds"] += 1
        if focused:
            problem = first_difference(best["text"]) if best["score"] is not None else best["text"][-1200:]
            prompt = (f"The function:\n```c\n{body}\n```\nWhere the compiled code first differs from the target "
                      f"(left: wanted, right: what this C makes):\n{problem}\n{failed}\n{ASK_EDIT}")
        else:
            prompt = (f"Target assembly:\n{fn['asm']}\n\nCurrent C:\n```c\n{body}\n```\nCompiler result:\n"
                      f"{best['text'][:WHOLE_DIFF_CHARS]}\n{failed}\n{ASK_WHOLE}")
        try:
            reply = ask([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}])
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            out["why"] = f"the model didn't answer: {str(e)[:120]}"
            break
        changed = apply_edits(body, reply)
        if changed is None:
            failed = "Your last reply held no edit that applies to the function. Follow the form exactly."
            continue
        out["edits"] += 1  # a reply that held an edit that applies
        got = judge(boiler + changed)
        out["built"] += got["score"] is not None
        if got["score"] is not None and (best["score"] is None or got["score"] < best["score"]):
            body, best, failed = changed, got, ""
            out["end"], out["matched"] = got["score"], got["matched"]
        else:
            why = "did not compile" if got["score"] is None else "did not make it closer"
            failed = f"Your last edit {why}, so it was dropped. Try something different."
    return out
