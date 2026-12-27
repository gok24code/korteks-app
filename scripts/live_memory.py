#!/usr/bin/env python3
"""Korteks Live Memory ("Bunu hatırla / ... neydi? / ... unut").

Stores transparent markdown notes inside jarvis-hafiza/resources/live-memory.md
so Korteks's 3D Neural Graph file watcher automatically reflects every new memory.
Refuses to store passwords, PINs, card numbers, or API secrets.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from safety_guard import HIDDEN, redact

_SENSITIVE_HINT = re.compile(
    r"(?i)\b(şifre\w*|sifre\w*|parola\w*|password\w*|pin\s*kod\w*|cvv|kart\s*numara\w*|iban|api\s*key|secret|token)\b"
)

_REMEMBER_PATTERNS = [
    re.compile(r"^(?:bunu|şunu|sunu)\s+hatırla[:,\s]+(.+)$", re.I),
    re.compile(r"^hatırla[:,\s]+(.+)$", re.I),
    re.compile(r"^(.+?)\s+(?:olduğunu|oldugunu|ettiğimi|ettigimi|koyduğumu|koydugumu|bıraktığımı|biraktigimi)\s+hatırla$", re.I),
    re.compile(r"^(.+?)\s+hatırla$", re.I),
    re.compile(r"^(?:şunu|sunu|bunu)?\s*not\s+(?:et|al)[:,\s]+(.+)$", re.I),
    re.compile(r"^remember\s+(?:that\s+)?(.+)$", re.I),
]

_FORGET_PATTERNS = [
    re.compile(r"^(.+?)\s+(?:bilgisini\s+|notunu\s+)?unut$", re.I),
    re.compile(r"^forget\s+(?:about\s+)?(.+)$", re.I),
]

_LIST_MEM_PATTERN = re.compile(
    r"^(?:neler\s+hatırlıyorsun|hafızanda\s+ne(?:ler)?\s+var|notlarım\s+ne(?:ler)?|what\s+do\s+you\s+remember)$",
    re.I,
)

_RECALL_TRIGGER = re.compile(
    r"(?i)(nereye|nerede|neydi|kaçıncı|kacinci|hatırlıyor\s*musun|hatirliyor\s*musun|hafızanda|hafizanda|where\s+did\s+i|what\s+was\s+my)"
)

_STOPWORDS = frozenset({
    "ben", "benim", "bir", "bu", "şu", "o", "ve", "ile", "mi", "mı", "mu", "mü",
    "ne", "nerede", "nereye", "neydi", "nasıl", "var", "mısın", "misin", "musun",
    "hatırla", "hatırlıyor", "hatirliyor", "hafızanda", "hafizanda", "kanka",
    "where", "what", "did", "was", "the", "that", "remember", "about",
})


def _tokens(text: str) -> List[str]:
    words = re.findall(r"[a-zçğıöşü0-9]{2,}", (text or "").lower())
    return [w for w in words if w not in _STOPWORDS]


class LiveMemoryStore:
    def __init__(self, memory_file: Path) -> None:
        self._path = memory_file

    def _read_items(self) -> List[Dict[str, str]]:
        if not self._path.exists():
            return []
        items: List[Dict[str, str]] = []
        try:
            for line in self._path.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = re.match(r"^- \[([^\]]+)\]\s+(.+)$", line.strip())
                if m:
                    items.append({"ts": m.group(1), "text": m.group(2).strip()})
        except Exception:
            pass
        return items

    def _write_items(self, items: List[Dict[str, str]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        header = (
            "# Canlı Hafıza (Korteks Live)\n\n"
            "> Live Mod'da sesli veya yazılı olarak kaydedilen kişisel notlar.\n\n"
        )
        body = "\n".join(f"- [{it['ts']}] {it['text']}" for it in items[-120:])
        self._path.write_text(header + body + ("\n" if body else ""), encoding="utf-8")

    def remember(self, note: str) -> Dict[str, Any]:
        clean = (note or "").strip(" .!?")
        if not clean:
            return {"ok": False, "reply": "Ne hatırlamamı istediğini tam anlayamadım."}
        if _SENSITIVE_HINT.search(clean) or HIDDEN in redact(clean):
            return {
                "ok": False,
                "blocked": True,
                "reply": "Güvenlik nedeniyle şifre, PIN, kart numarası veya gizli anahtarları hafızaya kaydetmiyorum.",
            }
        safe = redact(clean)
        items = self._read_items()
        ts = time.strftime("%Y-%m-%d %H:%M")
        items.append({"ts": ts, "text": safe})
        self._write_items(items)
        return {"ok": True, "reply": f"Hafızaya aldım: {safe}.", "note": safe}

    def forget(self, query: str) -> Dict[str, Any]:
        q_toks = set(_tokens(query))
        if not q_toks:
            return {"ok": False, "reply": "Neyi unutmamı istediğini biraz daha net söyler misin?"}
        items = self._read_items()
        kept: List[Dict[str, str]] = []
        removed: List[str] = []
        for it in items:
            low = it["text"].lower()
            matched = any(
                (tok in low) or (len(tok) >= 4 and tok[:4] in low)
                for tok in q_toks
            )
            if matched or query.lower() in low:
                removed.append(it["text"])
            else:
                kept.append(it)
        if not removed:
            return {"ok": False, "reply": "Bununla eşleşen bir hafıza kaydı bulamadım."}
        self._write_items(kept)
        return {"ok": True, "reply": f"Hafızadan sildim: {removed[-1]}.", "removed": removed}

    def search(self, query: str) -> List[Dict[str, str]]:
        q_toks = _tokens(query)
        if not q_toks:
            return []
        items = self._read_items()
        scored: List[tuple[int, Dict[str, str]]] = []
        for it in items:
            low = it["text"].lower()
            score = 0
            for tok in q_toks:
                if tok in low:
                    score += 2
                elif len(tok) >= 4 and tok[:4] in low:
                    score += 1
            if score > 0:
                scored.append((score, it))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [it for _, it in scored[:5]]

    def list_recent(self, limit: int = 5) -> List[Dict[str, str]]:
        return list(reversed(self._read_items()[-limit:]))

    def try_handle(self, raw_text: str) -> Optional[Dict[str, Any]]:
        text = (raw_text or "").strip()
        text = re.sub(r"^(?:hey\s+|selam\s+)?(?:korteks|cortex|jarvis|carvis)[,:\s]+", "", text, flags=re.I)
        clean = text.strip(" .!?")
        if not clean:
            return None

        # 1. List memories
        if _LIST_MEM_PATTERN.match(clean):
            rec = self.list_recent(5)
            if not rec:
                return {"handled": True, "action": "memory_list", "reply": "Canlı hafızada henüz kayıtlı not yok."}
            joined = " · ".join(it["text"] for it in rec)
            return {"handled": True, "action": "memory_list", "reply": f"Son hafıza kayıtların: {joined}."}

        # 2. Remember
        for pat in _REMEMBER_PATTERNS:
            m = pat.match(clean)
            if m:
                res = self.remember(m.group(1))
                return {"handled": True, "action": "memory_save", **res}

        # 3. Forget
        for pat in _FORGET_PATTERNS:
            m = pat.match(clean)
            if m:
                res = self.forget(m.group(1))
                return {"handled": True, "action": "memory_forget", **res}

        # 4. Recall query (only intercept if we actually find a strong match in live-memory.md!)
        if _RECALL_TRIGGER.search(clean):
            matches = self.search(clean)
            if matches:
                top = matches[0]
                return {
                    "handled": True,
                    "action": "memory_recall",
                    "reply": f"Hatırladığım kadarıyla: {top['text']} ({top['ts']}).",
                    "matches": matches,
                }
        return None
