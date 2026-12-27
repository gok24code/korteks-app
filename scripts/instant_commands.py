#!/usr/bin/env python3
"""Korteks macOS Instant Commands (~0.1s deterministic local execution, zero LLM).

Handles volume, media playback, brightness, app launching, screen lock,
quick timers, time/date, and system status (battery/CPU/memory) in Turkish & English.
"""

from __future__ import annotations

import datetime
import re
import subprocess
import threading
import time
from typing import Any, Callable, Dict, Optional

# Common Turkish/English spoken aliases -> macOS Application names
APP_ALIASES: Dict[str, str] = {
    "hesap makinesi": "Calculator",
    "hesap makinesini": "Calculator",
    "calculator": "Calculator",
    "safari": "Safari",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "arc": "Arc",
    "brave": "Brave Browser",
    "spotify": "Spotify",
    "apple music": "Music",
    "apple müzik": "Music",
    "müzik": "Music",
    "music": "Music",
    "terminal": "Terminal",
    "iterm": "iTerm",
    "finder": "Finder",
    "notlar": "Notes",
    "notes": "Notes",
    "takvim": "Calendar",
    "calendar": "Calendar",
    "mail": "Mail",
    "mesajlar": "Messages",
    "messages": "Messages",
    "ayarlar": "System Settings",
    "sistem ayarları": "System Settings",
    "system settings": "System Settings",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "xcode": "Xcode",
    "slack": "Slack",
    "discord": "Discord",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "notion": "Notion",
    "figma": "Figma",
    "blender": "Blender",
    "etkinlik monitörü": "Activity Monitor",
    "activity monitor": "Activity Monitor",
}


def _osascript(script: str, timeout: float = 3.0) -> str:
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return (proc.stdout or "").strip()
    except Exception:
        return ""


def _notify_macos(title: str, message: str) -> None:
    safe_t = title.replace('"', '\\"')
    safe_m = message.replace('"', '\\"')
    _osascript(f'display notification "{safe_m}" with title "{safe_t}" sound name "Glass"')


def _normalize(text: str) -> str:
    s = (text or "").strip().lower()
    # Strip leading wake word if present
    s = re.sub(r"^(hey\s+|selam\s+)?(korteks|jarvis|ultron)[,:\s]+", "", s)
    return s.strip(" .!?")


def _battery_status() -> str:
    try:
        out = subprocess.run(
            ["/usr/bin/pmset", "-g", "batt"],
            capture_output=True,
            text=True,
            timeout=2.5,
        ).stdout
        m = re.search(r"(\d+)%;\s*([^;]+);", out or "")
        if m:
            pct = m.group(1)
            state = m.group(2).strip()
            tr_state = {
                "charging": "şarj oluyor",
                "discharging": "pil kullanımında",
                "charged": "tam dolu",
                "finishing charge": "şarj bitmek üzere",
            }.get(state.lower(), state)
            return f"Pil %{pct} ({tr_state})."
    except Exception:
        pass
    return "Pil bilgisi okunamadı."


def _system_status() -> str:
    batt = _battery_status()
    load_str = ""
    try:
        import os

        l1, l5, _ = os.getloadavg()
        load_str = f" Yük ortalaması {l1:.2f} (5dk: {l5:.2f})."
    except Exception:
        pass
    return f"{batt}{load_str}".strip()


def _schedule_timer(
    seconds: int,
    label: str,
    on_done: Optional[Callable[[str], None]] = None,
) -> None:
    def _worker() -> None:
        time.sleep(max(1, seconds))
        msg = f"Zamanlayıcı doldu: {label}"
        _notify_macos("Korteks Zamanlayıcı", msg)
        if on_done:
            try:
                on_done(msg)
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True, name="korteks-timer").start()


