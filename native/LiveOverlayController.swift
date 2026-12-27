import Cocoa
import WebKit

/// Custom floating panel that accepts key input when clicked without forcing the main app window forward.
final class LiveCapsulePanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Click-through, always-on-top status pill rendered at the top-center of the screen during Pilot runs.
final class PilotStatusPillView: NSView {
    var status: String = "working" { didSet { needsDisplay = true } }
    var step: Int = 0 { didSet { needsDisplay = true } }
    var label: String = "" { didSet { needsDisplay = true } }
    var themeAccent: NSColor = NSColor(srgbRed: 0.90, green: 0.66, blue: 0.24, alpha: 1.0) { didSet { needsDisplay = true } }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 1, dy: 1), xRadius: bounds.height / 2, yRadius: bounds.height / 2)
        NSColor(srgbRed: 0.06, green: 0.07, blue: 0.09, alpha: 0.90).setFill()
        path.fill()

        let accent: NSColor
        switch status {
        case "done":
            accent = NSColor(srgbRed: 0.18, green: 0.90, blue: 0.62, alpha: 1.0)
        case "waiting", "stopped":
            accent = themeAccent.withAlphaComponent(0.75)
        default:
            accent = themeAccent
        }
        accent.withAlphaComponent(0.75).setStroke()
        path.lineWidth = 1.4
        path.stroke()

        // Glowing indicator dot
        let dotRect = NSRect(x: 14, y: (bounds.height - 10) / 2, width: 10, height: 10)
        accent.setFill()
        NSBezierPath(ovalIn: dotRect).fill()

        // Title + step + label
        let text = "PILOT  ·  ADIM \(step)" + (label.isEmpty ? "" : "  ·  \(label)")
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .semibold),
            .foregroundColor: NSColor(white: 0.95, alpha: 1.0),
        ]
        let str = NSAttributedString(string: text, attributes: attrs)
        str.draw(at: NSPoint(x: 32, y: (bounds.height - 14) / 2))

        // Right-side ESC×2 hint
        if status == "working" {
            let hintAttrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: 9.5, weight: .bold),
                .foregroundColor: NSColor(white: 0.68, alpha: 1.0),
            ]
            let hint = NSAttributedString(string: "ESC×2", attributes: hintAttrs)
            let sz = hint.size()
            hint.draw(at: NSPoint(x: bounds.width - sz.width - 14, y: (bounds.height - sz.height) / 2))
        }
    }
}

/// Click-through, always-on-top AI reticle cursor showing where Pilot is acting.
final class PilotCursorView: NSView {
    var actionLabel: String = "" { didSet { needsDisplay = true } }
    var themeAccent: NSColor = NSColor(srgbRed: 0.90, green: 0.66, blue: 0.24, alpha: 1.0) { didSet { needsDisplay = true } }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let accent = themeAccent.withAlphaComponent(0.95)
        let center = NSPoint(x: 24, y: bounds.height - 24)

        // Outer halo
        accent.withAlphaComponent(0.22).setFill()
        NSBezierPath(ovalIn: NSRect(x: center.x - 16, y: center.y - 16, width: 32, height: 32)).fill()

        // Crisp reticle ring
        accent.setStroke()
        let ring = NSBezierPath(ovalIn: NSRect(x: center.x - 10, y: center.y - 10, width: 20, height: 20))
        ring.lineWidth = 2.0
        ring.stroke()

        // Center dot
        NSColor.white.setFill()
        NSBezierPath(ovalIn: NSRect(x: center.x - 3, y: center.y - 3, width: 6, height: 6)).fill()

        if !actionLabel.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: 10.5, weight: .semibold),
                .foregroundColor: NSColor.white,
            ]
            let s = NSAttributedString(string: actionLabel, attributes: attrs)
            let sz = s.size()
            let chipRect = NSRect(x: center.x + 16, y: center.y - sz.height / 2 - 4, width: min(210, sz.width + 14), height: sz.height + 8)
            let chip = NSBezierPath(roundedRect: chipRect, xRadius: 7, yRadius: 7)
            NSColor(srgbRed: 0.08, green: 0.09, blue: 0.12, alpha: 0.90).setFill()
            chip.fill()
            accent.withAlphaComponent(0.75).setStroke()
            chip.lineWidth = 1.0
            chip.stroke()
            s.draw(in: chipRect.insetBy(dx: 7, dy: 4))
        }
    }
}

final class LiveOverlayController {
    private let liveURL = URL(string: "http://127.0.0.1:8765/live")!
    private weak var mainWindow: NSWindow?
    private weak var messageHandler: WKScriptMessageHandler?
    var ensureBackend: ((@escaping () -> Void) -> Void)?
    var onExitLive: (() -> Void)?

