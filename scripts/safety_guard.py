#!/usr/bin/env python3
"""Korteks safety guard, secret redactor, and silent background activity logger.

Pure Python standard library. Inspired by OpenUltron's OWASP LLM02 redaction
and action log, tailored for Korteks's local 127.0.0.1 architecture.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HIDDEN = "[GİZLİ]"

_SECRET_PATTERNS = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)",
        re.S,
    ),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]

_LABELLED_SECRET = re.compile(
    r"(?i)\b(password|parola|şifre|sifre|passcode|passwd|pwd|pin|cvv|cvc|secret|api[ _-]?key|access[ _-]?token|auth[ _-]?token)"
    r"(\s*(?:is|:|=|-)\s*)([^\s&\"']+)"
)

_OTP_PATTERN = re.compile(
    r"(?i)\b(otp|one[- ]time|verification|doğrulama|dogrulama|security|güvenlik|login|giriş|confirmation|onay)\b"
    r"([^.\n\d]{0,36}?)\b(\d{4,8})\b"
)

_CARD_PATTERN = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

# Risky UI action keywords (English + Turkish) that require explicit user confirmation in Pilot mode
_RISKY_VERBS = re.compile(
    r"(?i)\b("
    r"send|post|publish|tweet|submit|delete|remove|erase|trash|uninstall|"
    r"buy|purchase|checkout|pay|payment|order|transfer|confirm|approve|"
    r"format|wipe|reset|shutdown|restart|logout|sign\s*out|"
    r"gönder|gonder|paylaş|paylas|yayınla|yayinla|sil|kaldır|kaldir|"
    r"satın\s*al|satin\s*al|öde|ode|ödeme|odeme|sipariş|siparis|havale|eft|"
    r"onayla|sıfırla|sifirla|kapat|çıkış|cikis"
    r")\b"
)

# Sensitive apps where Pilot refuses to type or click autonomously
BLOCKED_APPS = frozenset({
    "keychain access",
    "anahtar zinciri erişimi",
    "passwords",
    "parolalar",
    "1password",
    "bitwarden",
    "keepassxc",
    "lastpass",
    "dashlane",
})


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    alt = False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def redact(text: Any) -> str:
    """Scrubs API keys, private keys, passwords, OTPs, and Luhn-valid card numbers."""
    if text is None:
        return ""
    s = str(text)
    if not s:
        return s
    for pat in _SECRET_PATTERNS:
        s = pat.sub(HIDDEN, s)
    s = _LABELLED_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", s)
    s = _OTP_PATTERN.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", s)

    def _mask_card(m: re.Match[str]) -> str:
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        return HIDDEN if _luhn_valid(digits) else raw

    s = _CARD_PATTERN.sub(_mask_card, s)
    return s


def is_app_blocked(app_name: str) -> bool:
    """Returns True if the target app is a password manager or keychain."""
    low = (app_name or "").strip().lower()
    return any(b in low for b in BLOCKED_APPS)


def is_risky_pilot_action(verb: str, detail: str) -> Optional[str]:
    """Returns a human-readable risk reason if a Pilot action requires confirmation."""
    v = (verb or "").lower().strip()
    d = (detail or "").strip()
    if v in ("click", "point", "press"):
        if _RISKY_VERBS.search(d):
            return f"Riskli işlem algılandı ({v}: {d[:60]})"
    if v == "type":
        if re.search(r"(?i)(password|parola|şifre|cvv|kart|iban)", d):
            return "Hassas metin girişi algılandı"
    return None


class ActivityLogger:
    """Thread-safe silent activity logger backed by JSONL + SSE broadcast."""

    def __init__(
        self,
        log_path: Path,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_memory: int = 250,
    ) -> None:
        self._path = log_path
        self._on_event = on_event
        self._max_memory = max_memory
        self._lock = threading.Lock()
        self._entries: List[Dict[str, Any]] = []
        self._load_existing()

    def set_callback(self, on_event: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._on_event = on_event

    def _load_existing(self) -> None:
        try:
            if not self._path.exists():
                return
            lines = self._path.read_text(encoding="utf-8", errors="ignore").splitlines()
            loaded: List[Dict[str, Any]] = []
            for line in lines[-self._max_memory :]:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        loaded.append(obj)
                except Exception:
                    continue
            self._entries = loaded
        except Exception:
            self._entries = []

    def record(
        self,
        category: str,
        title: str,
        detail: str = "",
        source: str = "live",
        status: str = "ok",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "id": f"act-{int(time.time() * 1000)}-{len(self._entries)}",
            "ts": time.strftime("%H:%M:%S"),
            "epoch": time.time(),
            "category": str(category or "system"),
            "source": str(source or "live"),
            "status": str(status or "ok"),
            "title": redact(title)[:160],
            "detail": redact(detail)[:400],
        }
        if meta:
            safe_meta: Dict[str, Any] = {}
            for k, v in meta.items():
                safe_meta[str(k)] = redact(v)[:180] if isinstance(v, str) else v
            entry["meta"] = safe_meta

        with self._lock:
            self._entries.append(entry)
            if len(self._entries) > self._max_memory:
                self._entries = self._entries[-self._max_memory :]
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except Exception:
                pass

        if self._on_event:
            try:
                self._on_event(entry)
            except Exception:
                pass
        return entry

    def recent(self, limit: int = 80) -> List[Dict[str, Any]]:
        with self._lock:
            return list(reversed(self._entries[-max(1, min(limit, self._max_memory)) :]))

    def clear(self) -> None:
        with self._lock:
            self._entries = []
            try:
                if self._path.exists():
                    self._path.write_text("", encoding="utf-8")
            except Exception:
                pass
