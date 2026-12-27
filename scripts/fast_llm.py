#!/usr/bin/env python3
"""Korteks Fast HTTP Streaming LLM Client (pure Python stdlib, ~0.4-0.9s latency).

Supports free-tier direct APIs without CLI cold-start overhead:
- Gemini (Google AI Studio, free): gemini-2.5-flash (text + vision!)
- Groq (free): llama-3.3-70b-versatile
- NVIDIA (build.nvidia.com, free): meta/llama-3.3-70b-instruct
- OpenRouter (:free): google/gemini-2.0-flash-exp:free
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

PROVIDER_DEFAULTS: Dict[str, Dict[str, str]] = {
    "gemini": {
        "label": "Gemini (Google AI Studio — Ücretsiz)",
        "model": "gemini-2.5-flash",
        "base": "https://generativelanguage.googleapis.com/v1beta",
    },
    "groq": {
        "label": "Groq (Ücretsiz)",
        "model": "llama-3.3-70b-versatile",
        "base": "https://api.groq.com/openai/v1/chat/completions",
    },
    "nvidia": {
        "label": "NVIDIA NIM (build.nvidia.com — Ücretsiz)",
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "base": "https://integrate.api.nvidia.com/v1/chat/completions",
    },
    "openrouter": {
        "label": "OpenRouter (:free — Ücretsiz)",
        "model": "google/gemini-2.0-flash-exp:free",
        "base": "https://openrouter.ai/api/v1/chat/completions",
    },
}


class LiveKeyStore:
    """Stores Live API provider + key safely outside git repos (mode 0600)."""

    def __init__(self, key_file: Path) -> None:
        self._path = key_file
        self._lock = threading.Lock()

    def load(self) -> Dict[str, str]:
        with self._lock:
            try:
                if self._path.exists():
                    data = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        provider = str(data.get("provider") or "gemini").lower()
                        if provider not in PROVIDER_DEFAULTS:
                            provider = "gemini"
                        return {
                            "provider": provider,
                            "apiKey": str(data.get("apiKey") or "").strip(),
                            "model": str(data.get("model") or "").strip(),
                        }
            except Exception:
                pass
            return {"provider": "gemini", "apiKey": "", "model": ""}

    def save(self, provider: str, api_key: Optional[str] = None, model: str = "") -> Dict[str, Any]:
        prov = (provider or "gemini").strip().lower()
        if prov not in PROVIDER_DEFAULTS:
            prov = "gemini"
        cur = self.load()
        final_key = cur["apiKey"] if api_key is None else str(api_key).strip()
        final_model = str(model or "").strip()
        payload = {"provider": prov, "apiKey": final_key, "model": final_model}
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(self._path, 0o600)
            except OSError:
                pass
        return self.public_info()

    def has_key(self) -> bool:
        return bool(self.load().get("apiKey"))

    def public_info(self) -> Dict[str, Any]:
        cfg = self.load()
        key = cfg["apiKey"]
        masked = ""
        if len(key) >= 10:
            masked = f"{key[:5]}…{key[-4:]}"
        elif key:
            masked = "••••••"
        return {
            "hasKey": bool(key),
            "provider": cfg["provider"],
            "model": cfg["model"] or PROVIDER_DEFAULTS[cfg["provider"]]["model"],
            "maskedKey": masked,
        }


def _stream_gemini(
    api_key: str,
    model: str,
    system_prompt: str,
    user_text: str,
    image_path: Optional[str],
    out_q: queue.Queue[Optional[str]],
    max_tokens: int = 240,
) -> None:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:streamGenerateContent?alt=sse&key={api_key}"
    )
    parts: List[Dict[str, Any]] = []
    if image_path and os.path.exists(image_path):
        b64 = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
    parts.append({"text": user_text})

    body: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_tokens,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    buf = ""
    try:
        with urllib.request.urlopen(req, timeout=22) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if not payload_str or payload_str == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload_str)
                except Exception:
                    continue
                cands = obj.get("candidates") or []
                if not cands:
                    continue
                c_parts = ((cands[0].get("content") or {}).get("parts")) or []
                for p in c_parts:
                    delta = p.get("text")
                    if delta:
                        buf += delta
                        while "\n" in buf:
                            ln, buf = buf.split("\n", 1)
                            if ln.strip():
                                out_q.put(ln)
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="ignore")[:180]
        except Exception:
            pass
        out_q.put(f"__ERROR__:API hatası ({exc.code}): {err_body or exc.reason}")
    except Exception as exc:
        out_q.put(f"__ERROR__:Bağlantı hatası: {exc}")
    finally:
        if buf.strip():
            out_q.put(buf)
        out_q.put(None)


def _stream_openai_compat(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_text: str,
    image_path: Optional[str],
    out_q: queue.Queue[Optional[str]],
    max_tokens: int = 600,
) -> None:
    messages: List[Dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})

    if image_path and os.path.exists(image_path):
        b64 = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        )
    else:
        messages.append({"role": "user", "content": user_text})

    body: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": max(max_tokens, 512),
        "stream": True,
    }
    # Disable slow chain-of-thought reasoning on NVIDIA Nemotron / Qwen models for sub-second Pilot speed
    if "integrate.api.nvidia.com" in url:
        body["chat_template_kwargs"] = {"enable_thinking": False}

    raw_body = json.dumps(body).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://korteks.local",
        "X-Title": "Korteks Live",
    }

    buf = ""
    in_think = False
    last_err = ""
    for attempt in range(2):
        req = urllib.request.Request(url, data=raw_body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=22) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload_str = line[5:].strip()
                    if not payload_str or payload_str == "[DONE]":
                        continue
                    try:
                        obj = json.loads(payload_str)
                    except Exception:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = ((choices[0].get("delta") or {}).get("content")) or ""
                    if not delta:
                        continue
                    buf += delta
                    # Strip any <think>...</think> blocks emitted inline
                    while True:
                        if in_think:
                            end_idx = buf.find("</think>")
                            if end_idx == -1:
                                buf = ""
                                break
                            buf = buf[end_idx + 8 :]
                            in_think = False
                        start_idx = buf.find("<think>")
                        if start_idx != -1:
                            before = buf[:start_idx]
                            buf = buf[start_idx + 7 :]
                            in_think = True
                            if before.strip():
                                for ln in before.splitlines():
                                    if ln.strip():
                                        out_q.put(ln)
                        else:
                            break
                    if not in_think:
                        while "\n" in buf:
                            ln, buf = buf.split("\n", 1)
                            if ln.strip():
                                out_q.put(ln)
            last_err = ""
            break
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="ignore")[:180]
            except Exception:
                pass
            last_err = f"API hatası ({exc.code}): {err_body or exc.reason}"
            if exc.code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.75)
                continue
            break
        except Exception as exc:
            last_err = f"Bağlantı hatası: {exc}"
            if attempt == 0:
                time.sleep(0.5)
                continue
            break

    if last_err:
        out_q.put(f"__ERROR__:{last_err}")
    elif buf.strip() and not in_think:
        out_q.put(buf)
    out_q.put(None)


def stream_fast_lines(
    keystore: LiveKeyStore,
    system_prompt: str,
    user_text: str,
    image_path: Optional[str] = None,
    max_tokens: int = 240,
) -> queue.Queue[Optional[str]]:
    """Spawns a background streaming HTTP call and returns a queue of completed lines (None = EOF)."""
    q: queue.Queue[Optional[str]] = queue.Queue()
    cfg = keystore.load()
    key = cfg["apiKey"]
    if not key:
        q.put('done "Live Mod için önce Ayarlar\'dan ücretsiz bir API anahtarı eklemelisin."')
        q.put(None)
        return q

    prov = cfg["provider"]
    model = cfg["model"] or PROVIDER_DEFAULTS[prov]["model"]
    if prov == "gemini":
        target = _stream_gemini
        args = (key, model, system_prompt, user_text, image_path, q, max_tokens)
    else:
        url = PROVIDER_DEFAULTS[prov]["base"]
        target = _stream_openai_compat
        args = (url, key, model, system_prompt, user_text, image_path, q, max_tokens)

    threading.Thread(target=target, args=args, daemon=True, name="korteks-fast-llm").start()
    return q