    private(set) var isLiveMode = false
    private var livePanel: LiveCapsulePanel?
    private(set) var liveWebView: WKWebView?

    private var pillWindow: NSPanel?
    private var pillView: PilotStatusPillView?
    private var pillHideTimer: Timer?

    private var cursorWindow: NSPanel?
    private var cursorView: PilotCursorView?
    private var cursorHideTimer: Timer?
    private var currentAccent: NSColor = NSColor(srgbRed: 0.90, green: 0.66, blue: 0.24, alpha: 1.0)

    private var globalHotkeyMonitor: Any?
    private var localHotkeyMonitor: Any?

    init(mainWindow: NSWindow, messageHandler: WKScriptMessageHandler) {
        self.mainWindow = mainWindow
        self.messageHandler = messageHandler
        installHotkeys()
    }

    deinit {
        if let m = globalHotkeyMonitor { NSEvent.removeMonitor(m) }
        if let m = localHotkeyMonitor { NSEvent.removeMonitor(m) }
    }

    private func installHotkeys() {
        // Option + Space toggles Live Mode from anywhere
        let handleKey: (NSEvent) -> Bool = { [weak self] ev in
            guard ev.keyCode == 49 else { return false } // Space
            let flags = ev.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if flags == .option {
                DispatchQueue.main.async { self?.toggleLiveMode() }
                return true
            }
            return false
        }
        globalHotkeyMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { ev in
            _ = handleKey(ev)
        }
        localHotkeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { ev in
            return handleKey(ev) ? nil : ev
        }
    }

