/* ==========================================================================
   Korteks — Modular Iron HUD Runtime (iron-hud.js)
   Provides shared holographic reticle layers, minimal SVG icon set,
   fluid cursor halo parallax, and gentle Web Audio API UI micro-sounds.
   ========================================================================== */
(() => {
  const ICONS = {
    orbit: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><ellipse cx="12" cy="12" rx="10" ry="4.6" transform="rotate(-24 12 12)"/></svg>`,
    live: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 12h3l2.2-6 4.4 12L16 12h4"/></svg>`,
    code: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14"/></svg>`,
    model: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/></svg>`,
    history: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/></svg>`,
    settings: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1L7 17M17 7l2.1-2.1"/></svg>`,
    mic: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>`,
    send: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 12l16-8-5 16-3.5-6L4 12z"/></svg>`,
    save: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M5 4h11l3 3v13H5z"/><path d="M8 4v5h8V4M8 20v-6h8v6"/></svg>`,
    refresh: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 5v6h-6"/></svg>`,
    plus: `<svg class="khud-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 5v14M5 12h14"/></svg>`,
  };

  let audioCtx = null;
  let sfxEnabled = true;
  let currentTheme = "";
  let mounted = false;
  let lastHoverAt = 0;

  function ensureAudio() {
    if (!sfxEnabled) return null;
    try {
      if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        audioCtx = new AC();
      }
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      return audioCtx;
    } catch {
      return null;
    }
  }

  function tone(freqStart, freqEnd, duration, gainPeak = 0.032, type = "sine", delay = 0) {
    if (!sfxEnabled || currentTheme !== "iron-hud") return;
    const ac = ensureAudio();
    if (!ac) return;
    try {
      const now = ac.currentTime + delay;
      const osc = ac.createOscillator();
      const gain = ac.createGain();
      const filter = ac.createBiquadFilter();

      filter.type = "lowpass";
      filter.frequency.setValueAtTime(2600, now);

      osc.type = type;
      osc.frequency.setValueAtTime(freqStart, now);
      if (freqEnd !== freqStart) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(40, freqEnd), now + duration);
      }

      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(gainPeak, now + Math.min(0.014, duration * 0.28));
      gain.gain.exponentialRampToValueAtTime(0.0001, now + duration);

      osc.connect(filter);
      filter.connect(gain);
      gain.connect(ac.destination);

      osc.start(now);
      osc.stop(now + duration + 0.02);
    } catch {
      /* Audio playback is optional */
    }
  }

  const sfx = {
    boot() {
      tone(294, 588, 0.26, 0.028, "sine", 0.0);
      tone(440, 880, 0.30, 0.022, "triangle", 0.05);
      tone(660, 990, 0.28, 0.016, "sine", 0.11);
    },
    click() {
      tone(740, 1180, 0.055, 0.022, "triangle", 0);
    },
    hover() {
      const now = performance.now();
      if (now - lastHoverAt < 90) return;
      lastHoverAt = now;
      tone(520, 620, 0.028, 0.007, "sine", 0);
    },
    panelOpen() {
      tone(320, 690, 0.16, 0.022, "sine", 0);
      tone(640, 980, 0.14, 0.012, "triangle", 0.03);
    },
    panelClose() {
      tone(620, 280, 0.14, 0.018, "sine", 0);
    },
    confirm() {
      tone(523.25, 523.25, 0.09, 0.022, "sine", 0);
      tone(783.99, 783.99, 0.14, 0.024, "sine", 0.065);
    },
  };

  function buildArcSvg() {
    return `
      <svg class="khud-arc-center" viewBox="0 0 400 400" fill="none" aria-hidden="true">
        <defs>
          <linearGradient id="khudGradCyan" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stop-color="#38f2ff" stop-opacity="0.9"/>
            <stop offset="55%" stop-color="#38f2ff" stop-opacity="0.18"/>
            <stop offset="100%" stop-color="#ff9f43" stop-opacity="0.65"/>
          </linearGradient>
        </defs>
        <g class="khud-ring-cw">
          <circle cx="200" cy="200" r="186" stroke="url(#khudGradCyan)" stroke-width="1" stroke-dasharray="18 10 4 10" opacity="0.65"/>
          <circle cx="200" cy="200" r="168" stroke="#38f2ff" stroke-width="1.2" stroke-dasharray="92 48 26 44" opacity="0.45"/>
        </g>
        <g class="khud-ring-ccw">
          <circle cx="200" cy="200" r="144" stroke="#38f2ff" stroke-width="0.9" stroke-dasharray="6 14" opacity="0.55"/>
          <path d="M 200 46 A 154 154 0 0 1 334 126" stroke="#ff9f43" stroke-width="2" stroke-linecap="round" opacity="0.55"/>
          <path d="M 200 354 A 154 154 0 0 1 66 274" stroke="#38f2ff" stroke-width="2" stroke-linecap="round" opacity="0.55"/>
        </g>
        <g class="khud-ring-pulse">
          <circle cx="200" cy="200" r="96" stroke="#38f2ff" stroke-width="0.8" stroke-dasharray="40 28" opacity="0.42"/>
          <line x1="200" y1="8" x2="200" y2="26" stroke="#38f2ff" stroke-width="1.4" opacity="0.55"/>
          <line x1="200" y1="374" x2="200" y2="392" stroke="#38f2ff" stroke-width="1.4" opacity="0.55"/>
          <line x1="8" y1="200" x2="26" y2="200" stroke="#38f2ff" stroke-width="1.4" opacity="0.55"/>
          <line x1="374" y1="200" x2="392" y2="200" stroke="#38f2ff" stroke-width="1.4" opacity="0.55"/>
        </g>
      </svg>
    `;
  }

  function injectIcons(mode) {
    const map = mode === "editor"
      ? [
          ["edNewBtn", "plus", "+ Yeni"],
          ["edRefreshBtn", "refresh", ""],
          ["edSaveBtn", "save", "Kaydet"],
        ]
      : [
          ["orbitBtn", "orbit", "Orbit"],
          ["liveBtn", "live", "Canlı"],
          ["modelBtn", "model", "Model"],
          ["editorBtn", "code", "Kod"],
          ["historyBtn", "history", "Geçmiş"],
          ["settingsBtn", "settings", "Ayarlar"],
          ["micBtn", "mic", "Mic"],
          ["runBtn", "send", "Çalıştır"],
        ];

    map.forEach(([id, iconKey, label]) => {
      const el = document.getElementById(id);
      if (!el || el.dataset.khudIcon) return;
      el.dataset.khudIcon = iconKey;
      el.innerHTML = label ? `${ICONS[iconKey]}<span>${label}</span>` : ICONS[iconKey];
    });
  }

  function bindUiSounds() {
    document.addEventListener("pointerdown", (e) => {
      if (currentTheme !== "iron-hud") return;
      if (e.target.closest("button, .theme-card, .tree-file, .dir-item, .ins-chip, .hist-title")) {
        sfx.click();
      }
    }, { passive: true });

    document.addEventListener("pointerover", (e) => {
      if (currentTheme !== "iron-hud") return;
      if (e.target.closest(".ctrl-btn, .cmd-btn, .flt, .btn, .theme-card")) {
        sfx.hover();
      }
    }, { passive: true });
  }

  function bindCursorGlow() {
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const glow = document.createElement("div");
    glow.className = "khud-cursor-glow";
    document.body.appendChild(glow);

    let tx = -999, ty = -999, cx = -999, cy = -999, raf = 0;
    function tick() {
      cx += (tx - cx) * 0.14;
      cy += (ty - cy) * 0.14;
      glow.style.transform = `translate3d(${cx - 170}px, ${cy - 170}px, 0)`;
      if (Math.abs(tx - cx) > 0.4 || Math.abs(ty - cy) > 0.4) {
        raf = requestAnimationFrame(tick);
      } else {
        raf = 0;
      }
    }
    window.addEventListener("pointermove", (e) => {
      if (currentTheme !== "iron-hud") return;
      tx = e.clientX;
      ty = e.clientY;
      if (!raf) raf = requestAnimationFrame(tick);
    }, { passive: true });
  }

  function bindPanelSync() {
    const selectors = ".inspector, .settings-panel, .history-panel, .editor-panel, .live-panel, .model-panel";
    const panels = document.querySelectorAll(selectors);
    if (!panels.length || typeof MutationObserver === "undefined") return;
    let lastOpenAt = 0;
    const obs = new MutationObserver((mutations) => {
      if (currentTheme !== "iron-hud") return;
      for (const m of mutations) {
        if (m.attributeName !== "class") continue;
        const el = m.target;
        const isOpen = el.classList.contains("open");
        const wasOpen = Boolean(m.oldValue && m.oldValue.split(/\s+/).includes("open"));
        if (isOpen === wasOpen) continue;
        const now = performance.now();
        if (now - lastOpenAt < 80) continue;
        lastOpenAt = now;
        if (isOpen) sfx.panelOpen();
        else sfx.panelClose();
      }
    });
    panels.forEach((p) => obs.observe(p, { attributes: true, attributeOldValue: true, attributeFilter: ["class"] }));
  }

  function mount(mode = "main") {
    if (mounted) return;
    mounted = true;

    if (mode === "editor") {
      document.body.classList.add("khud-editor");
      const chrome = document.createElement("div");
      chrome.className = "khud-editor-chrome";
      chrome.innerHTML = `
        <div class="khud-flow-line top"></div>
        <div class="khud-flow-line bottom"></div>
      `;
      document.body.appendChild(chrome);
    } else {
      const layer = document.createElement("div");
      layer.className = "khud-layer";
      layer.innerHTML = `
        ${buildArcSvg()}
        <div class="khud-flow-line top"></div>
        <div class="khud-flow-line bottom"></div>
      `;
      document.body.appendChild(layer);

      const scan = document.createElement("div");
      scan.className = "khud-scan-beam";
      document.body.appendChild(scan);
      bindCursorGlow();
    }

    injectIcons(mode);
    bindUiSounds();
    if (mode !== "editor") bindPanelSync();
  }

  function setEnabled(enabled) {
    sfxEnabled = Boolean(enabled);
  }

  function syncTheme(theme, options = {}) {
    const prev = currentTheme;
    currentTheme = String(theme || "");
    const active = currentTheme === "iron-hud";
    document.body.classList.toggle("iron-hud", active);
    document.documentElement.dataset.theme = currentTheme || "obsidian";

    if (active && prev !== "iron-hud") {
      document.body.classList.add("khud-booting");
      setTimeout(() => document.body.classList.remove("khud-booting"), 720);
      if (options.silent !== true) {
        sfx.boot();
      }
    }
  }

  window.KorteksHUD = {
    icons: ICONS,
    sfx,
    mount,
    syncTheme,
    setEnabled,
  };
})();
