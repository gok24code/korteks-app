import ApplicationServices
import Cocoa
import Foundation

/// Native macOS Pilot Bridge:
/// - Connects to Korteks Python backend SSE RPC stream (/api/pilot/bridge)
/// - Reads active window Accessibility tree (AXUIElement) while blocking password fields
/// - Executes CGEvent clicks, typing, shortcuts, and scrolling
/// - Watches global ESCx2 and user mouse movement (>42px) kill-switches
final class MacPilotBridge: NSObject, URLSessionDataDelegate {
    private let bridgeURL = URL(string: "http://127.0.0.1:8765/api/pilot/bridge")!
    private let resultURL = URL(string: "http://127.0.0.1:8765/api/pilot/bridge/result")!
    private let killURL = URL(string: "http://127.0.0.1:8765/api/pilot/killswitch")!

    private weak var overlay: LiveOverlayController?
    private var session: URLSession?
    private var dataTask: URLSessionDataTask?
    private var sseBuffer = ""
    private var started = false

    // Kill-switch state
    private var pilotActive = false
    private var escTimes: [TimeInterval] = []
    private var lastProgrammaticPoint: CGPoint?
    private var ignoreMouseUntil: TimeInterval = 0
    private var escMonitor: Any?
    private var mouseMonitor: Any?

    private let interactiveRoles: Set<String> = [
        "AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField",
        "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
        "AXComboBox", "AXTab", "AXStaticText", "AXSlider", "AXToolbar", "AXCell",
    ]

    init(overlay: LiveOverlayController) {
        self.overlay = overlay
        super.init()
    }

    func start() {
        guard !started else { return }
        started = true
        installKillSwitchMonitors()
        connectSSE()
    }

    func stop() {
        started = false
        pilotActive = false
        lastProgrammaticPoint = nil
        dataTask?.cancel()
        dataTask = nil
        session?.invalidateAndCancel()
        session = nil
        sseBuffer = ""
        if let m = escMonitor { NSEvent.removeMonitor(m); escMonitor = nil }
        if let m = mouseMonitor { NSEvent.removeMonitor(m); mouseMonitor = nil }
    }

