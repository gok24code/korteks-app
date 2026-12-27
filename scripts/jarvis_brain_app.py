#!/usr/bin/env python3
"""Jarvis Brain — local live neural graph server for Antigravity memory & projects.

Pure Python 3.9+ standard library. Serves a 3D-style interactive node graph
over 127.0.0.1 and streams live file-change events via Server-Sent Events (SSE).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

CONFIG_ROOT = Path.home() / ".gemini" / "config"
APP_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from fast_llm import LiveKeyStore, PROVIDER_DEFAULTS
from instant_commands import try_instant_command
from live_memory import LiveMemoryStore
from pilot_engine import PilotEngine, SwiftPilotBridge
from safety_guard import ActivityLogger, redact as _safety_redact

HTML_PATH = APP_ROOT / "resources" / "index.html"
EDITOR_HTML_PATH = APP_ROOT / "resources" / "editor.html"
LIVE_HTML_PATH = APP_ROOT / "resources" / "live.html"
HUD_DIR = APP_ROOT / "resources" / "hud"
GEMINI_MD = CONFIG_ROOT / "GEMINI.md"
SKILLS_DIR = CONFIG_ROOT / "skills"
MEMORY_DIR = SKILLS_DIR / "jarvis-hafiza" / "resources"
SISTEM_DIR = SKILLS_DIR / "jarvis-sistem"
TODO_FILE = MEMORY_DIR / "todo-state.md"
PROJECTS_FILE = MEMORY_DIR / "projects.md"
STATE_FILE = (
    (Path.home() / ".korteks" / "state.json")
    if ".app/Contents/Resources" in str(APP_ROOT) and not (Path.home() / ".gemini" / "config" / "skills" / "jarvis-brain" / "resources" / "state.json").exists()
    else (
        (Path.home() / ".gemini" / "config" / "skills" / "jarvis-brain" / "resources" / "state.json")
        if ".app/Contents/Resources" in str(APP_ROOT)
        else (APP_ROOT / "resources" / "state.json")
    )
)
HISTORY_FILE = STATE_FILE.parent / "conversations.json"
ACTIVITY_LOG_FILE = STATE_FILE.parent / "activity_log.jsonl"
LIVE_KEYS_FILE = STATE_FILE.parent / "live-keys.json"
AGY_BIN = Path.home() / ".local" / "bin" / "agy"
FORBIDDEN_ROOTS = ("/", "/System", "/Library", "/usr", "/bin", "/sbin", "/etc", "/Applications", "/var")

# Server-side only map: project node id -> real directory path (never leaked over /api/graph)
PROJECT_DIRS: Dict[str, str] = {}
STATE_LOCK = threading.Lock()
HISTORY_LOCK = threading.Lock()
MODELS_CACHE: Dict[str, Any] = {"ts": 0.0, "models": []}


def _load_history() -> List[Dict[str, Any]]:
    with HISTORY_LOCK:
        try:
            if HISTORY_FILE.exists():
                data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _save_history(items: List[Dict[str, Any]]) -> None:
    with HISTORY_LOCK:
        try:
            _atomic_write_text(
                HISTORY_FILE,
                json.dumps(items[:80], ensure_ascii=False, indent=2),
            )
        except Exception:
            pass


def _upsert_jarvis_history(conv_id: str, folder_name: str, turns: List[Dict[str, str]]) -> None:
    if not conv_id or not turns:
        return
    first_user = next((t.get("text", "") for t in turns if t.get("role") == "user" and t.get("text", "").strip()), "")
    title = _sanitize_text(first_user).strip().replace("\n", " ")[:64] or "Adsız oturum"
    now_str = time.strftime("%Y-%m-%d %H:%M")
    items = _load_history()
    existing = next((it for it in items if it.get("id") == conv_id), None)
    entry = {
        "id": conv_id,
        "title": title,
        "folderName": folder_name,
        "updatedAt": now_str,
        "createdAt": existing.get("createdAt", now_str) if existing else now_str,
        "turnCount": sum(1 for t in turns if t.get("role") == "user"),
        "turns": turns[-60:],
    }
    items = [it for it in items if it.get("id") != conv_id]
    items.insert(0, entry)
    _save_history(items)


def _list_agy_conversations() -> List[Dict[str, str]]:
    if not _safe_exists(AGY_BIN):
        return []
    try:
        proc = subprocess.run(
            [str(AGY_BIN), "conversations", "list"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        rows: List[Dict[str, str]] = []
        for line in (proc.stdout or "").splitlines():
            m = re.match(
                r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+(\d+(?:\.\d+)?\s+[KMGB]+)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(\S+)\s+(.*)$",
                line.strip(),
            )
            if m:
                rows.append({
                    "id": m.group(1),
                    "size": m.group(2),
                    "modified": m.group(3),
                    "status": m.group(4),
                    "title": m.group(5).strip() or "(adsız)",
                })
        return rows
    except Exception:
        return []


def _list_agy_models() -> List[Dict[str, str]]:
    now = time.time()
    if MODELS_CACHE["models"] and now - float(MODELS_CACHE["ts"]) < 300:
        return MODELS_CACHE["models"]
    if not _safe_exists(AGY_BIN):
        return []
    try:
        proc = subprocess.run(
            [str(AGY_BIN), "models"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        raw = (proc.stdout or "") + "\n" + (proc.stderr or "")
        # Strip ANSI escapes & carriage-return spinner frames
        raw = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw)
        models: List[Dict[str, str]] = []
        seen: set[str] = set()
        for chunk in re.split(r"[\r\n]+", (proc.stdout or "")):
            line = chunk.strip()
            if not line:
                continue
            m = re.match(r"^([a-z0-9][a-z0-9._-]+)\s+(.+)$", line)
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                models.append({"id": m.group(1), "label": m.group(2).strip()})
        if models:
            MODELS_CACHE["ts"] = now
            MODELS_CACHE["models"] = models
        return models
    except Exception:
        return MODELS_CACHE["models"]


def _load_state() -> Dict[str, Any]:
    with STATE_LOCK:
        try:
            if STATE_FILE.exists():
                data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {
            "lastDir": "",
            "lastProject": "",
            "lastMode": "plan",
            "recent": [],
            "settings": {
                "theme": "obsidian",
                "bgColor": "#0c0d10",
                "accentColor": "#e5a93c",
                "inkColor": "#f2f3f5",
                "windowWidth": 820,
                "windowHeight": 820,
                "model": "",
                "logLevel": "standard",
                "backupFreq": "off",
                "ttsEnabled": True,
                "voiceId": "",
                "autoSend": True,
                "hudSfx": True,
                "pythonPath": "",
                "pythonRunMode": "auto",
            },
        }


def _save_state(state: Dict[str, Any]) -> None:
    with STATE_LOCK:
        try:
            _atomic_write_text(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=2))
        except Exception:
            pass


def _record_dir(raw_dir: str, project_name: str = "") -> Dict[str, Any]:
    path_str = str(Path(raw_dir).expanduser().resolve())
    name = project_name.strip() or Path(path_str).name or "project"
    st = _load_state()
    st["lastDir"] = path_str
    st["lastProject"] = name
    recent = [
        item for item in st.get("recent", [])
        if isinstance(item, dict) and item.get("path") != path_str
    ]
    recent.insert(0, {"name": name, "path": path_str})
    st["recent"] = recent[:6]
    _save_state(st)
    return st


def _public_state() -> Dict[str, Any]:
    st = _load_state()
    last_dir = str(st.get("lastDir") or "")
    last_name = str(st.get("lastProject") or (Path(last_dir).name if last_dir else ""))
    recent_public = [
        {"idx": i, "name": str(item.get("name") or Path(str(item.get("path") or "")).name)}
        for i, item in enumerate(st.get("recent", []))
        if isinstance(item, dict) and item.get("path")
    ]
    raw_settings = st.get("settings") if isinstance(st.get("settings"), dict) else {}
    settings = {
        "theme": str(raw_settings.get("theme") or "obsidian"),
        "bgColor": str(raw_settings.get("bgColor") or "#0c0d10"),
        "accentColor": str(raw_settings.get("accentColor") or "#e5a93c"),
        "inkColor": str(raw_settings.get("inkColor") or "#f2f3f5"),
        "windowWidth": max(560, min(2560, int(raw_settings.get("windowWidth") or 820))),
        "windowHeight": max(520, min(1800, int(raw_settings.get("windowHeight") or 820))),
        "model": str(raw_settings.get("model") or ""),
        "logLevel": raw_settings.get("logLevel") if raw_settings.get("logLevel") in ("compact", "standard", "verbose") else "standard",
        "backupFreq": raw_settings.get("backupFreq") if raw_settings.get("backupFreq") in ("off", "daily", "weekly") else "off",
        "ttsEnabled": bool(raw_settings.get("ttsEnabled", True)),
        "voiceId": str(raw_settings.get("voiceId") or ""),
        "autoSend": bool(raw_settings.get("autoSend", True)),
        "hudSfx": bool(raw_settings.get("hudSfx", True)),
        "pythonPath": str(raw_settings.get("pythonPath") or ""),
        "pythonRunMode": raw_settings.get("pythonRunMode") if raw_settings.get("pythonRunMode") in ("auto", "module", "script") else "auto",
        "lastBackup": str(raw_settings.get("lastBackup") or ""),
    }
    return {
        "hasLastDir": bool(last_dir),
        "lastProject": last_name,
        "lastMode": st.get("lastMode") if st.get("lastMode") in ("plan", "sandbox", "auto") else "plan",
        "recent": recent_public,
        "settings": settings,
    }


def _git_branch(repo_path: Path) -> str:
    head = repo_path / ".git" / "HEAD"
    try:
        if not head.exists():
            return ""
        text = head.read_text(encoding="utf-8", errors="ignore").strip()
        if text.startswith("ref: refs/heads/"):
            return text.split("ref: refs/heads/", 1)[1]
        return text[:7]
    except OSError:
        return ""


def _scan_git_projects(base_dir_str: str) -> List[Tuple[str, Path, str]]:
    """Return [(name, resolved_path, branch)] for base_dir itself and immediate subdirs with .git."""
    found: List[Tuple[str, Path, str]] = []
    if not base_dir_str:
        return found
    base = Path(base_dir_str).expanduser()
    if not _safe_exists(base) or not base.is_dir():
        return found
    seen_paths: set[str] = set()

    def _maybe_add(p: Path) -> None:
        try:
            git_entry = p / ".git"
            if git_entry.exists():
                rp = p.resolve()
                key = str(rp)
                if key not in seen_paths:
                    seen_paths.add(key)
                    found.append((rp.name, rp, _git_branch(rp)))
        except OSError:
            pass

    _maybe_add(base)
    try:
        for child in sorted(base.iterdir(), key=lambda x: x.name.lower()):
            if child.name.startswith(".") or not child.is_dir():
                continue
            _maybe_add(child)
    except OSError:
        pass
    return found


ALLOWED_THEMES = (
    "obsidian", "iron-hud", "titanium", "phosphor", "paper",
    "midnight", "graphite", "nord", "solarized", "rosewood", "sand", "custom",
)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".next", "dist", "build", ".DS_Store"}
BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".icns", ".ico", ".pdf", ".zip", ".tar", ".gz", ".bin", ".o", ".so", ".dylib", ".exe", ".stl", ".step"}
MODEL_MESH_EXTS = {".stl", ".obj", ".glb"}
MODEL_PREVIEW_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
MODEL_CAD_EXTS = {".step", ".stp", ".3mf", ".blend"}
MODEL_MAX_BYTES = 40 * 1024 * 1024


def _list_project_models(root: Path | None = None, max_items: int = 240) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Scan active project directory for 3D models, CAD exports, and companion previews."""
    proj_root = root if root is not None else _safe_project_root()
    if proj_root is None:
        return "", [], []
    items: List[Dict[str, Any]] = []
    dir_stats: Dict[str, Dict[str, Any]] = {}
    root_depth = len(proj_root.parts)
    try:
        for cur, dirs, files in os.walk(proj_root):
            cur_path = Path(cur)
            if len(cur_path.parts) - root_depth >= 5:
                dirs[:] = []
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                fpath = cur_path / fname
                ext = fpath.suffix.lower()
                if ext in MODEL_MESH_EXTS:
                    kind = "mesh"
                elif ext in MODEL_CAD_EXTS:
                    kind = "cad"
                elif ext in MODEL_PREVIEW_EXTS:
                    kind = "image"
                else:
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                rel = str(fpath.relative_to(proj_root)).replace("\\", "/")
                rel_dir = str(cur_path.relative_to(proj_root)).replace("\\", "/")
                if rel_dir == ".":
                    rel_dir = ""
                items.append({
                    "rel": rel,
                    "name": fname,
                    "dir": rel_dir,
                    "ext": ext,
                    "kind": kind,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                })
                if kind in ("mesh", "cad"):
                    d = dir_stats.setdefault(rel_dir, {
                        "dir": rel_dir,
                        "label": rel_dir or proj_root.name,
                        "meshCount": 0,
                        "cadCount": 0,
                        "imageCount": 0,
                        "latestMtime": 0.0,
                        "latestFile": "",
                    })
                    if kind == "mesh":
                        d["meshCount"] += 1
                    else:
                        d["cadCount"] += 1
                    if st.st_mtime >= d["latestMtime"]:
                        d["latestMtime"] = st.st_mtime
                        d["latestFile"] = rel
                if len(items) >= max_items:
                    break
            if len(items) >= max_items:
                break
    except Exception:
        pass

    # Only include companion images that live in the same folder as at least one 3D/CAD file
    model_dirs = set(dir_stats.keys())
    filtered: List[Dict[str, Any]] = []
    for it in items:
        if it["kind"] == "image":
            if it["dir"] not in model_dirs:
                continue
            dir_stats[it["dir"]]["imageCount"] += 1
        filtered.append(it)

    filtered.sort(key=lambda x: (0 if x["kind"] == "mesh" else (1 if x["kind"] == "image" else 2), -x["mtime"], x["name"].lower()))
    sorted_dirs = sorted(dir_stats.values(), key=lambda x: -x["latestMtime"])
    return proj_root.name, filtered, sorted_dirs