def try_instant_command(
    raw_text: str,
    on_timer_done: Optional[Callable[[str], None]] = None,
) -> Optional[Dict[str, Any]]:
    """Attempts to match & execute a fast local macOS command.

    Returns dict {"handled": True, "reply": str, "action": str, "meta": dict}
    or None if the request should be forwarded to AI / Pilot.
    """
    text = _normalize(raw_text)
    if not text:
        return None

    # 1. Time / Date
    if re.fullmatch(r"(saat kaç|saat kac|what time is it|time)", text):
        now = datetime.datetime.now().strftime("%H:%M")
        return {"handled": True, "action": "time", "reply": f"Saat şu an {now}."}

    if re.fullmatch(r"(bugün ayın kaçı|tarih ne|bugün günlerden ne|what date is it|date)", text):
        now = datetime.datetime.now()
        days = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
        months = [
            "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
            "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
        ]
        reply = f"Bugün {now.day} {months[now.month - 1]} {now.year}, {days[now.weekday()]}."
        return {"handled": True, "action": "date", "reply": reply}

    # 2. Volume control
    m_vol = re.search(r"(?:sesi|ses|volume)\s*(?:yüzde|%)?\s*(\d{1,3})\s*(?:yap|olsun|ayarla)?$", text)
    if m_vol:
        lvl = max(0, min(100, int(m_vol.group(1))))
        _osascript(f"set volume output volume {lvl}")
        return {"handled": True, "action": "volume_set", "reply": f"Ses düzeyi %{lvl} yapıldı.", "meta": {"volume": lvl}}

    if re.search(r"^(sesi kapat|sessize al|mute|mute volume)$", text):
        _osascript("set volume with output muted")
        return {"handled": True, "action": "volume_mute", "reply": "Ses kapatıldı."}

    if re.search(r"^(sesi aç|sesi ac|sessizden çık|unmute)$", text):
        _osascript("set volume without output muted")
        return {"handled": True, "action": "volume_unmute", "reply": "Ses açıldı."}

    if re.search(r"^(sesi artır|sesi arttır|sesi yükselt|volume up)$", text):
        _osascript("set volume output volume ((output volume of (get volume settings)) + 15)")
        return {"handled": True, "action": "volume_up", "reply": "Ses yükseltildi."}

    if re.search(r"^(sesi kıs|sesi kis|sesi azalt|volume down)$", text):
        _osascript("set volume output volume ((output volume of (get volume settings)) - 15)")
        return {"handled": True, "action": "volume_down", "reply": "Ses kısıldı."}

    # 3. Media playback (Spotify / Music)
    if re.search(r"^(müziği durdur|müziği duraklat|şarkıyı durdur|pause music|pause)$", text):
        _osascript(
            'if application "Spotify" is running then tell application "Spotify" to pause\n'
            'if application "Music" is running then tell application "Music" to pause'
        )
        return {"handled": True, "action": "media_pause", "reply": "Müzik duraklatıldı."}

    if re.search(r"apple\s*m(?:u|ü)zi[ck].*(?:başlat|baslat|oynat|çal|cal|aç|ac)", text):
        _osascript('tell application "Music" to activate\ntell application "Music" to play')
        return {"handled": True, "action": "apple_music_play", "reply": "Apple Music başlatıldı."}

    if re.search(r"spotify.*(?:başlat|baslat|oynat|çal|cal)", text):
        _osascript('tell application "Spotify" to activate\ntell application "Spotify" to play')
        return {"handled": True, "action": "spotify_play", "reply": "Spotify başlatıldı."}

    if re.search(r"^(müziği oynat|müziği başlat|müziği devam ettir|müzik başlat|müzik çal|play music|resume music)$", text):
        _osascript(
            'if application "Spotify" is running then tell application "Spotify" to play\n'
            'if application "Music" is running then tell application "Music" to play'
        )
        return {"handled": True, "action": "media_play", "reply": "Müzik devam ediyor."}

    if re.search(r"^(sonraki şarkı|sonraki parça|next song|next track)$", text):
        _osascript(
            'if application "Spotify" is running then tell application "Spotify" to next track\n'
            'if application "Music" is running then tell application "Music" to next track'
        )
        return {"handled": True, "action": "media_next", "reply": "Sonraki parçaya geçildi."}

    if re.search(r"^(önceki şarkı|önceki parça|previous song|previous track)$", text):
        _osascript(
            'if application "Spotify" is running then tell application "Spotify" to previous track\n'
            'if application "Music" is running then tell application "Music" to previous track'
        )
        return {"handled": True, "action": "media_prev", "reply": "Önceki parçaya dönüldü."}

    # 4. Window control (minimize / hide all / show desktop) & Screen lock
    if re.search(r"(bütün|tüm|hepsini).*(minimize|küçült|kucult|gizle|kapat)|masaüstünü göster|masaustunu goster|hide all|minimize all", text):
        _osascript(
            'tell application "System Events"\n'
            '  set visible of every process whose visible is true and name is not "Korteks" and name is not "Finder" to false\n'
            'end tell'
        )
        return {"handled": True, "action": "hide_all_windows", "reply": "Tüm pencereler gizlendi."}

    if re.search(r"^(pencereyi küçült|pencereyi kucult|bunu küçült|minimize window|minimize)$", text):
        _osascript('tell application "System Events" to keystroke "m" using command down')
        return {"handled": True, "action": "minimize_window", "reply": "Aktif pencere küçültüldü."}

    if re.search(r"^(ekranı kilitle|ekrani kilitle|bilgisayarı kilitle|lock screen|lock mac)$", text):
        subprocess.Popen(
            ["/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession", "-suspend"]
        )
        return {"handled": True, "action": "lock_screen", "reply": "Ekran kilitleniyor."}

    # 5. Battery & System status
    if re.search(r"^(pil durumu|şarjım kaç|sarjim kac|batarya durumu|battery|battery status)$", text):
        return {"handled": True, "action": "battery", "reply": _battery_status()}

    if re.search(r"^(sistem durumu|pc durumu|mac durumu|system status)$", text):
        return {"handled": True, "action": "system_status", "reply": _system_status()}

    # 6. Quick timer ("5 dakika zamanlayıcı kur", "30 saniye say", "timer 2 minutes")
    m_timer = re.search(
        r"(\d+)\s*(saniye|sn|dakika|dk|saat|seconds?|mins?|minutes?|hours?)\s*(?:sonra|için|zamanlayıcı|sayaç|timer|hatırlat|say)?",
        text,
    )
    if m_timer and any(k in text for k in ("zamanlayıcı", "sayaç", "say", "timer", "hatırlat", "alarm")):
        amount = int(m_timer.group(1))
        unit = m_timer.group(2)
        mult = 1
        unit_label = "saniye"
        if unit.startswith(("dak", "dk", "min")):
            mult = 60
            unit_label = "dakika"
        elif unit.startswith(("saat", "hour")):
            mult = 3600
            unit_label = "saat"
        secs = max(1, min(amount * mult, 86400))
        label = f"{amount} {unit_label}"
        _schedule_timer(secs, label, on_done=on_timer_done)
        return {
            "handled": True,
            "action": "timer_set",
            "reply": f"{label} zamanlayıcı kuruldu.",
            "meta": {"seconds": secs, "label": label},
        }

    # 7. Open application ("Spotify'ı aç", "Hesap Makinesi aç", "open Safari")
    m_open_tr = re.match(r"^(.+?)(?:'?[ıiuü]?n?[ıiuü])?\s+(?:uygulamasını\s+)?aç$", text)
    m_open_en = re.match(r"^open\s+(.+)$", text)
    target_raw = (m_open_tr.group(1) if m_open_tr else (m_open_en.group(1) if m_open_en else "")).strip()
    if target_raw and len(target_raw.split()) <= 3:
        # Don't intercept Pilot/Live mode toggles or URLs meant for multi-step tasks
        if not any(w in target_raw for w in ("pilot", "live", "canlı", "mod", "ve ", "and ")):
            app_name = APP_ALIASES.get(target_raw)
            if not app_name and re.fullmatch(r"[a-z0-9 ._-]+", target_raw):
                app_name = target_raw.title()
            if app_name:
                proc = subprocess.run(["/usr/bin/open", "-a", app_name], capture_output=True, text=True)
                if proc.returncode == 0:
                    return {
                        "handled": True,
                        "action": "open_app",
                        "reply": f"{app_name} açıldı.",
                        "meta": {"app": app_name},
                    }

    return None