    func setThemeAccent(_ color: NSColor) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.currentAccent = color
            self.pillView?.themeAccent = color
            self.cursorView?.themeAccent = color
        }
    }

    func toggleLiveMode() {
        if isLiveMode {
            exitLiveMode()
        } else {
            enterLiveMode()
        }
    }

    private func hasLiveApiKey() -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = [
            "\(home)/.korteks/live-keys.json",
            "\(home)/.gemini/config/skills/jarvis-brain/resources/live-keys.json",
        ]
        for p in candidates {
            if let data = try? Data(contentsOf: URL(fileURLWithPath: p)),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let key = obj["apiKey"] as? String,
               !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return true
            }
        }
        return false
    }

    func enterLiveMode() {
        if !hasLiveApiKey() {
            mainWindow?.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            if let mainWV = mainWindow?.contentView?.subviews.first(where: { $0 is WKWebView }) as? WKWebView {
                mainWV.evaluateJavaScript(
                    "window.__jarvisRequireLiveApiKey && window.__jarvisRequireLiveApiKey('Live Mod için önce Ayarlar\\'dan ücretsiz bir API anahtarı ekle.');",
                    completionHandler: nil
                )
            }
            return
        }
        let openPanel = { [weak self] in
            guard let self = self else { return }
            self.ensureLivePanel()
            self.isLiveMode = true
            self.mainWindow?.orderOut(nil)
            if let panel = self.livePanel {
                panel.orderFrontRegardless()
                if let wv = self.liveWebView {
                    var req = URLRequest(url: self.liveURL)
                    req.cachePolicy = .reloadIgnoringLocalCacheData
                    if wv.url == nil {
                        wv.load(req)
                    } else {
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                            wv.evaluateJavaScript("window.__jarvisLiveEntered && window.__jarvisLiveEntered();", completionHandler: nil)
                        }
                    }
                }
            }
        }
        if let ensure = ensureBackend {
            ensure(openPanel)
        } else {
            openPanel()
        }
    }

    func exitLiveMode() {
        isLiveMode = false
        livePanel?.orderOut(nil)
        hidePilotOverlays()
        onExitLive?()
        mainWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func sendJS(_ js: String) {
        DispatchQueue.main.async { [weak self] in
            self?.liveWebView?.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    func dragLivePanel() {
        if let ev = NSApp.currentEvent {
            livePanel?.performDrag(with: ev)
        }
    }

    func resizeLivePanel(width: CGFloat, height: CGFloat) {
        guard let panel = livePanel else { return }
        let w = max(360, min(540, width))
        let h = max(68, min(360, height))
        let old = panel.frame
        // Anchor to top edge so expanding drawer drops downward cleanly
        let newY = old.maxY - h
        let newFrame = NSRect(x: old.origin.x, y: newY, width: w, height: h)
        panel.setFrame(newFrame, display: true, animate: true)
    }

    private func ensureLivePanel() {
        if livePanel != nil { return }
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w: CGFloat = 448
        let h: CGFloat = 72
        let x = screenFrame.midX - w / 2
        let y = screenFrame.maxY - h - 22

        let panel = LiveCapsulePanel(
            contentRect: NSRect(x: x, y: y, width: w, height: h),
            styleMask: [.borderless, .nonactivatingPanel, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isMovableByWindowBackground = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.hidesOnDeactivate = false

        let cc = WKUserContentController()
        if let mh = messageHandler {
            cc.add(mh, name: "liveControl")
            cc.add(mh, name: "voiceControl")
            cc.add(mh, name: "windowControl")
        }
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.userContentController = cc

        let wv = WKWebView(frame: panel.contentView!.bounds, configuration: cfg)
        wv.autoresizingMask = [.width, .height]
        wv.setValue(false, forKey: "drawsBackground")
        panel.contentView?.addSubview(wv)

        var req = URLRequest(url: liveURL)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        wv.load(req)

        livePanel = panel
        liveWebView = wv
    }

    // MARK: - Pilot Top Status Pill & Click-Through AI Cursor

    func updatePilotPill(visible: Bool, status: String, step: Int, label: String, autoHideMs: Int = 0) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.pillHideTimer?.invalidate()
            self.pillHideTimer = nil
            if !visible {
                self.pillWindow?.orderOut(nil)
                self.cursorWindow?.orderOut(nil)
                return
            }
            if self.pillWindow == nil {
                let sf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
                let pw: CGFloat = 420
                let ph: CGFloat = 34
                let rect = NSRect(x: sf.midX - pw / 2, y: sf.maxY - ph - 8, width: pw, height: ph)
                let win = NSPanel(
                    contentRect: rect,
                    styleMask: [.borderless, .nonactivatingPanel],
                    backing: .buffered,
                    defer: false
                )
                win.level = .statusBar
                win.isOpaque = false
                win.backgroundColor = .clear
                win.hasShadow = true
                win.ignoresMouseEvents = true
                win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
                let pv = PilotStatusPillView(frame: NSRect(x: 0, y: 0, width: pw, height: ph))
                win.contentView = pv
                self.pillWindow = win
                self.pillView = pv
            }
            self.pillView?.themeAccent = self.currentAccent
            self.pillView?.status = status
            self.pillView?.step = step
            self.pillView?.label = label
            self.pillWindow?.orderFrontRegardless()

            if autoHideMs > 0 {
                self.pillHideTimer = Timer.scheduledTimer(withTimeInterval: Double(autoHideMs) / 1000.0, repeats: false) { [weak self] _ in
                    self?.hidePilotOverlays()
                }
            }
        }
    }

    /// Moves the click-through AI cursor overlay to macOS screen coordinates (top-left origin from CGEvent/AXUIElement).
    func showPilotCursor(screenX: CGFloat, screenY: CGFloat, label: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.cursorHideTimer?.invalidate()
            let primaryH = NSScreen.screens.first?.frame.height ?? 900
            let cw: CGFloat = 260
            let ch: CGFloat = 48
            // Convert top-left CG coords -> AppKit bottom-left coords; reticle center is at (24, ch - 24)
            let appKitX = screenX - 24
            let appKitY = (primaryH - screenY) - (ch - 24)
            let target = NSRect(x: appKitX, y: appKitY, width: cw, height: ch)

            if self.cursorWindow == nil {
                let win = NSPanel(
                    contentRect: target,
                    styleMask: [.borderless, .nonactivatingPanel],
                    backing: .buffered,
                    defer: false
                )
                win.level = .screenSaver
                win.isOpaque = false
                win.backgroundColor = .clear
                win.hasShadow = false
                win.ignoresMouseEvents = true
                win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
                let cv = PilotCursorView(frame: NSRect(x: 0, y: 0, width: cw, height: ch))
                win.contentView = cv
                self.cursorWindow = win
                self.cursorView = cv
            }
            self.cursorView?.themeAccent = self.currentAccent
            self.cursorView?.actionLabel = label
            self.cursorWindow?.setFrame(target, display: true, animate: false)
            self.cursorWindow?.orderFrontRegardless()

            self.cursorHideTimer = Timer.scheduledTimer(withTimeInterval: 2.2, repeats: false) { [weak self] _ in
                self?.cursorWindow?.orderOut(nil)
            }
        }
    }

    func hidePilotOverlays() {
        DispatchQueue.main.async { [weak self] in
            self?.pillWindow?.orderOut(nil)
            self?.cursorWindow?.orderOut(nil)
        }
    }
}
