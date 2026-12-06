"""Model access with a replay ledger.

Every call is keyed by a hash of its inputs and stored under ledger/. Modes
(env TF_MODE):
  live   - use a recorded response if one exists, otherwise call and record (default)
  replay - recorded responses only; a missing call is an error (judges, CI, no keys)
  fresh  - always call the provider and overwrite the record

Providers: gemini (REST), groq (OpenAI-compatible REST), claude-code (headless CLI).
Agentic edits (implementer / strong solver) run Claude Code inside a worktree; the
ledger stores the resulting diff so a replay reproduces the exact same patch.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .util import append_jsonl, log, read_json, run, sha256_text, write_json


class LLMError(RuntimeError):
    pass


class ReplayMiss(LLMError):
    pass


@dataclass
class LLMResult:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    cached: bool = False
    key: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def json(self) -> Any:
        return extract_json(self.text)


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in text (handles ```json fences)."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        while start != -1:
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(text)):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start:i + 1])
                        except json.JSONDecodeError:
                            break
            start = text.find(open_ch, start + 1)
    raise LLMError(f"no JSON found in model output: {text[:300]!r}")


def _post_json(url: str, payload: dict, headers: dict, timeout: float = 180) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class LLM:
    """Role-based model router with ledger, retries and provider fallbacks."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.mode = os.environ.get("TF_MODE", "live")
        self.ledger_dir = cfg.ledger
        self.calls_log = cfg.evidence / "llm_calls.jsonl"

    # ------------------------------------------------------------------ helpers
    def spec_for(self, role: str) -> str:
        spec = self.cfg.models.get(role)
        if not spec:
            raise LLMError(f"no model configured for role {role!r}")
        return spec

    def _key(self, payload: dict) -> str:
        return sha256_text(json.dumps(payload, sort_keys=True))

    def _record_path(self, key: str) -> Path:
        return self.ledger_dir / key[:2] / f"{key}.json"

    def _load(self, key: str) -> dict | None:
        return read_json(self._record_path(key))

    def _save(self, key: str, payload: dict, result: LLMResult) -> None:
        write_json(self._record_path(key), {
            "request": payload,
            "response": {"text": result.text, "model": result.model,
                         "tokens_in": result.tokens_in, "tokens_out": result.tokens_out,
                         "cost_usd": result.cost_usd, "extra": result.extra},
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })

    def _log_call(self, role: str, tag: str, result: LLMResult) -> None:
        append_jsonl(self.calls_log, {
            "t": time.time(), "role": role, "tag": tag, "model": result.model,
            "tokens_in": result.tokens_in, "tokens_out": result.tokens_out,
            "cost_usd": result.cost_usd, "cached": result.cached, "key": result.key,
        })

    # ------------------------------------------------------------------ public
    def complete(self, role: str, system: str, prompt: str, *, json_mode: bool = False,
                 temperature: float = 0.2, max_tokens: int = 16000, tag: str = "",
                 variant: int = 0, spec: str | None = None) -> LLMResult:
        """Text completion for a role. Falls back across providers on failure."""
        primary = spec or self.spec_for(role)
        chain = [primary] + [s for s in self.cfg.models.get("fallbacks", []) if s != primary]
        last_err: Exception | None = None
        for model_spec in chain:
            payload = {"kind": "complete", "model": model_spec, "system": system,
                       "prompt": prompt, "json": json_mode, "temperature": temperature,
                       "variant": variant}
            key = self._key(payload)
            rec = self._load(key) if self.mode != "fresh" else None
            if rec is not None:
                r = rec["response"]
                res = LLMResult(r["text"], r["model"], r.get("tokens_in", 0), r.get("tokens_out", 0),
                                r.get("cost_usd", 0.0), cached=True, key=key, extra=r.get("extra", {}))
                self._log_call(role, tag, res)
                return res
            if self.mode == "replay":
                last_err = ReplayMiss(f"replay miss for role={role} tag={tag} model={model_spec}")
                continue
            try:
                res = self._call(model_spec, system, prompt, json_mode, temperature, max_tokens)
                res.key = key
                if json_mode:
                    extract_json(res.text)  # validate; raises -> next provider
                self._save(key, payload, res)
                self._log_call(role, tag, res)
                return res
            except Exception as exc:  # noqa: BLE001 - provider errors are varied
                last_err = exc
                log(f"model {model_spec} failed for {role}/{tag}: {exc}", level="warn")
        raise LLMError(f"all providers failed for role {role}: {last_err}")

    def complete_json(self, role: str, system: str, prompt: str, **kw: Any) -> tuple[Any, LLMResult]:
        res = self.complete(role, system, prompt, json_mode=True, **kw)
        return res.json(), res

    # ------------------------------------------------------------------ providers
    def _call(self, model_spec: str, system: str, prompt: str, json_mode: bool,
              temperature: float, max_tokens: int) -> LLMResult:
        provider, _, model = model_spec.partition(":")
        delay = 4.0
        for attempt in range(6):
            try:
                if provider == "gemini":
                    return self._gemini(model, system, prompt, json_mode, temperature, max_tokens)
                if provider == "groq":
                    return self._groq(model, system, prompt, json_mode, temperature, max_tokens)
                if provider == "claude-code":
                    return self._claude_text(model, system, prompt)
                raise LLMError(f"unknown provider {provider!r}")
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:500]
                if exc.code in (429, 500, 502, 503, 504) and attempt < 5:
                    log(f"{provider} HTTP {exc.code}, retry in {delay:.0f}s", level="warn")
                    time.sleep(delay)
                    delay = min(delay * 2, 90)
                    continue
                raise LLMError(f"{provider} HTTP {exc.code}: {body}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < 5:
                    time.sleep(delay)
                    delay = min(delay * 2, 90)
                    continue
                raise LLMError(f"{provider} network error: {exc}") from exc
        raise LLMError("unreachable")

    def _gemini(self, model: str, system: str, prompt: str, json_mode: bool,
                temperature: float, max_tokens: int) -> LLMResult:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY not set")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        gen: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if json_mode:
            gen["responseMimeType"] = "application/json"
        payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                   "systemInstruction": {"parts": [{"text": system}]},
                   "generationConfig": gen}
        data = _post_json(url, payload, {})
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"gemini returned no candidates: {str(data)[:300]}")
        parts = cands[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        usage = data.get("usageMetadata", {})
        return LLMResult(text, f"gemini:{model}", usage.get("promptTokenCount", 0),
                         usage.get("candidatesTokenCount", 0))

    def _groq(self, model: str, system: str, prompt: str, json_mode: bool,
              temperature: float, max_tokens: int) -> LLMResult:
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise LLMError("GROQ_API_KEY not set")
        payload: dict[str, Any] = {
            "model": model, "temperature": temperature, "max_tokens": min(max_tokens, 32000),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = _post_json("https://api.groq.com/openai/v1/chat/completions", payload,
                          {"Authorization": f"Bearer {key}"})
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage", {})
        return LLMResult(text, f"groq:{model}", usage.get("prompt_tokens", 0),
                         usage.get("completion_tokens", 0))

    def _claude_bin(self) -> str:
        exe = shutil.which("claude")
        if not exe:
            raise LLMError("claude CLI not found on PATH (install Claude Code and log in)")
        return exe

    def _claude_text(self, model: str, system: str, prompt: str) -> LLMResult:
        full = f"{system}\n\n{prompt}"
        res = run([self._claude_bin(), "-p", full, "--output-format", "json", "--model", model,
                   "--allowedTools", ""], timeout=900)
        return self._parse_claude(res, model)

    @staticmethod
    def _parse_claude(res, model: str) -> LLMResult:
        if not res.ok and not res.stdout.strip():
            raise LLMError(f"claude CLI failed: {res.stderr[-800:]}")
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError:
            return LLMResult(res.stdout, f"claude-code:{model}")
        usage = data.get("usage", {}) or {}
        return LLMResult(data.get("result", "") or "", f"claude-code:{model}",
                         int(usage.get("input_tokens", 0) or 0) + int(usage.get("cache_read_input_tokens", 0) or 0),
                         int(usage.get("output_tokens", 0) or 0),
                         float(data.get("total_cost_usd", 0.0) or 0.0),
                         extra={"is_error": data.get("is_error", False), "num_turns": data.get("num_turns")})

    # ------------------------------------------------------------------ agentic edit
    def agent_edit(self, role: str, prompt: str, worktree: Path, *, tag: str = "",
                   variant: int = 0, diff_paths: list[str] | None = None) -> tuple[str, LLMResult]:
        """Run a coding agent in `worktree` and return (unified diff, result).

        claude-code: headless Claude Code with read/edit tools only (cannot run code).
        gemini / groq: edit-block protocol, applied by our own parser.
        The resulting diff is what gets recorded, so replay is exact.
        """
        from . import editblocks, repo

        spec = self.spec_for(role)
        base_state = repo.tree_fingerprint(worktree)
        payload = {"kind": "agent_edit", "model": spec, "prompt": prompt,
                   "base": base_state, "variant": variant}
        key = self._key(payload)
        rec = self._load(key) if self.mode != "fresh" else None
        if rec is not None:
            r = rec["response"]
            res = LLMResult(r["text"], r["model"], r.get("tokens_in", 0), r.get("tokens_out", 0),
                            r.get("cost_usd", 0.0), cached=True, key=key, extra=r.get("extra", {}))
            diff = r["extra"].get("diff", "")
            if diff:
                repo.apply_patch(worktree, diff)
            self._log_call(role, tag, res)
            return diff, res
        if self.mode == "replay":
            raise ReplayMiss(f"replay miss for agent_edit role={role} tag={tag}")

        provider, _, model = spec.partition(":")
        if provider == "claude-code":
            cres = run([self._claude_bin(), "-p", prompt, "--output-format", "json", "--model", model,
                        "--allowedTools", "Read,Edit,Write,Glob,Grep",
                        "--permission-mode", "acceptEdits"], cwd=worktree, timeout=1800)
            res = self._parse_claude(cres, model)
        else:
            files = editblocks.context_files(worktree, prompt)
            ctx = "\n\n".join(f"### FILE: {rel}\n```\n{(worktree / rel).read_text(encoding='utf-8')}\n```"
                              for rel in files)
            res = self.complete(role, editblocks.SYSTEM, f"{prompt}\n\n# Repository files\n{ctx}",
                                temperature=0.3, tag=f"{tag}:blocks", variant=variant, spec=spec)
            applied = editblocks.apply_blocks(worktree, res.text)
            res.extra["blocks_applied"] = applied
        diff = repo.diff(worktree, paths=diff_paths)
        res.extra["diff"] = diff
        res.key = key
        self._save(key, payload, res)
        self._log_call(role, tag, res)
        return diff, res

    # ------------------------------------------------------------------ usage summary
    def usage_summary(self) -> dict[str, Any]:
        totals: dict[str, Any] = {"calls": 0, "cached": 0, "tokens_in": 0, "tokens_out": 0,
                                  "cost_usd": 0.0, "by_role": {}}
        if not self.calls_log.exists():
            return totals
        for line in self.calls_log.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            totals["calls"] += 1
            totals["cached"] += int(rec.get("cached", False))
            if rec.get("cached"):
                continue
            totals["tokens_in"] += rec.get("tokens_in", 0)
            totals["tokens_out"] += rec.get("tokens_out", 0)
            totals["cost_usd"] += rec.get("cost_usd", 0.0)
            role = totals["by_role"].setdefault(rec["role"], {"calls": 0, "tokens": 0})
            role["calls"] += 1
            role["tokens"] += rec.get("tokens_in", 0) + rec.get("tokens_out", 0)
        return totals

    def ping(self, spec: str) -> tuple[bool, str]:
        try:
            res = self._call(spec, "Reply with the single word OK.", "OK?", False, 0.0, 16) \
                if not spec.startswith("claude-code") else self._claude_text(spec.split(":")[1], "", "Reply OK")
            return True, res.text.strip()[:40]
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]