    private func installKillSwitchMonitors() {
        // Double Escape within 0.85s stops Pilot immediately
        escMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] ev in
            guard let self = self, self.pilotActive, ev.keyCode == 53 else { return }
            let now = CFAbsoluteTimeGetCurrent()
            self.escTimes = self.escTimes.filter { now - $0 < 0.85 }
            self.escTimes.append(now)
            if self.escTimes.count >= 2 {
                self.escTimes.removeAll()
                self.triggerKillSwitch(reason: "ESC×2 ile acil durduruldu")
            }
        }
        // User moving the mouse > 42px from Pilot's last programmatic position stops Pilot
        mouseMonitor = NSEvent.addGlobalMonitorForEvents(matching: .mouseMoved) { [weak self] _ in
            guard let self = self, self.pilotActive else { return }
            let now = CFAbsoluteTimeGetCurrent()
            if now < self.ignoreMouseUntil { return }
            guard let expected = self.lastProgrammaticPoint else { return }
            let cur = CGEvent(source: nil)?.location ?? expected
            let dist = hypot(cur.x - expected.x, cur.y - expected.y)
            if dist > 42.0 {
                self.lastProgrammaticPoint = nil
                self.triggerKillSwitch(reason: "Kullanıcı fareyi hareket ettirdiği için durduruldu")
            }
        }
    }

    private func triggerKillSwitch(reason: String) {
        pilotActive = false
        overlay?.hidePilotOverlays()
        var req = URLRequest(url: killURL)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["reason": reason])
        URLSession.shared.dataTask(with: req).resume()
    }

    // MARK: - SSE RPC Connection

    private func connectSSE() {
        guard started else { return }
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = TimeInterval(INT_MAX)
        cfg.timeoutIntervalForResource = TimeInterval(INT_MAX)
        let sess = URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
        session = sess
        var req = URLRequest(url: bridgeURL)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let task = sess.dataTask(with: req)
        dataTask = task
        task.resume()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        sseBuffer += chunk
        while let range = sseBuffer.range(of: "\n\n") {
            let block = String(sseBuffer[..<range.lowerBound])
            sseBuffer.removeSubrange(sseBuffer.startIndex..<range.upperBound)
            handleSSEBlock(block)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard started else { return }
        DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { [weak self] in
            self?.connectSSE()
        }
    }

    private func handleSSEBlock(_ block: String) {
        var eventName = ""
        var dataStr = ""
        for line in block.split(separator: "\n") {
            if line.hasPrefix("event:") {
                eventName = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            } else if line.hasPrefix("data:") {
                dataStr += line.dropFirst(5).trimmingCharacters(in: .whitespaces)
            }
        }
        guard eventName == "rpc",
              let raw = dataStr.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: raw) as? [String: Any],
              let op = obj["op"] as? String else { return }
        let reqId = (obj["id"] as? String) ?? ""
        let args = (obj["args"] as? [String: Any]) ?? [:]
        executeRPC(id: reqId, op: op, args: args)
    }

    private func sendResult(id: String, result: [String: Any]) {
        guard !id.isEmpty else { return }
        var req = URLRequest(url: resultURL)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["id": id, "result": result])
        URLSession.shared.dataTask(with: req).resume()
    }

    private func executeRPC(id: String, op: String, args: [String: Any]) {
        switch op {
        case "pilot_overlay":
            let visible = (args["visible"] as? Bool) ?? false
            let status = (args["status"] as? String) ?? "working"
            let step = (args["step"] as? Int) ?? 0
            let label = (args["label"] as? String) ?? ""
            let autoHideMs = (args["autoHideMs"] as? Int) ?? 0
            pilotActive = visible && (status == "working" || status == "waiting")
            if !pilotActive { lastProgrammaticPoint = nil }
            overlay?.updatePilotPill(visible: visible, status: status, step: step, label: label, autoHideMs: autoHideMs)
            sendResult(id: id, result: ["ok": true])

        case "check_permissions":
            let prompt = (args["prompt"] as? Bool) ?? false
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: prompt] as CFDictionary
            let trusted = AXIsProcessTrustedWithOptions(opts)
            if !trusted && prompt {
                DispatchQueue.main.async {
                    if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
            sendResult(id: id, result: ["ok": true, "trusted": trusted])

        case "inspect_screen":
            let res = inspectFrontmostWindow()
            sendResult(id: id, result: res)

        case "capture_screen":
            let prompt = (args["prompt"] as? Bool) ?? true
            let res = captureScreenSnapshot(promptIfNeeded: prompt)
            sendResult(id: id, result: res)

        case "open":
            let target = (args["text"] as? String) ?? ""
            let res = openTarget(target)
            sendResult(id: id, result: res)

        case "click":
            let x = (args["x"] as? NSNumber)?.doubleValue ?? 0
            let y = (args["y"] as? NSNumber)?.doubleValue ?? 0
            let dbl = (args["double"] as? Bool) ?? false
            let right = (args["right"] as? Bool) ?? false
            let label = (args["label"] as? String) ?? "Tıkla"
            let res = performClick(x: CGFloat(x), y: CGFloat(y), doubleClick: dbl, rightClick: right, label: label)
            sendResult(id: id, result: res)

        case "type":
            let text = (args["text"] as? String) ?? ""
            let res = performType(text: text)
            sendResult(id: id, result: res)

        case "press":
            let keys = (args["keys"] as? String) ?? ""
            let res = performKeyCombo(keys)
            sendResult(id: id, result: res)

        case "scroll":
            let dir = (args["direction"] as? String) ?? "down"
            let res = performScroll(direction: dir)
            sendResult(id: id, result: res)

        default:
            sendResult(id: id, result: ["ok": false, "error": "Bilinmeyen op: \(op)"])
        }
    }

    // MARK: - Screen Capture (Skydive / Visual Point)

    private func captureScreenSnapshot(promptIfNeeded: Bool) -> [String: Any] {
        let granted = CGPreflightScreenCaptureAccess()
        if !granted {
            if promptIfNeeded {
                _ = CGRequestScreenCaptureAccess()
                DispatchQueue.main.async {
                    if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
            return [
                "ok": false,
                "needsScreenRecording": true,
                "error": "Ekranı görebilmek için macOS Ekran Kaydı izni gerekli (Sistem Ayarları → Ekran Kaydı → Korteks).",
            ]
        }

        let displayId = CGMainDisplayID()
        let logicalW = CGDisplayPixelsWide(displayId)
        let logicalH = CGDisplayPixelsHigh(displayId)
        let rawPath = "/tmp/korteks_vision_\(UUID().uuidString.prefix(8)).jpg"

        let cap = Process()
        cap.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        cap.arguments = ["-x", "-t", "jpg", rawPath]
        do {
            try cap.run()
            cap.waitUntilExit()
        } catch {
            return ["ok": false, "error": "Ekran görüntüsü alınamadı: \(error.localizedDescription)"]
        }
        guard cap.terminationStatus == 0, FileManager.default.fileExists(atPath: rawPath) else {
            return ["ok": false, "error": "Ekran görüntüsü oluşturulamadı."]
        }

        // Downscale to max 1280px wide for fast vision upload
        let sips = Process()
        sips.executableURL = URL(fileURLWithPath: "/usr/bin/sips")
        sips.arguments = ["-Z", "1280", rawPath]
        sips.standardOutput = Pipe()
        sips.standardError = Pipe()
        try? sips.run()
        sips.waitUntilExit()

        return [
            "ok": true,
            "path": rawPath,
            "screenWidth": logicalW,
            "screenHeight": logicalH,
        ]
    }

    // MARK: - Accessibility Tree Reader (AXUIElement)

    private func axString(_ el: AXUIElement, _ attr: String) -> String {
        var val: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(el, attr as CFString, &val)
        guard err == .success, let v = val else { return "" }
        if let s = v as? String { return s }
        if let n = v as? NSNumber { return n.stringValue }
        return ""
    }

    private func axPoint(_ el: AXUIElement) -> CGPoint? {
        var val: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &val) == .success,
              let v = val, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        var pt = CGPoint.zero
        return AXValueGetValue(v as! AXValue, .cgPoint, &pt) ? pt : nil
    }

    private func axSize(_ el: AXUIElement) -> CGSize? {
        var val: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &val) == .success,
              let v = val, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        var sz = CGSize.zero
        return AXValueGetValue(v as! AXValue, .cgSize, &sz) ? sz : nil
    }

    private func isFocusedElementSecure() -> Bool {
        let myPid = ProcessInfo.processInfo.processIdentifier
        if NSWorkspace.shared.frontmostApplication?.processIdentifier == myPid {
            return false
        }
        let sysWide = AXUIElementCreateSystemWide()
        var focused: CFTypeRef?
        if AXUIElementCopyAttributeValue(sysWide, kAXFocusedUIElementAttribute as CFString, &focused) == .success,
           let f = focused, CFGetTypeID(f) == AXUIElementGetTypeID() {
            let role = axString(f as! AXUIElement, kAXRoleAttribute as String)
            let subrole = axString(f as! AXUIElement, kAXSubroleAttribute as String)
            return role == "AXSecureTextField" || subrole == "AXSecureTextField"
        }
        return false
    }

    private func targetExternalApp() -> NSRunningApplication? {
        let myPid = ProcessInfo.processInfo.processIdentifier
        if let front = NSWorkspace.shared.frontmostApplication, front.processIdentifier != myPid {
            return front
        }
        // If Korteks itself is frontmost (e.g. user just clicked Pilot on the Live Capsule),
        // pick the topmost visible normal-layer window belonging to another regular app.
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        if let list = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] {
            for info in list {
                let layer = (info[kCGWindowLayer as String] as? Int) ?? 0
                guard layer == 0 else { continue }
                guard let pid = info[kCGWindowOwnerPID as String] as? pid_t, pid != myPid else { continue }
                if let app = NSRunningApplication(processIdentifier: pid),
                   app.activationPolicy == .regular,
                   !app.isTerminated {
                    return app
                }
            }
        }
        return nil
    }

    private func inspectFrontmostWindow() -> [String: Any] {
        guard AXIsProcessTrusted() else {
            return ["ok": false, "error": "Erişilebilirlik izni verilmemiş."]
        }
        guard let app = targetExternalApp() else {
            // Desktop only (no external app window active) — still allow Pilot to `open "..."`
            return ["ok": true, "app": "Masaüstü", "window": "", "elements": []]
        }
        let appName = app.localizedName ?? "Uygulama"
        let appEl = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(appEl, 1.5)

        var winRef: CFTypeRef?
        var rootEl: AXUIElement = appEl
        var winTitle = ""
        if AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &winRef) == .success,
           let wr = winRef, CFGetTypeID(wr) == AXUIElementGetTypeID() {
            rootEl = (wr as! AXUIElement)
            winTitle = axString(rootEl, kAXTitleAttribute as String)
        }

        var items: [[String: Any]] = []
        var nextId = 1

        func walk(_ el: AXUIElement, depth: Int) {
            if depth > 9 || items.count >= 75 { return }
            let role = axString(el, kAXRoleAttribute as String)
            let subrole = axString(el, kAXSubroleAttribute as String)
            let isSecure = role == "AXSecureTextField" || subrole == "AXSecureTextField"

            if interactiveRoles.contains(role) || isSecure {
                if let pos = axPoint(el), let sz = axSize(el), sz.width >= 4, sz.height >= 4 {
                    let title = axString(el, kAXTitleAttribute as String)
                    let desc = axString(el, kAXDescriptionAttribute as String)
                    let help = axString(el, kAXHelpAttribute as String)
                    let val = isSecure ? "" : axString(el, kAXValueAttribute as String)
                    let label = !title.isEmpty ? title : (!desc.isEmpty ? desc : (!val.isEmpty ? val : help))
                    if !label.isEmpty || isSecure || role == "AXTextField" || role == "AXTextArea" {
                        let cx = Int(round(pos.x + sz.width / 2))
                        let cy = Int(round(pos.y + sz.height / 2))
                        items.append([
                            "id": nextId,
                            "role": role.replacingOccurrences(of: "AX", with: ""),
                            "title": String(label.prefix(80)),
                            "value": isSecure ? "" : String(val.prefix(60)),
                            "x": cx,
                            "y": cy,
                            "w": Int(round(sz.width)),
                            "h": Int(round(sz.height)),
                            "secure": isSecure,
                        ])
                        nextId += 1
                    }
                }
            }

            var childrenRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(el, kAXChildrenAttribute as CFString, &childrenRef) == .success,
               let children = childrenRef as? [AXUIElement] {
                for child in children.prefix(40) {
                    walk(child, depth: depth + 1)
                    if items.count >= 75 { break }
                }
            }
        }

        walk(rootEl, depth: 0)
        return [
            "ok": true,
            "app": appName,
            "window": winTitle,
            "elements": items,
        ]
    }

    // MARK: - Native Actions (CGEvent / NSWorkspace)

    private func openTarget(_ raw: String) -> [String: Any] {
        let target = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !target.isEmpty else { return ["ok": false, "error": "Boş hedef"] }
        if target.hasPrefix("http://") || target.hasPrefix("https://") || target.contains(".") && !target.contains(" ") {
            let urlStr = target.hasPrefix("http") ? target : "https://\(target)"
            if let url = URL(string: urlStr) {
                NSWorkspace.shared.open(url)
                return ["ok": true]
            }
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        proc.arguments = ["-a", target]
        do {
            try proc.run()
            proc.waitUntilExit()
            return ["ok": proc.terminationStatus == 0, "error": proc.terminationStatus == 0 ? "" : "\(target) açılamadı"]
        } catch {
            return ["ok": false, "error": error.localizedDescription]
        }
    }

    private func performClick(x: CGFloat, y: CGFloat, doubleClick: Bool, rightClick: Bool, label: String) -> [String: Any] {
        let pt = CGPoint(x: x, y: y)
        overlay?.showPilotCursor(screenX: x, screenY: y, label: label)
        ignoreMouseUntil = CFAbsoluteTimeGetCurrent() + 0.35
        lastProgrammaticPoint = pt

        let src = CGEventSource(stateID: .hidSystemState)
        if let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
            move.post(tap: .cghidEventTap)
        }
        usleep(45_000)

        let downType: CGEventType = rightClick ? .rightMouseDown : .leftMouseDown
        let upType: CGEventType = rightClick ? .rightMouseUp : .leftMouseUp
        let btn: CGMouseButton = rightClick ? .right : .left
        let clicks = doubleClick ? 2 : 1

        for c in 1...clicks {
            if let down = CGEvent(mouseEventSource: src, mouseType: downType, mouseCursorPosition: pt, mouseButton: btn),
               let up = CGEvent(mouseEventSource: src, mouseType: upType, mouseCursorPosition: pt, mouseButton: btn) {
                down.setIntegerValueField(.mouseEventClickState, value: Int64(c))
                up.setIntegerValueField(.mouseEventClickState, value: Int64(c))
                down.post(tap: .cghidEventTap)
                usleep(28_000)
                up.post(tap: .cghidEventTap)
            }
            if c < clicks { usleep(40_000) }
        }
        return ["ok": true]
    }

    private func performType(text: String) -> [String: Any] {
        if isFocusedElementSecure() {
            return ["ok": false, "error": "Güvenlik nedeniyle şifre alanına yazılamaz."]
        }
        let src = CGEventSource(stateID: .hidSystemState)
        for ch in text {
            var utf16 = Array(String(ch).utf16)
            if let down = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true),
               let up = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) {
                down.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: &utf16)
                up.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: &utf16)
                down.post(tap: .cghidEventTap)
                up.post(tap: .cghidEventTap)
            }
            usleep(12_000)
        }
        return ["ok": true]
    }

    private func performKeyCombo(_ raw: String) -> [String: Any] {
        let parts = raw.lowercased().split(separator: "+").map { String($0) }
        var flags: CGEventFlags = []
        var keyName = ""
        for p in parts {
            switch p {
            case "cmd", "command", "meta": flags.insert(.maskCommand)
            case "ctrl", "control": flags.insert(.maskControl)
            case "alt", "opt", "option": flags.insert(.maskAlternate)
            case "shift": flags.insert(.maskShift)
            default: keyName = p
            }
        }
        guard let vk = virtualKeyCode(for: keyName) else {
            return ["ok": false, "error": "Bilinmeyen tuş: \(raw)"]
        }
        let src = CGEventSource(stateID: .hidSystemState)
        if let down = CGEvent(keyboardEventSource: src, virtualKey: vk, keyDown: true),
           let up = CGEvent(keyboardEventSource: src, virtualKey: vk, keyDown: false) {
            down.flags = flags
            up.flags = flags
            down.post(tap: .cghidEventTap)
            usleep(22_000)
            up.post(tap: .cghidEventTap)
            return ["ok": true]
        }
        return ["ok": false, "error": "Tuş gönderilemedi"]
    }

    private func performScroll(direction: String) -> [String: Any] {
        let delta: Int32 = direction == "up" ? 6 : -6
        if let ev = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: delta, wheel2: 0, wheel3: 0) {
            ev.post(tap: .cghidEventTap)
            return ["ok": true]
        }
        return ["ok": false, "error": "Kaydırma başarısız"]
    }

    private func virtualKeyCode(for name: String) -> CGKeyCode? {
        let map: [String: CGKeyCode] = [
            "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51,
            "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126,
            "pageup": 116, "pagedown": 121, "home": 115, "end": 119,
            "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
            "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
            "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
            "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
            "k": 40, "n": 45, "m": 46,
        ]
        return map[name]
    }
}