def _find_recent_model_batch(session_dir: str, since_ts: float) -> Dict[str, Any] | None:
    """Return the newest model output batch created/updated after since_ts."""
    if not session_dir or since_ts <= 0:
        return None
    root = Path(session_dir)
    if not _safe_exists(root) or not root.is_dir():
        return None
    _, items, dirs = _list_project_models(root=root)
    if not dirs:
        return None
    recent_meshes = [
        it for it in items
        if it["kind"] in ("mesh", "cad") and it["mtime"] >= (since_ts - 2.0)
    ]
    if not recent_meshes:
        return None
    newest = max(recent_meshes, key=lambda x: x["mtime"])
    batch_dir = newest["dir"]
    same_dir_meshes = [it for it in recent_meshes if it["dir"] == batch_dir]
    return {
        "dir": batch_dir,
        "folderName": batch_dir or root.name,
        "count": len(same_dir_meshes),
        "latestFile": newest["rel"],
        "ts": newest["mtime"],
    }


def _safe_project_root() -> Path | None:
    raw = str(_load_state().get("lastDir") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser().resolve()
    if not _safe_exists(p) or not p.is_dir():
        return None
    return p


def _resolve_rel_file(root: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    cand = (root / rel).resolve()
    try:
        cand.relative_to(root.resolve())
    except ValueError:
        return None
    return cand


def _list_project_files(limit: int = 240) -> Tuple[str, List[Dict[str, Any]]]:
    root = _safe_project_root()
    if root is None:
        return "", []
    items: List[Dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        rel_dir = Path(dirpath).relative_to(root)
        # Keep scanning shallow (max depth 3) for fast UI
        if len(rel_dir.parts) >= 3:
            dirnames[:] = []
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() in BINARY_EXTS:
                continue
            try:
                size = fpath.stat().st_size
            except OSError:
                continue
            if size > 512 * 1024:
                continue
            rel = str(fpath.relative_to(root))
            items.append({"rel": rel, "name": fname, "size": size})
            if len(items) >= limit:
                return root.name, items
    return root.name, items


def _parse_project_dirs() -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    if not _safe_exists(PROJECTS_FILE):
        return mapping
    for line in _safe_read(PROJECTS_FILE).splitlines():
        m = re.match(r"^\|\s*\*\*([^*]+)\*\*\s*\|\s*`?([^`|]+)`?\s*\|", line.strip())
        if not m:
            continue
        proj_name = m.group(1).strip()
        raw_path = m.group(2).strip()
        if not raw_path or raw_path == "—":
            continue
        expanded = str(Path(raw_path).expanduser())
        if _safe_exists(Path(expanded)):
            nid = f"proj:{_sha256_text(proj_name)[:8]}"
            mapping[nid] = str(Path(expanded).resolve())
    return mapping

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
WATCH_INTERVAL_SEC = 1.2


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _safe_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _frontmatter_field(text: str, field: str) -> str:
    if not text.startswith("---"):
        return ""
    parts = text.split("---", 2)
    if len(parts) < 3:
        return ""
    fm = parts[1]
    match = re.search(rf"^{field}:\s*(.+)$", fm, flags=re.MULTILINE)
    if not match:
        return ""
    val = match.group(1).strip()
    if val in (">-", "|", ">", "|-"):
        lines: List[str] = []
        started = False
        for line in fm.splitlines():
            if line.startswith(f"{field}:"):
                started = True
                continue
            if started:
                if line.startswith("  ") or line.startswith("\t"):
                    lines.append(line.strip())
                else:
                    break
        return " ".join(lines).strip()
    return val.strip('"\'')


def _sanitize_text(text: str) -> str:
    # Redact local home/user paths and raw file:// links so nothing messy or sensitive leaks.
    cleaned = re.sub(r"\[([^\]]+)\]\(file://[^)]+\)", r"\1", text)
    cleaned = re.sub(r"file:///[^\s)]+", lambda m: Path(m.group(0).replace("file://", "")).name or "dosya", cleaned)
    home = str(Path.home())
    cleaned = cleaned.replace(home, "~")
    return re.sub(r"/Users/[^/\s\"']+", "/Users/…", cleaned)


def _snippet(text: str, limit: int = 700) -> str:
    cleaned = _sanitize_text(text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "\n..."


def build_graph() -> Dict[str, Any]:
    """Scan live Antigravity config files and construct a connected node graph."""
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    def add_node(
        node_id: str,
        label: str,
        kind: str,
        summary: str = "",
        details: str = "",
        path: str = "",
        priority: float = 1.0,
        status: str = "active",
        digest_source: str = "",
    ) -> None:
        if node_id in seen_ids:
            return
        seen_ids.add(node_id)
        nodes.append(
            {
                "id": node_id,
                "label": label,
                "kind": kind,
                "summary": _sanitize_text(summary),
                "details": _snippet(details, 1400),
                "priority": priority,
                "status": status,
                "hash": _sha256_text(digest_source or f"{label}|{summary}|{details}|{status}"),
            }
        )

    def add_edge(src: str, dst: str, label: str = "", weight: float = 1.0) -> None:
        if src in seen_ids and dst in seen_ids and src != dst:
            edges.append({"source": src, "target": dst, "label": label, "weight": weight})

    # Core identity nodes
    add_node(
        "user:toyguc",
        "Toyguç",
        "user",
        "Robotik & Bilgisayar Bilimleri",
        "Ana kullanıcı profili. Resmi işi bozmayan ama samimi dil, hızlı/net özetler ve öğretici notlar tercih ediliyor.",
        str(MEMORY_DIR / "profile.md"),
        priority=2.4,
    )
    add_node(
        "core:jarvis",
        "Jarvis",
        "core",
        "Merkezi Asistan Çekirdeği",
        "Antigravity üzerinde kurallar, beceriler, kalıcı hafıza ve proje görevlerini birbirine bağlayan merkez düğüm.",
        str(GEMINI_MD),
        priority=2.7,
    )
    add_edge("user:toyguc", "core:jarvis", "komut & onay", 2.0)

    # Global GEMINI.md rules
    if _safe_exists(GEMINI_MD):
        gemini_text = _safe_read(GEMINI_MD)
        add_node(
            "rule:gemini",
            "GEMINI.md",
            "rule",
            "Global Kişilik ve Güvenlik Kuralları",
            gemini_text,
            str(GEMINI_MD),
            priority=1.8,
            digest_source=gemini_text,
        )
        add_edge("core:jarvis", "rule:gemini", "kurallar", 1.7)
        for match in re.finditer(r"^##\s+(.+)$", gemini_text, flags=re.MULTILINE):
            heading = match.group(1).strip()
            hid = f"rule:sec:{_sha256_text(heading)[:8]}"
            add_node(
                hid,
                heading,
                "rule",
                "GEMINI.md bölümü",
                heading,
                str(GEMINI_MD),
                priority=0.85,
            )
            add_edge("rule:gemini", hid, "", 0.8)

    # Skills
    if _safe_exists(SKILLS_DIR):
        for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md")):
            skill_name = skill_md.parent.name
            text = _safe_read(skill_md)
            desc = _frontmatter_field(text, "description") or "Yerel Antigravity skill modülü."
            nid = f"skill:{skill_name}"
            add_node(
                nid,
                skill_name,
                "skill",
                desc[:180],
                text,
                str(skill_md),
                priority=1.35,
                digest_source=text,
            )
            add_edge("core:jarvis", nid, "beceri", 1.2)
            if "cad" in skill_name:
                add_edge("user:toyguc", nid, "tasarım", 0.9)

    # Memory markdown files
    if _safe_exists(MEMORY_DIR):
        for md_file in sorted(MEMORY_DIR.glob("*.md")):
            text = _safe_read(md_file)
            nid = f"mem:{md_file.stem}"
            label = md_file.name
            add_node(
                nid,
                label,
                "memory",
                f"Hafıza dosyası ({len(text.splitlines())} satır)",
                text,
                str(md_file),
                priority=1.45,
                digest_source=text,
            )
            add_edge("skill:jarvis-hafiza" if "skill:jarvis-hafiza" in seen_ids else "core:jarvis", nid, "hafıza", 1.2)
            if md_file.stem == "profile":
                add_edge("user:toyguc", nid, "profil", 1.3)
            if md_file.stem == "todo-state":
                add_edge("core:jarvis", nid, "oturum özeti", 1.4)
                if "skill:jarvis-oturum" in seen_ids:
                    add_edge("skill:jarvis-oturum", nid, "oku / yaz", 1.4)

    # Parse project directory links server-side (never exposed in JSON)
    global PROJECT_DIRS
    PROJECT_DIRS = _parse_project_dirs()

    # Parse todo-state.md into live Project & Task nodes
    if _safe_exists(TODO_FILE):
        todo_text = _safe_read(TODO_FILE)
        current_project_id = ""
        current_status = ""
        for line in todo_text.splitlines():
            proj_match = re.match(r"^###\s+(.+)$", line.strip())
            if proj_match:
                proj_name = proj_match.group(1).strip()
                current_project_id = f"proj:{_sha256_text(proj_name)[:8]}"
                current_status = ""
                add_node(
                    current_project_id,
                    proj_name,
                    "project",
                    "Aktif proje (todo-state.md)",
                    line,
                    str(TODO_FILE),
                    priority=1.75,
                    digest_source=proj_name,
                )
                if current_project_id in PROJECT_DIRS:
                    nodes[-1]["hasDir"] = True
                add_edge("core:jarvis", current_project_id, "takip", 1.3)
                add_edge("mem:todo-state", current_project_id, "kayıt", 1.1)
                if "mem:projects" in seen_ids:
                    add_edge("mem:projects", current_project_id, "indeks", 0.9)
                continue

            if current_project_id and line.strip().startswith("- **Son durum:**"):
                current_status = line.split(":**", 1)[-1].strip()
                for n in nodes:
                    if n["id"] == current_project_id:
                        n["summary"] = current_status
                        n["details"] = current_status
                        n["hash"] = _sha256_text(f"{n['label']}|{current_status}")
                        break
                continue

            task_match = re.match(r"^-\s+\[([ xX])\]\s+(.+)$", line.strip())
            if task_match and current_project_id:
                done = task_match.group(1).lower() == "x"
                task_label = task_match.group(2).strip()
                tid = f"task:{_sha256_text(current_project_id + task_label)[:10]}"
                short = task_label if len(task_label) <= 44 else task_label[:41] + "..."
                add_node(
                    tid,
                    short,
                    "task_done" if done else "task",
                    "Tamamlandı" if done else "Yapılacak görev",
                    task_label,
                    str(TODO_FILE),
                    priority=0.95 if not done else 0.72,
                    status="done" if done else "open",
                    digest_source=f"{done}|{task_label}",
                )
                add_edge(current_project_id, tid, "görev", 0.9)

    # Dynamically sync .git repositories inside the currently selected directory
    active_root = str(_load_state().get("lastDir") or "")
    existing_labels = {n["label"].lower(): n["id"] for n in nodes if n["kind"] == "project"}
    for repo_name, repo_path, branch in _scan_git_projects(active_root):
        lower = repo_name.lower()
        branch_note = f"Git deposu · dal: {branch}" if branch else "Git deposu"
        if lower in existing_labels:
            pid = existing_labels[lower]
            PROJECT_DIRS[pid] = str(repo_path)
            for n in nodes:
                if n["id"] == pid:
                    n["hasDir"] = True
                    if branch and branch not in n.get("summary", ""):
                        n["summary"] = f"{n['summary']} · {branch_note}".strip(" ·")
                    break
            continue
        pid = f"proj:{_sha256_text(repo_name)[:8]}"
        PROJECT_DIRS[pid] = str(repo_path)
        add_node(
            pid,
            repo_name,
            "project",
            branch_note,
            f"Otomatik algılanan Git projesi ({branch_note}).\nAktif proje yapmak için 'Aktif Proje Yap' butonunu kullan.",
            "",
            priority=1.65,
            digest_source=f"git|{repo_name}|{branch}",
        )
        nodes[-1]["hasDir"] = True
        add_edge("core:jarvis", pid, "git proje", 1.2)
        if "mem:projects" in seen_ids:
            add_edge("mem:projects", pid, "repo", 0.9)

    # Remove stale project nodes from previous state if their directory was deleted/moved
    # (todo-state.md projects remain unless removed from todo-state.md)

    # Local system scripts (MCP & safety hook)
    if _safe_exists(SISTEM_DIR):
        for script_path in sorted(list((SISTEM_DIR / "scripts").glob("*.py"))):
            nid = f"sys:{script_path.stem}"
            text = _safe_read(script_path)
            add_node(
                nid,
                script_path.name,
                "system",
                f"Yerel köprü/kanca ({len(text.splitlines())} satır)",
                text[:900],
                str(script_path),
                priority=1.1,
                digest_source=text,
            )
            add_edge("skill:jarvis-sistem" if "skill:jarvis-sistem" in seen_ids else "core:jarvis", nid, "script", 1.0)

    # Cross-links reflecting high-level relationships
    if "skill:gunluk-brifing" in seen_ids and "mem:projects" in seen_ids:
        add_edge("skill:gunluk-brifing", "mem:projects", "tarama", 0.9)
    if "skill:proje-gelistir" in seen_ids and "skill:ogretici-inceleme" in seen_ids:
        add_edge("skill:proje-gelistir", "skill:ogretici-inceleme", "öğretici not", 0.8)

    open_tasks = sum(1 for n in nodes if n["kind"] == "task")
    done_tasks = sum(1 for n in nodes if n["kind"] == "task_done")
    projects = sum(1 for n in nodes if n["kind"] == "project")
    skills = sum(1 for n in nodes if n["kind"] == "skill")

    return {
        "timestamp": time.time(),
        "stats": {
            "nodes": len(nodes),
            "edges": len(edges),
            "projects": projects,
            "skills": skills,
            "openTasks": open_tasks,
            "doneTasks": done_tasks,
        },
        "nodes": nodes,
        "edges": edges,
    }


class BrainHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: List[queue.Queue[str]] = []
        self.graph: Dict[str, Any] = build_graph()
        self._node_hashes: Dict[str, str] = {
            n["id"]: n["hash"] for n in self.graph["nodes"]
        }

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=256)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def broadcast(self, event_name: str, payload: Dict[str, Any]) -> None:
        msg = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._lock:
            for q in list(self._clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(msg)
                    except queue.Empty:
                        pass
                    except queue.Full:
                        pass

    def poll_once(self) -> None:
        new_graph = build_graph()
        new_hashes = {n["id"]: n["hash"] for n in new_graph["nodes"]}
        added = [nid for nid in new_hashes if nid not in self._node_hashes]
        removed = [nid for nid in self._node_hashes if nid not in new_hashes]
        updated = [
            nid
            for nid, h in new_hashes.items()
            if nid in self._node_hashes and self._node_hashes[nid] != h
        ]
        if added or removed or updated:
            self.graph = new_graph
            self._node_hashes = new_hashes
            self.broadcast(
                "update",
                {
                    "graph": new_graph,
                    "addedIds": added,
                    "updatedIds": updated,
                    "removedIds": removed,
                },
            )


HUB: BrainHub | None = None
HUB_LOCK = threading.Lock()


class AgentRunner:
    """Persistent single-session agy ACP stdio client with streaming & permission prompts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self.state: str = "idle"
        self.folder_name: str = ""
        self.mode: str = "plan"
        self.exit_code: int | None = None
        self.response_text: str = ""
        self.turns: List[Dict[str, str]] = []
        self.turn_count: int = 0
        self.history_id: str = ""
        self.ai_events: List[Dict[str, Any]] = []
        self.logs: List[str] = []
        self._pending_perm: Dict[str, Any] | None = None
        self._session_id: str = ""
        self._session_model: str = ""
        self._session_dir: str = ""
        self._active_prompt_id: int | None = None
        self._queued_prompt: str | None = None
        self._turn_started_at: float = 0.0
        self._last_model_batch: Dict[str, Any] | None = None
        self._msg_seq: int = 10
        self._stdin_lock = threading.Lock()

    def _next_id(self) -> int:
        with self._lock:
            self._msg_seq += 1
            return self._msg_seq

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "folderName": self.folder_name,
                "mode": self.mode,
                "exitCode": self.exit_code,
                "agyInstalled": _safe_exists(AGY_BIN),
                "hasSession": bool(self._session_id and self._proc is not None and self._proc.poll() is None),
                "turnCount": self.turn_count,
                "turns": list(self.turns[-40:]),
                "responseText": self.response_text,
                "pendingPermission": self._pending_perm,
                "aiEvents": list(self.ai_events[-8:]),
                "lastModelBatch": self._last_model_batch,
                "logs": list(self.logs[-120:]),
            }

    def _record_ai_file_event(self, payload: Dict[str, Any]) -> None:
        """Extract live file write/edit/diff info from ACP tool_call payloads."""
        raw_input = payload.get("rawInput") or {}
        if not isinstance(raw_input, dict):
            return
        raw_path = str(raw_input.get("Path") or raw_input.get("path") or "").strip()
        if not raw_path:
            return
        file_name = Path(raw_path).name or "dosya"
        lines: List[Dict[str, Any]] = []
        action = "read"

        if "Content" in raw_input and raw_input.get("Content") is not None:
            action = "write"
            for i, txt in enumerate(str(raw_input["Content"]).splitlines()[:300], start=1):
                lines.append({"type": "add", "num": i, "text": _sanitize_text(txt)})
        elif "Edits" in raw_input and isinstance(raw_input.get("Edits"), list):
            action = "edit"
            for ed in raw_input["Edits"][:20]:
                if not isinstance(ed, dict):
                    continue
                for txt in str(ed.get("Target") or "").splitlines()[:80]:
                    lines.append({"type": "del", "num": "", "text": _sanitize_text(txt)})
                for txt in str(ed.get("Replacement") or "").splitlines()[:80]:
                    lines.append({"type": "add", "num": "", "text": _sanitize_text(txt)})
        elif "Replacement" in raw_input or "Target" in raw_input:
            action = "edit"
            for txt in str(raw_input.get("Target") or "").splitlines()[:100]:
                lines.append({"type": "del", "num": "", "text": _sanitize_text(txt)})
            for txt in str(raw_input.get("Replacement") or "").splitlines()[:100]:
                lines.append({"type": "add", "num": "", "text": _sanitize_text(txt)})
        else:
            # Read-only view: try reading current snippet if inside workspace
            p = Path(raw_path).expanduser()
            if _safe_exists(p) and p.is_file():
                try:
                    for i, txt in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines()[:160], start=1):
                        lines.append({"type": "ctx", "num": i, "text": _sanitize_text(txt)})
                except OSError:
                    return
            else:
                return

        if not lines:
            return
        ev = {
            "id": f"ev-{int(time.time() * 1000)}",
            "action": action,
            "fileName": file_name,
            "updatedAt": time.strftime("%H:%M:%S"),
            "lines": lines[:260],
        }
        with self._lock:
            # Deduplicate consecutive identical snapshots for the same file
            self.ai_events = [x for x in self.ai_events if not (x.get("fileName") == file_name and x.get("action") == action)]
            self.ai_events.append(ev)
            if len(self.ai_events) > 8:
                self.ai_events = self.ai_events[-8:]
        _get_hub().broadcast("ai_file_event", ev)

    def _emit_status(self) -> None:
        _get_hub().broadcast("agent_status", self.status())

    def _append_log(self, line: str) -> None:
        clean = _sanitize_text(line.rstrip("\r\n"))
        with self._lock:
            self.logs.append(clean)
            if len(self.logs) > 300:
                self.logs = self.logs[-300:]
        _get_hub().broadcast("agent_log", {"line": clean})

    def _append_chunk(self, text: str) -> None:
        clean = _sanitize_text(text)
        with self._lock:
            self.response_text += clean
            if self.turns and self.turns[-1]["role"] == "assistant":
                self.turns[-1]["text"] += clean
            else:
                self.turns.append({"role": "assistant", "text": clean})
        _get_hub().broadcast("agent_chunk", {"text": clean})

    def _send_rpc(self, proc: subprocess.Popen[str], obj: Dict[str, Any]) -> None:
        with self._stdin_lock:
            if proc.stdin is not None and proc.poll() is None:
                proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()

    def _validate_target_dir(self, raw_dir: str) -> Tuple[Path | None, str]:
        if not raw_dir.strip():
            return None, "Önce bir hedef proje klasörü seç."
        target = Path(raw_dir).expanduser().resolve()
        s = str(target)
        if s in FORBIDDEN_ROOTS or any(s == f or s.startswith(f + "/") for f in FORBIDDEN_ROOTS if f != "/"):
            return None, "Sistem dizinlerinde çalıştırılamaz. Daha güvenli bir proje klasörü seç."
        home = Path.home().resolve()
        if not target.exists():
            allowed_parents = [
                home / "Documents",
                home / "Desktop",
                home / "Projects",
                home / "Developer",
            ]
            if any(str(target).startswith(str(p.resolve()) + "/") for p in allowed_parents):
                target.mkdir(parents=True, exist_ok=True)
            else:
                return None, "Seçilen klasör mevcut değil."
        if not target.is_dir():
            return None, "Hedef yol bir klasör olmalı."
        return target, ""

    def _detach_proc_locked(self) -> subprocess.Popen[str] | None:
        proc = self._proc
        self._proc = None
        self._session_id = ""
        self._session_dir = ""
        self._session_model = ""
        self._active_prompt_id = None
        self._queued_prompt = None
        self._pending_perm = None
        return proc

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def _stderr_drain_loop(self, proc: subprocess.Popen[str]) -> None:
        if proc.stderr is None:
            return
        try:
            for raw_line in proc.stderr:
                line = raw_line.strip()
                if not line:
                    continue
                if len(line) > 240:
                    line = line[:240] + "…"
                if any(k in line.lower() for k in ("error", "fatal", "panic", "failed", "unauthorized")):
                    self._append_log(f"[stderr] {_sanitize_text(line)}")
        except Exception:
            pass

    def _persist_current_turn(self) -> None:
        with self._lock:
            cid = self.history_id
            folder = self.folder_name
            turns_copy = list(self.turns)
        if cid and turns_copy:
            _upsert_jarvis_history(cid, folder, turns_copy)

    def reset_session(self) -> Tuple[bool, str]:
        self._persist_current_turn()
        with self._lock:
            old_proc = self._detach_proc_locked()
            self.state = "idle"
            self.exit_code = None
            self.response_text = ""
            self.turns = []
            self.turn_count = 0
            self.history_id = ""
            self.logs = []
        self._terminate_proc(old_proc)
        _get_hub().broadcast("permission_resolved", {"id": None})
        self._emit_status()
        return True, "Yeni oturum başlatıldı."

    def load_history_session(self, entry: Dict[str, Any]) -> Tuple[bool, str]:
        with self._lock:
            old_proc = self._detach_proc_locked()
            self.state = "idle"
            self.exit_code = None
            self.history_id = str(entry.get("id") or "")
            self.folder_name = str(entry.get("folderName") or "")
            self.turns = list(entry.get("turns") or [])
            self.turn_count = int(entry.get("turnCount") or sum(1 for t in self.turns if t.get("role") == "user"))
            last_asst = next((t.get("text", "") for t in reversed(self.turns) if t.get("role") == "assistant"), "")
            self.response_text = last_asst
            self.logs = [f"[arşiv] kayıtlı oturum yüklendi ({self.turn_count} mesaj)"]
        self._terminate_proc(old_proc)
        _get_hub().broadcast("permission_resolved", {"id": None})
        self._emit_status()
        return True, "Yüklendi"

    @staticmethod
    def _pick_auto_allow_option(options: List[Dict[str, str]]) -> str:
        for preferred in ("allow_always", "allow_once"):
            for opt in options:
                if str(opt.get("kind") or "").lower() == preferred:
                    return str(opt["optionId"])
        for opt in options:
            kind = str(opt.get("kind") or "").lower()
            name = str(opt.get("name") or "").lower()
            if "allow" in kind or ("reject" not in kind and "deny" not in name and "reject" not in name):
                return str(opt["optionId"])
        return "allow_once"

    def set_mode(self, mode: str) -> None:
        clean_mode = mode if mode in ("plan", "sandbox", "auto") else "plan"
        pending_to_approve: Tuple[str, str, str] | None = None
        with self._lock:
            self.mode = clean_mode
            if clean_mode == "auto" and self._pending_perm is not None:
                opts = self._pending_perm.get("options") or []
                chosen = self._pick_auto_allow_option(opts)
                pending_to_approve = (
                    str(self._pending_perm.get("id") or ""),
                    chosen,
                    str(self._pending_perm.get("title") or "İzin"),
                )
        if pending_to_approve and pending_to_approve[0]:
            ok, _ = self.resolve_permission(pending_to_approve[0], pending_to_approve[1])
            if ok:
                self._append_log(f"[oto-onay] {pending_to_approve[2]}")
        self._emit_status()

    def resolve_permission(self, request_id: Any, option_id: str | None) -> Tuple[bool, str]:
        with self._lock:
            proc = self._proc
            pending = self._pending_perm
            if proc is None or pending is None or str(pending.get("id")) != str(request_id):
                return False, "Bekleyen eşleşen izin isteği yok."
            rpc_id = pending.get("rpcId")
            self._pending_perm = None

        if option_id:
            outcome: Dict[str, Any] = {"outcome": "selected", "optionId": option_id}
        else:
            outcome = {"outcome": "cancelled"}

        try:
            self._send_rpc(proc, {"jsonrpc": "2.0", "id": rpc_id, "result": {"outcome": outcome}})
        except Exception as exc:
            return False, str(exc)

        _get_hub().broadcast("permission_resolved", {"id": request_id})
        self._emit_status()
        return True, "Yanıtlandı"

    def _dispatch_prompt(self, proc: subprocess.Popen[str], session_id: str, prompt_text: str, selected_model: str) -> None:
        with self._lock:
            needs_model = bool(selected_model and selected_model != self._session_model)
        if needs_model:
            self._send_rpc(proc, {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "session/set_model",
                "params": {"sessionId": session_id, "modelId": selected_model},
            })
            with self._lock:
                self._session_model = selected_model
        pid = self._next_id()
        with self._lock:
            self._active_prompt_id = pid
        self._send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": pid,
            "method": "session/prompt",
            "params": {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": prompt_text}],
            },
        })

    def _reader_loop(self, proc: subprocess.Popen[str], target: Path, selected_model: str) -> None:
        try:
            if proc.stdout is None:
                return
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue

                msg_id = msg.get("id")
                method = msg.get("method")

                # 1. Initialize response -> create single persistent session
                if msg_id == 1:
                    if "error" in msg:
                        err_msg = str((msg.get("error") or {}).get("message") or "ACP init error")
                        self._append_log(f"[hata] {err_msg}")
                        with self._lock:
                            if self._proc is proc and self.state == "running":
                                self.state = "error"
                                self.exit_code = 1
                                self._queued_prompt = None
                        self._emit_status()
                        continue
                    if "result" in msg:
                        self._send_rpc(proc, {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "session/new",
                            "params": {"cwd": str(target), "mcpServers": []},
                        })
                        continue

                # 2. session/new response -> dispatch queued first prompt
                if msg_id == 2:
                    if "error" in msg:
                        err_msg = str((msg.get("error") or {}).get("message") or "session/new error")
                        self._append_log(f"[hata] {err_msg}")
                        with self._lock:
                            if self._proc is proc and self.state == "running":
                                self.state = "error"
                                self.exit_code = 1
                                self._queued_prompt = None
                        self._emit_status()
                        continue
                    if "result" in msg:
                        sid = str(msg["result"].get("sessionId") or "")
                        with self._lock:
                            self._session_id = sid
                            self._session_dir = str(target)
                            queued = self._queued_prompt
                            self._queued_prompt = None
                        if sid and queued:
                            self._dispatch_prompt(proc, sid, queued, selected_model)
                        elif not sid:
                            with self._lock:
                                if self._proc is proc and self.state == "running":
                                    self.state = "error"
                                    self.exit_code = 1
                            self._emit_status()
                        continue

                # 3. Current turn finished — KEEP process & sessionId ALIVE!
                with self._lock:
                    active_pid = self._active_prompt_id
                if active_pid is not None and msg_id == active_pid:
                    if "error" in msg:
                        self._append_log(f"[hata] {msg['error'].get('message', 'ACP error')}")
                        with self._lock:
                            if self.state == "running":
                                self.state = "error"
                            self.exit_code = 1
                            self._active_prompt_id = None
                            self._pending_perm = None
                    else:
                        with self._lock:
                            if self.state == "running":
                                self.state = "done"
                            self.exit_code = 0
                            self._active_prompt_id = None
                            self._pending_perm = None
                            s_dir = self._session_dir
                            t_start = self._turn_started_at
                        batch = _find_recent_model_batch(s_dir, t_start)
                        if batch:
                            with self._lock:
                                self._last_model_batch = batch
                            self._append_log(f"[model] {batch['folderName']} — {batch['count']} yeni 3D çıktı algılandı.")
                    self._emit_status()
                    self._persist_current_turn()
                    continue

                # 4. Streaming updates
                if method == "session/update":
                    st_cfg = _load_state().get("settings") or {}
                    log_level = str(st_cfg.get("logLevel") or "standard")
                    params = msg.get("params") or {}
                    update = params.get("update") or {}
                    utype = update.get("sessionUpdate") or ""
                    if utype == "agent_message_chunk":
                        content = update.get("content") or {}
                        if content.get("type") == "text":
                            self._append_chunk(str(content.get("text") or ""))
                    elif utype == "tool_call":
                        title = str(update.get("title") or update.get("kind") or "tool")
                        if log_level != "compact":
                            self._append_log(f"[araç] {_sanitize_text(title)}")
                        self._record_ai_file_event(update)
                    elif utype == "tool_call_update":
                        self._record_ai_file_event(update)
                        if log_level == "verbose":
                            st_label = str(update.get("status") or "")
                            if st_label:
                                self._append_log(f"[durum] {st_label}")
                    continue

                # 5. Interactive permission prompt -> forward straight to UI
                if method == "session/request_permission" and msg_id is not None:
                    params = msg.get("params") or {}
                    tool_call = params.get("toolCall") or {}
                    self._record_ai_file_event(tool_call)
                    title = _sanitize_text(str(tool_call.get("title") or "İzin gerekli"))
                    raw_input = tool_call.get("rawInput") or {}
                    detail = ""
                    if isinstance(raw_input, dict):
                        detail = str(
                            raw_input.get("CommandLine")
                            or raw_input.get("Path")
                            or raw_input.get("command")
                            or ""
                        )
                    options = []
                    for opt in params.get("options") or []:
                        if isinstance(opt, dict) and opt.get("optionId"):
                            options.append({
                                "optionId": str(opt["optionId"]),
                                "name": str(opt.get("name") or opt["optionId"]),
                                "kind": str(opt.get("kind") or ""),
                            })
                    with self._lock:
                        auto_approve = self.mode == "auto"
                    if auto_approve:
                        chosen_id = self._pick_auto_allow_option(options)
                        try:
                            self._send_rpc(proc, {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {"outcome": {"outcome": "selected", "optionId": chosen_id}},
                            })
                            log_msg = f"[oto-onay] {title}"
                            if detail:
                                log_msg += f" · {_sanitize_text(detail)}"
                            self._append_log(log_msg)
                            _get_hub().broadcast("permission_resolved", {"id": msg_id, "auto": True})
                        except Exception as exc:
                            self._append_log(f"[oto-onay hata] {exc}")
                        continue
                    req_uid = f"perm-{int(time.time() * 1000)}-{msg_id}"
                    perm_obj = {
                        "id": req_uid,
                        "rpcId": msg_id,
                        "title": title,
                        "detail": _sanitize_text(detail),
                        "options": options,
                    }
                    with self._lock:
                        self._pending_perm = perm_obj
                    _get_hub().broadcast("permission_request", perm_obj)
                    self._emit_status()
                    self._persist_current_turn()
                    continue
        except Exception as exc:
            self._append_log(f"[hata] {exc}")
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._session_id = ""
                    self._session_dir = ""
                    self._session_model = ""
                    self._active_prompt_id = None
                    self._queued_prompt = None
                    self._pending_perm = None
                    if self.state == "running":
                        self.state = "error"
            self._emit_status()

    def start(self, prompt: str, raw_dir: str, mode: str) -> Tuple[bool, str, int]:
        prompt = prompt.strip()
        if not prompt:
            return False, "Komut metni boş olamaz.", 400
        if not _safe_exists(AGY_BIN):
            return False, "Antigravity CLI (agy) bulunamadı (~/.local/bin/agy).", 404

        if not raw_dir.strip():
            raw_dir = str(_load_state().get("lastDir") or "")

        target, err = self._validate_target_dir(raw_dir)
        if target is None:
            return False, err, 400

        clean_mode = mode if mode in ("plan", "sandbox", "auto") else "plan"
        st = _record_dir(str(target))
        st["lastMode"] = clean_mode
        _save_state(st)

        saved_settings = st.get("settings") if isinstance(st.get("settings"), dict) else {}
        selected_model = str(saved_settings.get("model") or "").strip()

        scoped_prompt = (
            f"{prompt}\n\n"
            f"[Çıktı kuralı: Ürettiğin tüm dosya ve 3D/CAD çıktılarını yalnızca aktif çalışma klasörünün ({target}) içine kaydet; "
            "açıkça istenmedikçe Masaüstü veya başka bir klasöre kopya oluşturma.]\n"
            "[Yanıt notu: Sadece sorulan bağlama odaklan, kısa ve net cevap ver. "
            "Gereksiz /plan yönergeleri, sonraki adım dökümleri veya file:// / /Users/... tam dosya yolları yazma; yalnızca dosya adını yaz.]"
        )

        with self._lock:
            if self.state == "running":
                return False, "Zaten çalışan bir komut var; önce durdur.", 409
            self.state = "running"
            self.folder_name = target.name
            self.mode = clean_mode
            self.exit_code = None
            self.response_text = ""
            self._pending_perm = None
            self.turn_count += 1
            self._turn_started_at = time.time()
            if not self.history_id:
                self.history_id = f"jb-{int(time.time() * 1000)}"
            self.turns.append({"role": "user", "text": _sanitize_text(prompt)})
            self.turns.append({"role": "assistant", "text": ""})
            reuse_proc = (
                self._proc
                if (
                    self._proc is not None
                    and self._proc.poll() is None
                    and self._session_id
                    and self._session_dir == str(target)
                )
                else None
            )
            reuse_sid = self._session_id if reuse_proc is not None else ""
            stale_proc = None
            if not reuse_proc:
                if self._proc is not None:
                    stale_proc = self._detach_proc_locked()
                self.logs = [f"[jarvis] yeni oturum açılıyor · {target.name}"]
                self._queued_prompt = scoped_prompt
            else:
                self.logs.append(f"[jarvis] oturum devam ediyor (#{self.turn_count})")

        self._terminate_proc(stale_proc)
        self._emit_status()

        # Reuse the SAME living ACP process & sessionId across turns (same project dir)!
        if reuse_proc is not None and reuse_sid:
            try:
                self._dispatch_prompt(reuse_proc, reuse_sid, scoped_prompt, selected_model)
                return True, "Gönderildi (aynı oturum)", 200
            except Exception as exc:
                self._append_log(f"[oturum yenileniyor] {exc}")
                with self._lock:
                    old_proc = self._detach_proc_locked()
                    self._queued_prompt = scoped_prompt
                self._terminate_proc(old_proc)

        cmd = [str(AGY_BIN), "acp", "--stdio", "--sandbox", "--add-dir", str(target)]
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(target),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            with self._lock:
                self._proc = proc
            threading.Thread(
                target=self._stderr_drain_loop,
                args=(proc,),
                daemon=True,
            ).start()
            threading.Thread(
                target=self._reader_loop,
                args=(proc, target, selected_model),
                daemon=True,
            ).start()
            self._send_rpc(proc, {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "jarvis-brain", "version": "3.1"},
                },
            })
        except Exception as exc:
            self._append_log(f"[hata] {exc}")
            with self._lock:
                self.state = "error"
                self.exit_code = -1
            self._emit_status()
            return False, str(exc), 500

        return True, "Başlatıldı", 200

    def stop(self) -> Tuple[bool, str]:
        with self._lock:
            proc = self._proc
            session_id = self._session_id
            if proc is None or proc.poll() is not None or self.state != "running":
                return False, "Çalışan işlem yok."
            self.state = "stopped"
            self._pending_perm = None
            self._active_prompt_id = None
            self._queued_prompt = None
        if session_id:
            try:
                self._send_rpc(proc, {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": session_id},
                })
            except Exception:
                pass
        self._append_log("[jarvis] Tur durduruldu (oturum belleği korundu).")
        self._emit_status()
        return True, "Durduruldu"


RUNNER = AgentRunner()


def _extended_env() -> Dict[str, str]:
    env = os.environ.copy()
    home = Path.home()
    extra = [
        str(home / ".cargo" / "bin"),
        str(home / ".dotnet"),
        "/usr/local/share/dotnet",
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".sdkman" / "candidates" / "java" / "current" / "bin"),
    ]
    # Discover installed JDKs so /usr/bin/javac stub is never hit when a real JDK exists
    jvm_root = Path("/Library/Java/JavaVirtualMachines")
    if jvm_root.is_dir():
        try:
            jdks = sorted(jvm_root.iterdir(), reverse=True)
            for jdk in jdks:
                jhome = jdk / "Contents" / "Home"
                if (jhome / "bin" / "javac").is_file():
                    extra.insert(0, str(jhome / "bin"))
                    env.setdefault("JAVA_HOME", str(jhome))
                    break
        except OSError:
            pass
    hb_opt = Path("/opt/homebrew/opt")
    if hb_opt.is_dir():
        for name in ("openjdk", "openjdk@21", "openjdk@17", "dotnet"):
            for sub in ("bin", "libexec/openjdk.jdk/Contents/Home/bin"):
                cand = hb_opt / name / sub
                if cand.is_dir():
                    extra.append(str(cand))
    nvm_dir = home / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        try:
            vers = sorted((p / "bin" for p in nvm_dir.iterdir() if (p / "bin").is_dir()), reverse=True)
            extra.extend(str(v) for v in vers[:3])
        except OSError:
            pass
    cur_path = env.get("PATH", "")
    parts = [p for p in extra if Path(p).is_dir()] + ([cur_path] if cur_path else [])
    env["PATH"] = ":".join(parts)
    if Path("/usr/local/share/dotnet").is_dir():
        env.setdefault("DOTNET_ROOT", "/usr/local/share/dotnet")
    env.setdefault("DOTNET_CLI_HOME", str(home))
    env["DOTNET_NOLOGO"] = "1"
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    env.setdefault("TERM", "xterm-256color")
    env["CLICOLOR"] = "1"
    env["CLICOLOR_FORCE"] = "1"
    env["FORCE_COLOR"] = "1"
    return env


def _detect_dotnet_tfm(dotnet_bin: str, env: Dict[str, str]) -> str:
    try:
        res = subprocess.run([dotnet_bin, "--list-sdks"], env=env, capture_output=True, text=True, timeout=5)
        majors = [int(m.group(1)) for m in re.finditer(r"^(\d+)\.\d+\.\d+", res.stdout or "", re.M)]
        if majors:
            return f"net{max(majors)}.0"
    except Exception:
        pass
    return "net8.0"


def _find_bin(name: str, env: Dict[str, str]) -> str | None:
    import shutil
    return shutil.which(name, path=env.get("PATH", ""))


def _discover_python_interpreters(root: Path | None = None) -> List[Dict[str, str]]:
    """Discover virtualenvs (project & parent), conda, pyenv, Homebrew, and system Python."""
    home = Path.home()
    candidates: List[Tuple[str, Path, str]] = []

    def add_venv_dir(base: Path, tag: str) -> None:
        for vname in (".venv", "venv", ".env", "env"):
            for bname in ("python3", "python"):
                p = base / vname / "bin" / bname
                if p.is_file() and os.access(p, os.X_OK):
                    candidates.append((f"{tag} ({vname})", p, "venv"))
                    break

    if root is not None and root.is_dir():
        add_venv_dir(root, root.name)
        parent = root.parent
        if parent != root and parent.is_dir():
            add_venv_dir(parent, parent.name)
            gparent = parent.parent
            if gparent != parent and gparent.is_dir() and str(gparent).startswith(str(home)):
                add_venv_dir(gparent, gparent.name)

    conda_roots = [
        (f"Conda base ({cname})", home / cname)
        for cname in ("miniconda3", "anaconda3", "miniforge3", "mambaforge")
    ] + [
        ("Miniforge (Homebrew)", Path("/opt/homebrew/Caskroom/miniforge/base")),
        ("Miniconda (Homebrew)", Path("/opt/homebrew/Caskroom/miniconda/base")),
        ("Miniforge (Intel)", Path("/usr/local/Caskroom/miniforge/base")),
        ("Miniconda (Intel)", Path("/usr/local/Caskroom/miniconda/base")),
    ]
    for clabel, cbase in conda_roots:
        if cbase.is_dir():
            py = cbase / "bin" / "python"
            if py.is_file():
                candidates.append((clabel, py, "conda"))
            envs_dir = cbase / "envs"
            if envs_dir.is_dir():
                try:
                    for env_d in sorted(envs_dir.iterdir()):
                        epy = env_d / "bin" / "python"
                        if epy.is_file():
                            candidates.append((f"Conda: {env_d.name}", epy, "conda"))
                except OSError:
                    pass

    pyenv_shim = home / ".pyenv" / "shims" / "python"
    if pyenv_shim.is_file():
        candidates.append(("pyenv shim", pyenv_shim, "pyenv"))

    for label, raw_p, kind in [
        ("Homebrew Python 3", Path("/opt/homebrew/bin/python3"), "homebrew"),
        ("Local Python 3", Path("/usr/local/bin/python3"), "system"),
        ("macOS System Python 3", Path("/usr/bin/python3"), "system"),
    ]:
        if raw_p.is_file() and os.access(raw_p, os.X_OK):
            candidates.append((label, raw_p, kind))

    seen: set[str] = set()
    out: List[Dict[str, str]] = []
    for label, p, kind in candidates:
        p_str = str(p)
        if p_str in seen:
            continue
        seen.add(p_str)
        out.append({"path": p_str, "label": label, "kind": kind})
    return out


def _rel_to_python_module(root: Path, rel: str) -> str:
    clean = rel.strip().strip("/")
    if clean.endswith("/__main__.py"):
        clean = clean[: -len("/__main__.py")]
    elif clean.endswith("/__init__.py"):
        clean = clean[: -len("/__init__.py")]
    elif clean.endswith(".py"):
        clean = clean[:-3]
    return clean.replace("/", ".")


def _is_valid_python_bin(raw_path: str) -> bool:
    if not raw_path:
        return False
    p = Path(raw_path).expanduser()
    return p.is_file() and os.access(p, os.X_OK) and "python" in p.name.lower()


def _inject_python_qt_env(py_bin: Path, env: Dict[str, str]) -> None:
    """Ensure PyQt6/PySide6/PyQt5 cocoa plugins are found when spawned from a macOS .app bundle."""
    venv_root = py_bin.parent.parent if py_bin.parent.name == "bin" else None
    if venv_root is None or not (venv_root / "lib").is_dir():
        return
    for sp in (venv_root / "lib").glob("python*/site-packages"):
        for sub in ("PyQt6/Qt6/plugins", "PySide6/Qt/plugins", "PyQt5/Qt5/plugins"):
            pdir = sp / sub
            if (pdir / "platforms").is_dir():
                env.setdefault("QT_PLUGIN_PATH", str(pdir))
                env.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", str(pdir / "platforms"))
                return


def _find_upwards(start_dir: Path, stop_dir: Path, predicate) -> Path | None:
    cur = start_dir.resolve()
    stop = stop_dir.resolve()
    while True:
        found = predicate(cur)
        if found is not None:
            return found
        if cur == stop or cur.parent == cur:
            return None
        cur = cur.parent


class CodeRunner:
    """Safe, interactive multi-language code runner for Korteks Code Editor."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._tmp_dir: str = ""
        self.state: str = "idle"  # idle | running | done | error | stopped
        self.lang: str = ""
        self.file_rel: str = ""
        self.command_label: str = ""
        self.exit_code: int | None = None
        self.duration_ms: int = 0
        self.output: List[str] = []
        self._started_at: float = 0.0
        self._run_seq: int = 0

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "runId": self._run_seq,
                "state": self.state,
                "lang": self.lang,
                "file": self.file_rel,
                "command": self.command_label,
                "exitCode": self.exit_code,
                "durationMs": self.duration_ms,
                "output": "".join(self.output[-800:]),
            }

    def _append(self, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            self.output.append(chunk)
            if len(self.output) > 1200:
                self.output = self.output[-900:]

    def _cleanup_tmp(self) -> None:
        import shutil
        tmp = ""
        with self._lock:
            tmp = self._tmp_dir
            self._tmp_dir = ""
        if tmp and Path(tmp).exists():
            try:
                shutil.rmtree(tmp, ignore_errors=True)
            except OSError:
                pass

    def stop(self) -> Tuple[bool, str]:
        proc = None
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return False, "Çalışan kod yok."
            self.state = "stopped"
        try:
            proc.terminate()
            try:
                proc.wait(timeout=1.2)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            pass
        self._append("\n[Korteks] Çalıştırma durduruldu.\n")
        self._cleanup_tmp()
        return True, "Durduruldu"

    def send_stdin(self, text: str) -> Tuple[bool, str]:
        with self._lock:
            proc = self._proc
            running = self.state == "running" and proc is not None and proc.poll() is None and proc.stdin is not None
        if not running or proc is None or proc.stdin is None:
            return False, "Çalışan bir program yok."
        try:
            line = text if text.endswith("\n") else (text + "\n")
            proc.stdin.write(line)
            proc.stdin.flush()
            self._append(f"> {line}")
            return True, "Gönderildi"
        except Exception as exc:
            return False, str(exc)

    def start(
        self,
        root: Path,
        rel: str,
        stdin_text: str = "",
        python_path: str = "",
        run_mode: str = "auto",
        custom_module: str = "",
    ) -> Tuple[bool, str, int]:
        import tempfile
        root = root.resolve()
        target = _resolve_rel_file(root, rel)
        if target is None or not target.exists() or not target.is_file():
            return False, "Dosya bulunamadı.", 404

        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return False, "Önce çalışan kodu durdur.", 409

        env = _extended_env()
        ext = target.suffix.lower()
        tmp_dir = ""
        compile_cmd: List[str] | None = None
        run_cmd: List[str] | None = None
        cwd = root
        lang_label = ext.lstrip(".").upper() or "CODE"
        display_cmd = ""

        if ext == ".py":
            lang_label = "Python"
            # Detect nested project root (e.g. GitHub/boran_control_software_AIO with its own .git/requirements.txt)
            proj_root = _find_upwards(
                target.parent,
                root,
                lambda d: d if (
                    (d / ".git").exists()
                    or (d / "pyproject.toml").is_file()
                    or (d / "requirements.txt").is_file()
                    or (d / "setup.py").is_file()
                ) else None,
            ) or root
            if _is_valid_python_bin(python_path):
                py = str(Path(python_path).expanduser())
            else:
                found = _discover_python_interpreters(proj_root)
                py = found[0]["path"] if found else (_find_bin("python3", env) or sys.executable)
            # Ensure sub-project & workspace roots are importable and selected venv bin is first on PATH
            py_path = Path(py)
            py_bin_dir = str(py_path.parent)
            env["PATH"] = f"{py_bin_dir}:{env.get('PATH', '')}"
            if py_path.parent.name == "bin" and (py_path.parent.parent / "pyvenv.cfg").is_file():
                env["VIRTUAL_ENV"] = str(py_path.parent.parent)
            _inject_python_qt_env(py_path, env)
            prev_pp = env.get("PYTHONPATH", "")
            pp_parts = [str(proj_root)]
            if root != proj_root:
                pp_parts.append(str(root))
            if prev_pp:
                pp_parts.append(prev_pp)
            env["PYTHONPATH"] = ":".join(pp_parts)
            cwd = proj_root

            rel_from_proj = str(target.relative_to(proj_root)).replace("\\", "/")
            in_pkg = target.parent != proj_root and (target.parent / "__init__.py").is_file()
            use_module = (run_mode == "module") or (run_mode == "auto" and (in_pkg or target.name == "__main__.py"))
            if use_module:
                mod = custom_module.strip() or _rel_to_python_module(proj_root, rel_from_proj)
                run_cmd = [py, "-u", "-m", mod]
                display_cmd = f"$ ({proj_root.name}) {py} -u -m {mod}"
            else:
                run_cmd = [py, "-u", str(target)]
                display_cmd = f"$ ({proj_root.name}) {py} -u {rel_from_proj}"
        elif ext in (".js", ".mjs", ".cjs"):
            lang_label = "JavaScript"
            node = _find_bin("node", env)
            if not node:
                return False, "Node.js (node) bulunamadı.", 400
            cwd = root
            run_cmd = [node, str(target)]
            display_cmd = f"$ node {rel}"
        elif ext in (".cpp", ".cc", ".cxx", ".c++", ".c"):
            is_c = ext == ".c"
            lang_label = "C" if is_c else "C++"
            comp = _find_bin("clang" if is_c else "clang++", env) or _find_bin("gcc" if is_c else "g++", env)
            if not comp:
                return False, f"{lang_label} derleyicisi (clang/clang++) bulunamadı.", 400
            tmp_dir = tempfile.mkdtemp(prefix="korteks_cpp_")
            out_bin = str(Path(tmp_dir) / "app")
            cwd = root
            compile_cmd = (
                [comp, "-O0", "-g"]
                + ([] if is_c else ["-std=c++20"])
                + ["-I", str(root), "-I", str(target.parent), str(target), "-o", out_bin]
            )
            run_cmd = [out_bin]
        elif ext == ".java":
            lang_label = "Java"
            javac = _find_bin("javac", env)
            java = _find_bin("java", env)
            if not javac or not java:
                return False, "JDK (javac / java) bulunamadı.", 400
            tmp_dir = tempfile.mkdtemp(prefix="korteks_java_")
            src_txt = target.read_text(encoding="utf-8", errors="replace")
            pkg_m = re.search(r"^\s*package\s+([\w.]+)\s*;", src_txt, re.M)
            cls_m = re.search(r"\bpublic\s+class\s+([A-Za-z_]\w*)", src_txt) or re.search(r"\bclass\s+([A-Za-z_]\w*)", src_txt)
            cls_name = cls_m.group(1) if cls_m else target.stem
            fqcn = f"{pkg_m.group(1)}.{cls_name}" if pkg_m else cls_name
            src_root = target.parent
            if pkg_m:
                depth = len(pkg_m.group(1).split("."))
                cand = target.parent
                for _ in range(depth):
                    if cand.parent != cand:
                        cand = cand.parent
                src_root = cand
            cwd = root
            compile_cmd = [javac, "-sourcepath", str(src_root), "-d", tmp_dir, str(target)]
            run_cmd = [java, "-cp", tmp_dir, fqcn]
        elif ext == ".rs":
            lang_label = "Rust"
            cargo_toml = _find_upwards(target.parent, root, lambda d: (d / "Cargo.toml") if (d / "Cargo.toml").is_file() else None)
            if cargo_toml is not None:
                cargo = _find_bin("cargo", env)
                if not cargo:
                    return False, "Rust (cargo) bulunamadı. Kurulum: https://rustup.rs", 400
                cwd = cargo_toml.parent
                run_cmd = [cargo, "run", "--color=never"]
                display_cmd = "$ cargo run"
            else:
                rustc = _find_bin("rustc", env)
                if not rustc:
                    return False, "Rust (rustc) bulunamadı. Kurulum: https://rustup.rs", 400
                tmp_dir = tempfile.mkdtemp(prefix="korteks_rs_")
                out_bin = str(Path(tmp_dir) / "app")
                cwd = root
                compile_cmd = [rustc, str(target), "-o", out_bin]
                run_cmd = [out_bin]
        elif ext == ".cs":
            lang_label = "C#"
            dotnet = _find_bin("dotnet", env)
            if not dotnet:
                return False, ".NET SDK (dotnet) bulunamadı. Kurulum: https://dotnet.microsoft.com", 400
            csproj = _find_upwards(target.parent, root, lambda d: next(d.glob("*.csproj"), None))
            if csproj is not None:
                cwd = csproj.parent
                run_cmd = [dotnet, "run", "--project", str(csproj)]
                display_cmd = f"$ dotnet run --project {csproj.name}"
            else:
                tfm = _detect_dotnet_tfm(dotnet, env)
                tmp_dir = tempfile.mkdtemp(prefix="korteks_cs_")
                tmp_p = Path(tmp_dir)
                (tmp_p / "Program.cs").write_text(target.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                (tmp_p / "App.csproj").write_text(
                    f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
                    f'<TargetFramework>{tfm}</TargetFramework><ImplicitUsings>enable</ImplicitUsings>'
                    f'<Nullable>enable</Nullable></PropertyGroup></Project>',
                    encoding="utf-8",
                )
                cwd = tmp_p
                run_cmd = [dotnet, "run", "--project", str(tmp_p / "App.csproj")]
                display_cmd = f"$ dotnet run ({tfm}) {target.name}"
        else:
            return False, f"'{ext or 'dosya'}' doğrudan çalıştırılamaz. (HTML/CSS için Önizle kullan.)", 400

        with self._lock:
            self._run_seq += 1
            run_id = self._run_seq
            self._tmp_dir = tmp_dir
            self.state = "running"
            self.lang = lang_label
            self.file_rel = rel
            self.command_label = f"{lang_label} · {target.name}"
            self.exit_code = None
            self.duration_ms = 0
            self.output = [f"{display_cmd}\n"] if display_cmd else []
            self._started_at = time.time()

        threading.Thread(
            target=self._run_worker,
            args=(run_id, compile_cmd, run_cmd, cwd, env, stdin_text),
            daemon=True,
        ).start()
        return True, "Başlatıldı", 200

    def _run_worker(
        self,
        run_id: int,
        compile_cmd: List[str] | None,
        run_cmd: List[str],
        cwd: Path,
        env: Dict[str, str],
        stdin_text: str,
    ) -> None:
        try:
            if compile_cmd:
                self._append(f"$ {' '.join(Path(compile_cmd[0]).name if i == 0 else a for i, a in enumerate(compile_cmd))}\n")
                cproc = subprocess.run(
                    compile_cmd,
                    cwd=str(cwd),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                if cproc.stdout:
                    self._append(cproc.stdout)
                if cproc.stderr:
                    self._append(cproc.stderr)
                if cproc.returncode != 0:
                    with self._lock:
                        if self._run_seq == run_id:
                            self.exit_code = cproc.returncode
                            self.duration_ms = int((time.time() - self._started_at) * 1000)
                            self.state = "error"
                    return

            proc = subprocess.Popen(
                run_cmd,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            with self._lock:
                self._proc = proc
            if stdin_text and proc.stdin is not None:
                try:
                    proc.stdin.write(stdin_text if stdin_text.endswith("\n") else (stdin_text + "\n"))
                    proc.stdin.flush()
                except Exception:
                    pass
            if proc.stdout is not None:
                for line in iter(proc.stdout.readline, ""):
                    self._append(line)
            rc = proc.wait()
            with self._lock:
                if self._run_seq == run_id:
                    self._proc = None
                    self.exit_code = rc
                    self.duration_ms = int((time.time() - self._started_at) * 1000)
                    if self.state == "running":
                        self.state = "done" if rc == 0 else "error"
        except subprocess.TimeoutExpired:
            self._append("\n[Korteks] Derleme zaman aşımına uğradı (45 sn).\n")
            with self._lock:
                if self._run_seq == run_id:
                    self.exit_code = 124
                    self.state = "error"
        except Exception as exc:
            self._append(f"\n[Korteks hata] {exc}\n")
            with self._lock:
                if self._run_seq == run_id:
                    self.exit_code = 1
                    self.state = "error"
        finally:
            with self._lock:
                if self._run_seq == run_id:
                    self._proc = None
                    self.duration_ms = int((time.time() - self._started_at) * 1000)
            self._cleanup_tmp()


CODE_RUNNER = CodeRunner()


class TerminalRunner:
    """Real macOS PTY login shell (like VS Code integrated terminal, using $SHELL -l)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._master_fd: int | None = None
        self._seq: int = 0
        self._chunks: List[Tuple[int, str]] = []
        self._cwd: str = ""
        self._cols: int = 100
        self._rows: int = 24
        self._running: bool = False

    def _default_shell(self) -> str:
        sh = os.environ.get("SHELL") or "/bin/zsh"
        return sh if Path(sh).is_file() else "/bin/zsh"

    def _set_winsize(self, fd: int, rows: int, cols: int) -> None:
        import fcntl
        import struct
        import termios
        try:
            winsize = struct.pack("HHHH", max(6, rows), max(20, cols), 0, 0)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
        except OSError:
            pass

    def _append_output(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            self._seq += 1
            self._chunks.append((self._seq, text))
            if len(self._chunks) > 1200:
                self._chunks = self._chunks[-800:]

    def ensure_started(self, cols: int = 100, rows: int = 24, python_path: str = "", force_restart: bool = False) -> Dict[str, Any]:
        import pty
        if force_restart:
            self.stop()
        with self._lock:
            if self._running and self._proc is not None and self._proc.poll() is None and self._master_fd is not None:
                if cols != self._cols or rows != self._rows:
                    self._cols, self._rows = cols, rows
                    self._set_winsize(self._master_fd, rows, cols)
                return self._snapshot_locked(0)

        root = _safe_project_root() or Path.home()
        env = _extended_env()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        env["LANG"] = env.get("LANG") or "en_US.UTF-8"
        # Expose selected venv if user picked one in editor
        if _is_valid_python_bin(python_path):
            py_p = Path(python_path).expanduser()
            env["PATH"] = f"{py_p.parent}:{env.get('PATH', '')}"
            if py_p.parent.name == "bin" and (py_p.parent.parent / "pyvenv.cfg").is_file():
                env["VIRTUAL_ENV"] = str(py_p.parent.parent)
            _inject_python_qt_env(py_p, env)

        master_fd, slave_fd = pty.openpty()
        self._set_winsize(master_fd, rows, cols)
        shell = self._default_shell()
        try:
            proc = subprocess.Popen(
                [shell, "-l"],
                cwd=str(root),
                env=env,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
            )
        except Exception as exc:
            os.close(master_fd)
            os.close(slave_fd)
            self._append_output(f"[terminal başlatılamadı: {exc}]\r\n")
            with self._lock:
                return self._snapshot_locked(0)
        os.close(slave_fd)

        with self._lock:
            self._proc = proc
            self._master_fd = master_fd
            self._cwd = str(root)
            self._cols = cols
            self._rows = rows
            self._running = True
            self._chunks = []
            self._seq += 1

        threading.Thread(target=self._read_loop, args=(master_fd, proc), daemon=True).start()
        return self.read_since(0)

    def _read_loop(self, fd: int, proc: subprocess.Popen[bytes]) -> None:
        import select
        decoder_buf = b""
        try:
            while True:
                try:
                    rlist, _, _ = select.select([fd], [], [], 0.25)
                except (OSError, ValueError):
                    break
                if fd in rlist:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    decoder_buf += chunk
                    try:
                        text = decoder_buf.decode("utf-8")
                        decoder_buf = b""
                    except UnicodeDecodeError:
                        text = decoder_buf.decode("utf-8", errors="replace")
                        decoder_buf = b""
                    self._append_output(text)
                elif proc.poll() is not None:
                    break
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            with self._lock:
                if self._master_fd == fd:
                    self._master_fd = None
                    self._proc = None
                    self._running = False
            self._append_output("\r\n[Oturum sonlandı — yeniden başlatmak için 'Yeni Oturum' tıkla]\r\n")

    def _snapshot_locked(self, since: int) -> Dict[str, Any]:
        if since <= 0:
            data = "".join(t for _, t in self._chunks)
        else:
            data = "".join(t for seq, t in self._chunks if seq > since)
        return {
            "running": self._running and self._proc is not None and self._proc.poll() is None,
            "seq": self._seq,
            "cwd": self._cwd,
            "shell": Path(self._default_shell()).name,
            "data": data,
        }

    def read_since(self, since: int = 0) -> Dict[str, Any]:
        with self._lock:
            return self._snapshot_locked(since)

    def write(self, data: str) -> Tuple[bool, str]:
        with self._lock:
            fd = self._master_fd
            alive = self._running and fd is not None
        if not alive or fd is None:
            return False, "Terminal oturumu aktif değil."
        try:
            os.write(fd, data.encode("utf-8"))
            return True, "OK"
        except OSError as exc:
            return False, str(exc)

    def resize(self, cols: int, rows: int) -> bool:
        with self._lock:
            fd = self._master_fd
            self._cols, self._rows = cols, rows
        if fd is not None:
            self._set_winsize(fd, rows, cols)
            return True
        return False

    def clear(self) -> None:
        with self._lock:
            self._chunks = []

    def stop(self) -> Tuple[bool, str]:
        with self._lock:
            proc = self._proc
            fd = self._master_fd
            self._running = False
            self._proc = None
            self._master_fd = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), 15)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        return True, "Durduruldu"


TERM_RUNNER = TerminalRunner()


def _get_hub() -> BrainHub:
    global HUB
    if HUB is None:
        with HUB_LOCK:
            if HUB is None:
                HUB = BrainHub()
    return HUB


def _watcher_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            _get_hub().poll_once()
        except Exception:
            pass
        stop_event.wait(WATCH_INTERVAL_SEC)


def _broadcast_hub(event_name: str, payload: Dict[str, Any]) -> None:
    try:
        _get_hub().broadcast(event_name, payload)
    except Exception:
        pass


ACTIVITY = ActivityLogger(
    ACTIVITY_LOG_FILE,
    on_event=lambda entry: _broadcast_hub("activity", entry),
)
LIVE_KEYS = LiveKeyStore(LIVE_KEYS_FILE)
LIVE_MEMORY = LiveMemoryStore(MEMORY_DIR / "live-memory.md")
PILOT_BRIDGE = SwiftPilotBridge()
PILOT_ENGINE = PilotEngine(
    agy_bin=AGY_BIN,
    bridge=PILOT_BRIDGE,
    activity=ACTIVITY,
    broadcast=_broadcast_hub,
    keystore=LIVE_KEYS,
)

_SCREEN_VISION_RE = re.compile(
    r"(?i)(ekranımda\s+ne\s+var|ekranimda\s+ne\s+var|ekranda\s+ne\s+(?:var|görüyorsun|goruyorsun)|ekrana\s+bak|ekranı\s+gör|ekrani\s+gor|"
    r"ekrandaki|ekranımda|ekranimda|bu\s+hatayı\s+açıkla|bu\s+hatayi\s+acikla|"
    r"what'?s\s+on\s+my\s+screen|look\s+at\s+my\s+screen|see\s+my\s+screen)"
)


_AUTO_PILOT_RE = re.compile(
    r"(?i)("
    r"\b(?:tıkla|tikla|bas|kaydır|kaydir|yazdır|seç|sec|hesapla|kopyala|yapıştır|yapistir|indir|kaydet)\w*\b|"
    r"(?:youtube|safari|chrome|apple\s*music|spotify|finder|notlar|notes|takvim|mail|mesajlar|whatsapp|telegram|terminal|hesap\s*makinesi|ayarlar|masaüstü|masaustu|tarayıcı|tarayici)\w*\s+.+|"
    r"(?:video|şarkı|sarki|müzik|muzik|film|sayfa|site|sekme|pencere|uygulama|dosya|klasör|klasor|not|mesaj)\w*\s+(?:başlat|baslat|oynat|çal|cal|aç|ac|kapat|durdur|duraklat|küçült|kucult|büyüt|buyut|gizle|sil|yaz|ara|geç|gec|değiştir|degistir|gönder|gonder)"
    r")"
)


def _detect_pilot_intent(prompt: str, pilot_enabled: bool) -> Tuple[bool, str]:
    """Detects explicit 'pilot mode' trigger, active Pilot toggle, or natural desktop-action requests."""
    raw = (prompt or "").strip()
    low = raw.lower()
    m = re.match(
        r"^(?:hey\s+)?(?:korteks|jarvis)?[,\s]*(?:pilot\s+mod(?:u|unda|a)?|pilot\s+mode|pilot)[:,\.\s]*(.*)$",
        low,
    )
    if m:
        goal = raw[len(raw) - len(m.group(1)) :].strip() if m.group(1) else ""
        return True, goal
    if pilot_enabled:
        return True, raw
    # Smart Auto-Pilot: even when Pilot button is OFF, natural screen/app actions execute automatically!
    if _AUTO_PILOT_RE.search(raw):
        return True, raw
    return False, raw


class BrainHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, code: int, data: Dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json(200, {"ok": True, "service": "jarvis-brain"})
            return
        if path == "/api/activity":
            self._send_json(200, {"ok": True, "items": ACTIVITY.recent(100)})
            return
        if path == "/api/live/config":
            providers = [
                {"id": k, "label": v["label"], "defaultModel": v["model"]}
                for k, v in PROVIDER_DEFAULTS.items()
            ]
            self._send_json(200, {"ok": True, **LIVE_KEYS.public_info(), "providers": providers})
            return
        if path == "/api/pilot/status":
            self._send_json(200, {"ok": True, "pilot": PILOT_ENGINE.get_status()})
            return
        if path == "/api/pilot/bridge":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = PILOT_BRIDGE.subscribe()
            try:
                self.wfile.write(b"event: ready\ndata: {\"ok\":true}\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                PILOT_BRIDGE.unsubscribe(q)
            return
        if path == "/api/code/interpreters":
            root = _safe_project_root()
            interpreters = _discover_python_interpreters(root)
            st = _load_state().get("settings") or {}
            saved_py = str(st.get("pythonPath") or "")
            saved_mode = str(st.get("pythonRunMode") or "auto")
            if not saved_py or not _is_valid_python_bin(saved_py):
                saved_py = interpreters[0]["path"] if interpreters else ""
            self._send_json(200, {
                "ok": True,
                "interpreters": interpreters,
                "selected": saved_py,
                "runMode": saved_mode if saved_mode in ("auto", "module", "script") else "auto",
            })
            return
        if path == "/api/term/status":
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            try:
                since = int((qs.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            self._send_json(200, TERM_RUNNER.read_since(since))
            return
        if path == "/api/code/status":
            self._send_json(200, CODE_RUNNER.status())
            return
        if path.startswith("/api/preview/"):
            from urllib.parse import unquote
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"error": "Aktif proje yok."})
                return
            rel = unquote(path[len("/api/preview/"):]).lstrip("/")
            target = _resolve_rel_file(root, rel)
            if target is None or not target.exists() or not target.is_file():
                self._send_json(404, {"error": "Dosya bulunamadı."})
                return
            try:
                body = target.read_bytes()
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
                ctype = f"{ctype}; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/agent-status":
            self._send_json(200, RUNNER.status())
            return
        if path == "/api/state":
            self._send_json(200, _public_state())
            return
        if path == "/api/models":
            self._send_json(200, {"models": _list_agy_models()})
            return
        if path == "/api/models3d":
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            req_dir = str((qs.get("dir") or [""])[0]).strip().strip("/")
            folder_name, items, dirs = _list_project_models()
            if req_dir and req_dir != "__all__":
                filtered_items = [it for it in items if it["dir"] == req_dir]
            else:
                filtered_items = items
            self._send_json(200, {
                "ok": bool(folder_name),
                "folderName": folder_name,
                "activeDir": req_dir,
                "dirs": dirs,
                "items": filtered_items,
            })
            return
        if path == "/api/models3d/file":
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            rel = str((qs.get("path") or [""])[0])
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"ok": False, "error": "Önce bir klasör seç."})
                return
            target = _resolve_rel_file(root, rel)
            if target is None or not target.exists() or not target.is_file():
                self._send_json(404, {"ok": False, "error": "Model dosyası bulunamadı."})
                return
            ext = target.suffix.lower()
            if ext not in (MODEL_MESH_EXTS | MODEL_PREVIEW_EXTS | MODEL_CAD_EXTS):
                self._send_json(403, {"ok": False, "error": "Desteklenmeyen dosya türü."})
                return
            try:
                size = target.stat().st_size
                if size > MODEL_MAX_BYTES:
                    self._send_json(413, {"ok": False, "error": "Dosya önizleme limitini (40 MB) aşıyor."})
                    return
                body = target.read_bytes()
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            ctype_map = {
                ".glb": "model/gltf-binary",
                ".stl": "application/octet-stream",
                ".obj": "text/plain; charset=utf-8",
                ".svg": "image/svg+xml; charset=utf-8",
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
            }
            ctype = ctype_map.get(ext, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/files":
            folder_name, files = _list_project_files()
            self._send_json(200, {"ok": bool(folder_name), "folderName": folder_name, "files": files})
            return
        if path.startswith("/api/file"):
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            rel = str((qs.get("path") or [""])[0])
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"ok": False, "error": "Önce bir klasör seç."})
                return
            target = _resolve_rel_file(root, rel)
            if target is None or not target.exists() or not target.is_file():
                self._send_json(404, {"ok": False, "error": "Dosya bulunamadı."})
                return
            try:
                content = target.read_text(encoding="utf-8", errors="replace")
                self._send_json(200, {"ok": True, "rel": rel, "name": target.name, "content": content})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return
        if path == "/api/history":
            jarvis_summary = [
                {
                    "id": it.get("id"),
                    "title": it.get("title"),
                    "folderName": it.get("folderName"),
                    "updatedAt": it.get("updatedAt"),
                    "turnCount": it.get("turnCount", 0),
                }
                for it in _load_history()
            ]
            self._send_json(200, {"jarvis": jarvis_summary, "antigravity": _list_agy_conversations()})
            return
        if path == "/api/graph":
            self._send_json(200, _get_hub().graph)
            return
        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            hub = _get_hub()
            q = hub.subscribe()
            try:
                init_payload = json.dumps({"graph": hub.graph}, ensure_ascii=False)
                self.wfile.write(f"event: snapshot\ndata: {init_payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)
            return
        if path.startswith("/hud/"):
            rel_name = path[len("/hud/"):]
            if not rel_name or "/" in rel_name or "\\" in rel_name or ".." in rel_name:
                self._send_json(400, {"error": "Invalid asset path"})
                return
            hud_root = HUD_DIR.resolve()
            asset = (hud_root / rel_name).resolve()
            if asset.parent != hud_root or not asset.exists() or not asset.is_file():
                self._send_json(404, {"error": "Asset not found"})
                return
            if asset.suffix not in (".css", ".js", ".svg"):
                self._send_json(403, {"error": "Unsupported asset type"})
                return
            body = asset.read_bytes()
            ctype = {
                ".css": "text/css",
                ".js": "application/javascript",
                ".svg": "image/svg+xml",
            }.get(asset.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/live":
            if not LIVE_HTML_PATH.exists():
                self._send_json(404, {"error": "live.html not found"})
                return
            body = LIVE_HTML_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/editor":
            if not EDITOR_HTML_PATH.exists():
                self._send_json(404, {"error": "editor.html not found"})
                return
            body = EDITOR_HTML_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/", "/index.html"):
            if not HTML_PATH.exists():
                self._send_json(404, {"error": "index.html not found"})
                return
            body = HTML_PATH.read_bytes()
            ctype = mimetypes.guess_type(str(HTML_PATH))[0] or "text/html"
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "Geçersiz JSON."})
            return

        if path == "/api/state":
            st = _load_state()
            if "mode" in body and body["mode"] in ("plan", "sandbox", "auto"):
                st["lastMode"] = body["mode"]
                RUNNER.set_mode(body["mode"])
            if isinstance(body.get("settings"), dict):
                cur = st.get("settings") if isinstance(st.get("settings"), dict) else {}
                inc = body["settings"]
                if inc.get("theme") in ALLOWED_THEMES:
                    cur["theme"] = inc["theme"]
                for key in ("bgColor", "accentColor", "inkColor"):
                    val = str(inc.get(key) or "")
                    if re.fullmatch(r"#[0-9a-fA-F]{6}", val):
                        cur[key] = val.lower()
                if "windowWidth" in inc:
                    try:
                        cur["windowWidth"] = max(560, min(2560, int(inc["windowWidth"])))
                    except (TypeError, ValueError):
                        pass
                if "windowHeight" in inc:
                    try:
                        cur["windowHeight"] = max(520, min(1800, int(inc["windowHeight"])))
                    except (TypeError, ValueError):
                        pass
                if "model" in inc:
                    cur["model"] = str(inc["model"] or "")[:80]
                if inc.get("logLevel") in ("compact", "standard", "verbose"):
                    cur["logLevel"] = inc["logLevel"]
                if inc.get("backupFreq") in ("off", "daily", "weekly"):
                    cur["backupFreq"] = inc["backupFreq"]
                if "ttsEnabled" in inc:
                    cur["ttsEnabled"] = bool(inc["ttsEnabled"])
                if "voiceId" in inc:
                    cur["voiceId"] = str(inc["voiceId"] or "")[:120]
                if "autoSend" in inc:
                    cur["autoSend"] = bool(inc["autoSend"])
                if "hudSfx" in inc:
                    cur["hudSfx"] = bool(inc["hudSfx"])
                if "pythonPath" in inc:
                    raw_py = str(inc.get("pythonPath") or "").strip()
                    if raw_py == "" or _is_valid_python_bin(raw_py):
                        cur["pythonPath"] = raw_py
                if inc.get("pythonRunMode") in ("auto", "module", "script"):
                    cur["pythonRunMode"] = inc["pythonRunMode"]
                st["settings"] = cur
            if body.get("targetDir"):
                raw_dir = str(body["targetDir"]).strip()
                target, err = RUNNER._validate_target_dir(raw_dir)
                if target is None:
                    self._send_json(400, {"ok": False, "error": err})
                    return
                _save_state(st)
                _record_dir(str(target), str(body.get("projectName") or target.name))
            else:
                _save_state(st)
            self._send_json(200, {"ok": True, "state": _public_state()})
            return

        if path == "/api/state/select-project":
            node_id = str(body.get("nodeId") or "")
            recent_idx = body.get("recentIdx")
            chosen_path = ""
            chosen_name = ""
            if node_id and node_id in PROJECT_DIRS:
                chosen_path = PROJECT_DIRS[node_id]
                for n in _get_hub().graph.get("nodes", []):
                    if n["id"] == node_id:
                        chosen_name = n["label"]
                        break
            elif isinstance(recent_idx, int):
                recent = _load_state().get("recent", [])
                if 0 <= recent_idx < len(recent):
                    chosen_path = str(recent[recent_idx].get("path") or "")
                    chosen_name = str(recent[recent_idx].get("name") or "")
            if not chosen_path:
                self._send_json(404, {"ok": False, "error": "Bu proje için kayıtlı klasör bulunamadı."})
                return
            _record_dir(chosen_path, chosen_name)
            self._send_json(200, {"ok": True, "state": _public_state()})
            return

        if path == "/api/backup":
            try:
                import zipfile
                backup_dir = APP_ROOT / "resources" / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                zip_path = backup_dir / f"jarvis-backup-{stamp}.zip"
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if _safe_exists(GEMINI_MD):
                        zf.write(GEMINI_MD, arcname="GEMINI.md")
                    if _safe_exists(SKILLS_DIR):
                        for p in SKILLS_DIR.rglob("*"):
                            if p.is_file() and "backups" not in p.parts and "Jarvis Brain.app" not in p.parts:
                                zf.write(p, arcname=f"skills/{p.relative_to(SKILLS_DIR)}")
                st = _load_state()
                cur = st.get("settings") if isinstance(st.get("settings"), dict) else {}
                cur["lastBackup"] = time.strftime("%Y-%m-%d %H:%M")
                st["settings"] = cur
                _save_state(st)
                self._send_json(200, {"ok": True, "backupName": zip_path.name, "state": _public_state()})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/permission":
            req_id = body.get("id")
            option_id = body.get("optionId")
            ok, msg = RUNNER.resolve_permission(req_id, str(option_id) if option_id else None)
            self._send_json(200 if ok else 404, {"ok": ok, "message": msg, "status": RUNNER.status()})
            return

        if path == "/api/history/load":
            conv_id = str(body.get("id") or "")
            entry = next((it for it in _load_history() if it.get("id") == conv_id), None)
            if not entry:
                self._send_json(404, {"ok": False, "error": "Kayıtlı oturum bulunamadı."})
                return
            ok, msg = RUNNER.load_history_session(entry)
            self._send_json(200, {"ok": ok, "message": msg, "status": RUNNER.status()})
            return

        if path == "/api/history/delete":
            source = str(body.get("source") or "jarvis")
            conv_id = str(body.get("id") or "").strip()
            if source == "antigravity":
                if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", conv_id):
                    self._send_json(400, {"ok": False, "error": "Geçersiz sohbet ID."})
                    return
                try:
                    proc = subprocess.run(
                        [str(AGY_BIN), "conversations", "clean", "--yes", conv_id],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if proc.returncode != 0:
                        self._send_json(500, {"ok": False, "error": (proc.stderr or proc.stdout).strip() or "Silinemedi."})
                        return
                    self._send_json(200, {"ok": True})
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return
            items = _load_history()
            new_items = [it for it in items if it.get("id") != conv_id]
            if len(new_items) == len(items):
                self._send_json(404, {"ok": False, "error": "Oturum bulunamadı."})
                return
            _save_history(new_items)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/models3d/reveal":
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"ok": False, "error": "Önce bir klasör seç."})
                return
            rel = str(body.get("path") or "").strip().strip("/")
            if rel:
                target = _resolve_rel_file(root, rel)
                if target is None or not target.exists():
                    self._send_json(404, {"ok": False, "error": "Klasör veya dosya bulunamadı."})
                    return
                cmd = ["open", "-R", str(target)] if target.is_file() else ["open", str(target)]
            else:
                cmd = ["open", str(root)]
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._send_json(200, {"ok": True})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/file/save":
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"ok": False, "error": "Önce bir klasör seç."})
                return
            rel = str(body.get("rel") or "")
            content = str(body.get("content") if body.get("content") is not None else "")
            target = _resolve_rel_file(root, rel)
            if target is None:
                self._send_json(400, {"ok": False, "error": "Geçersiz dosya yolu."})
                return
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                self._send_json(200, {"ok": True, "rel": rel, "bytes": len(content.encode("utf-8"))})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/term/start":
            st_cfg = _load_state().get("settings") or {}
            python_path = str(body.get("pythonPath") or st_cfg.get("pythonPath") or "")
            cols = max(20, min(300, int(body.get("cols") or 100)))
            rows = max(6, min(100, int(body.get("rows") or 24)))
            force = bool(body.get("restart", False))
            st = TERM_RUNNER.ensure_started(cols=cols, rows=rows, python_path=python_path, force_restart=force)
            self._send_json(200, {"ok": True, "status": st})
            return

        if path == "/api/term/write":
            ok, msg = TERM_RUNNER.write(str(body.get("data") or ""))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/term/resize":
            cols = max(20, min(300, int(body.get("cols") or 100)))
            rows = max(6, min(100, int(body.get("rows") or 24)))
            TERM_RUNNER.resize(cols, rows)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/term/stop":
            ok, msg = TERM_RUNNER.stop()
            self._send_json(200, {"ok": ok, "message": msg})
            return

        if path == "/api/term/clear":
            TERM_RUNNER.clear()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/term/open-external":
            root = _safe_project_root() or Path.home()
            try:
                subprocess.Popen(["open", "-a", "Terminal", str(root)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._send_json(200, {"ok": True})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/code/run":
            root = _safe_project_root()
            if root is None:
                self._send_json(400, {"ok": False, "error": "Önce bir klasör seç."})
                return
            rel = str(body.get("rel") or "")
            stdin_text = str(body.get("stdin") or "")
            st_cfg = _load_state().get("settings") or {}
            python_path = str(body.get("pythonPath") or st_cfg.get("pythonPath") or "")
            run_mode = str(body.get("runMode") or st_cfg.get("pythonRunMode") or "auto")
            custom_module = str(body.get("customModule") or "")
            ok, msg, code = CODE_RUNNER.start(
                root, rel, stdin_text,
                python_path=python_path,
                run_mode=run_mode,
                custom_module=custom_module,
            )
            self._send_json(code, {"ok": ok, "message": msg, "status": CODE_RUNNER.status()})
            return

        if path == "/api/code/stdin":
            ok, msg = CODE_RUNNER.send_stdin(str(body.get("text") or ""))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "status": CODE_RUNNER.status()})
            return

        if path == "/api/code/stop":
            ok, msg = CODE_RUNNER.stop()
            self._send_json(200, {"ok": ok, "message": msg, "status": CODE_RUNNER.status()})
            return

        if path == "/api/command":
            prompt = str(body.get("prompt") or "")
            target_dir = str(body.get("targetDir") or "")
            mode = str(body.get("mode") or "plan")
            ok, msg, code = RUNNER.start(prompt, target_dir, mode)
            if ok:
                ACTIVITY.record(
                    "voice" if body.get("source") == "live" else "chat",
                    _safety_redact(prompt)[:90],
                    f"Mod: {mode}",
                    source=str(body.get("source") or "main"),
                )
            self._send_json(code, {"ok": ok, "message": msg, "status": RUNNER.status()})
            return

        if path == "/api/activity/clear":
            ACTIVITY.clear()
            _broadcast_hub("activity_cleared", {"ok": True})
            self._send_json(200, {"ok": True})
            return

        if path == "/api/activity":
            entry = ACTIVITY.record(
                category=str(body.get("category") or "live"),
                title=str(body.get("title") or "Olay"),
                detail=str(body.get("detail") or ""),
                source=str(body.get("source") or "live"),
                status=str(body.get("status") or "ok"),
            )
            self._send_json(200, {"ok": True, "entry": entry})
            return

        if path == "/api/live/config":
            provider = str(body.get("provider") or "gemini")
            raw_key = body.get("apiKey")
            api_key = None if raw_key is None else str(raw_key)
            model = str(body.get("model") or "")
            info = LIVE_KEYS.save(provider, api_key=api_key, model=model)
            _broadcast_hub("live_config", info)
            self._send_json(200, {"ok": True, **info})
            return

        if path == "/api/pilot/toggle":
            enabled = bool(body.get("enabled"))
            if enabled and not LIVE_KEYS.has_key():
                self._send_json(
                    400,
                    {
                        "ok": False,
                        "needsApiKey": True,
                        "error": "Live Mod ve Pilot için önce Ayarlar'dan ücretsiz bir API anahtarı eklemelisin.",
                    },
                )
                return
            st = PILOT_ENGINE.set_enabled(enabled)
            self._send_json(200, {"ok": True, "pilot": st})
            return

        if path == "/api/pilot/stop":
            reason = str(body.get("reason") or "Kullanıcı durdurdu")
            PILOT_ENGINE.stop(reason)
            self._send_json(200, {"ok": True, "pilot": PILOT_ENGINE.get_status()})
            return

        if path == "/api/pilot/shutdown":
            PILOT_ENGINE.shutdown_live()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/pilot/approve":
            app_id = str(body.get("id") or "")
            allow = bool(body.get("allow"))
            resolved = PILOT_ENGINE.resolve_approval(app_id, allow)
            self._send_json(200 if resolved else 404, {"ok": resolved, "pilot": PILOT_ENGINE.get_status()})
            return

        if path == "/api/pilot/bridge/result":
            req_id = str(body.get("id") or "")
            result = body.get("result") if isinstance(body.get("result"), dict) else {"ok": False}
            ok = PILOT_BRIDGE.resolve(req_id, result)
            self._send_json(200, {"ok": ok})
            return

        if path == "/api/pilot/killswitch":
            reason = str(body.get("reason") or "ESC×2 / Fare hareketi ile durduruldu")
            PILOT_ENGINE.stop(reason)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/live/command":
            if not LIVE_KEYS.has_key():
                self._send_json(
                    400,
                    {
                        "ok": False,
                        "needsApiKey": True,
                        "error": "Live Mod için önce Ayarlar'dan ücretsiz bir API anahtarı (Gemini / Groq / NVIDIA) eklemelisin.",
                    },
                )
                return
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                self._send_json(400, {"ok": False, "error": "Boş komut."})
                return

            # 1) Fast deterministic macOS Instant Commands (~0.1s, zero LLM)
            def _on_timer(msg: str) -> None:
                ACTIVITY.record("instant", "Zamanlayıcı tamamlandı", msg, source="live")
                _broadcast_hub("live_speak", {"text": msg})

            instant = try_instant_command(prompt, on_timer_done=_on_timer)
            if instant and instant.get("handled"):
                ACTIVITY.record(
                    "instant",
                    _safety_redact(prompt)[:80],
                    str(instant.get("reply") or ""),
                    source="live",
                    meta=instant.get("meta") if isinstance(instant.get("meta"), dict) else None,
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "route": "instant",
                        "reply": instant.get("reply", ""),
                        "action": instant.get("action", ""),
                    },
                )
                return

            # 1.5) Live Memory ("Bunu hatırla / ... nerede? / ... unut") -> writes into jarvis-hafiza & pulses 3D graph
            mem_res = LIVE_MEMORY.try_handle(prompt)
            if mem_res and mem_res.get("handled"):
                ACTIVITY.record(
                    "memory" if not mem_res.get("blocked") else "safety",
                    _safety_redact(prompt)[:80],
                    str(mem_res.get("reply") or ""),
                    source="live",
                    status="warn" if mem_res.get("blocked") else "ok",
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "route": "memory",
                        "reply": mem_res.get("reply", ""),
                        "action": mem_res.get("action", ""),
                    },
                )
                return

            # 1.75) Screen Vision ("Ekranımda ne var? / Ekranda ne görüyorsun? / Bu hatayı açıkla") — works even when Pilot is ON
            if _SCREEN_VISION_RE.search(prompt):
                st_settings = (_load_state().get("settings") or {})
                model_id = str(st_settings.get("model") or "")
                vres = PILOT_ENGINE.analyze_screen(prompt, model=model_id)
                self._send_json(200 if vres.get("ok") else 400, {**vres, "route": "vision"})
                return

            # 2) Explicit "pilot modu kapat / aç" or Pilot Mode goal
            low = prompt.lower().strip(" .!?")
            if low in ("pilot modu kapat", "pilotu kapat", "pilot mode off", "stop pilot"):
                st = PILOT_ENGINE.set_enabled(False)
                self._send_json(200, {"ok": True, "route": "pilot_toggle", "reply": "Pilot modu kapatıldı.", "pilot": st})
                return
            if low in ("pilot modu aç", "pilot modunu aç", "pilot mode", "pilot mode on", "pilotu aç"):
                st = PILOT_ENGINE.set_enabled(True)
                self._send_json(200, {"ok": True, "route": "pilot_toggle", "reply": "Pilot modu hazır. Ne yapmamı istersin?", "pilot": st})
                return

            use_pilot, pilot_goal = _detect_pilot_intent(prompt, bool(body.get("pilot") or PILOT_ENGINE.state["enabled"]))
            if use_pilot:
                if not pilot_goal:
                    st = PILOT_ENGINE.set_enabled(True)
                    self._send_json(200, {"ok": True, "route": "pilot_toggle", "reply": "Pilot modu aktif. Görevini söyle.", "pilot": st})
                    return
                st_settings = (_load_state().get("settings") or {})
                model_id = str(st_settings.get("model") or "")
                res = PILOT_ENGINE.run_async(
                    pilot_goal,
                    model=model_id,
                    on_speak=lambda txt: _broadcast_hub("live_speak", {"text": txt}),
                )
                self._send_json(200 if res.get("ok") else 400, {**res, "route": "pilot"})
                return

            # 3) Fast Direct HTTP Streaming Chat (~0.5-0.9s, silently logged to Korteks)
            qres = PILOT_ENGINE.quick_chat(prompt)
            self._send_json(200 if qres.get("ok") else 400, {**qres, "route": "quick_chat"})
            return

        if path == "/api/command/stop":
            ok, msg = RUNNER.stop()
            self._send_json(200, {"ok": ok, "message": msg, "status": RUNNER.status()})
            return

        if path == "/api/command/reset":
            ok, msg = RUNNER.reset_session()
            self._send_json(200, {"ok": ok, "message": msg, "status": RUNNER.status()})
            return

        self._send_json(404, {"error": "Not found"})


def _is_running(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.6) as resp:
            return resp.status == 200
    except Exception:
        return False


def _open_app_window(url: str) -> None:
    for native_app in (
        Path("/Applications/Korteks.app"),
        APP_ROOT / "native" / "Korteks.app",
    ):
        if _safe_exists(native_app):
            subprocess.Popen(
                ["open", str(native_app)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
    chrome_paths = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for exe in chrome_paths:
        if os.path.exists(exe):
            subprocess.Popen(
                [exe, f"--app={url}", "--window-size=1280,820"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
    webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(description="Jarvis Brain live neural graph app.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open", action="store_true", help="Open the UI window.")
    parser.add_argument(
        "--dump", action="store_true", help="Print graph JSON snapshot and exit."
    )
    args = parser.parse_args()

    if args.dump:
        print(json.dumps(build_graph(), ensure_ascii=False, indent=2))
        return 0

    url = f"http://{args.host}:{args.port}"
    if _is_running(args.host, args.port):
        if args.open:
            _open_app_window(url)
        return 0

    # Initialize hub cleanly before serving.
    _get_hub()

    stop_event = threading.Event()
    watcher = threading.Thread(target=_watcher_loop, args=(stop_event,), daemon=True)
    watcher.start()

    server = ThreadingHTTPServer((args.host, args.port), BrainHandler)
    print(f"Jarvis Brain running at {url}", flush=True)

    if args.open:
        threading.Timer(0.25, lambda: _open_app_window(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
