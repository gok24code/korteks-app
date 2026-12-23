import AVFoundation
import Cocoa
import Speech
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var editorWindow: NSWindow?
    private var editorWebView: WKWebView?
    private var backendProcess: Process?
    private let baseURL = URL(string: "http://127.0.0.1:8765")!
    private let editorURL = URL(string: "http://127.0.0.1:8765/editor")!
    private let healthURL = URL(string: "http://127.0.0.1:8765/api/health")!

    // Native macOS speech recognition + enhanced TTS + silence auto-send
    private let audioEngine = AVAudioEngine()
    private var speechRecognizer = SFSpeechRecognizer(locale: Locale(identifier: "tr-TR"))
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private let synthesizer = AVSpeechSynthesizer()
    private var isListening = false
    private var hasInputTap = false
    private var autoSendEnabled = true
    private var selectedVoiceId = ""
    private var lastTranscript = ""
    private var committedTranscript = ""
    private var lastSpeechDate = Date.distantPast
    private var lastLevelEmitDate = Date.distantPast
    private var silenceTimer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupMenu()
        setupWindow()
        ensureBackendAndLoad()
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    func windowWillClose(_ notification: Notification) {
        guard let closed = notification.object as? NSWindow else { return }
        if closed == editorWindow {
            editorWebView?.configuration.userContentController.removeScriptMessageHandler(forName: "windowControl")
            editorWebView = nil
            editorWindow = nil
        } else if closed == window {
            editorWindow?.close()
            NSApp.terminate(nil)
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        stopSpeaking()
        if isListening || hasInputTap || audioEngine.isRunning {
            stopListening(emitDone: false)
        }
        if let proc = backendProcess, proc.isRunning {
            proc.terminate()
        }
    }

    private func sendJS(_ js: String) {
        DispatchQueue.main.async { [weak self] in
            self?.webView?.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    private func jsonString(_ text: String) -> String {
        if let data = try? JSONSerialization.data(withJSONObject: [text]),
           let s = String(data: data, encoding: .utf8),
           s.count >= 2 {
            return String(s.dropFirst().dropLast())
        }
        return "\"\""
    }

    private func loadStartupWindowSize() -> NSSize {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = [
            "\(home)/.korteks/state.json",
            "\(home)/.gemini/config/skills/jarvis-brain/resources/state.json",
        ]
        for statePath in candidates {
            if let data = try? Data(contentsOf: URL(fileURLWithPath: statePath)),
               let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let settings = root["settings"] as? [String: Any] {
                let w = (settings["windowWidth"] as? NSNumber)?.doubleValue ?? 820
                let h = (settings["windowHeight"] as? NSNumber)?.doubleValue ?? 820
                return NSSize(
                    width: max(560, min(2560, w)),
                    height: max(520, min(1800, h))
                )
            }
        }
        return NSSize(width: 820, height: 820)
    }

    private func resizeWindowAnimated(width: CGFloat, height: CGFloat) {
        let w = max(560, min(2560, width))
        let h = max(520, min(1800, height))
        let oldFrame = window.frame
        let cx = oldFrame.midX
        let cy = oldFrame.midY
        let newFrame = NSRect(x: cx - w / 2, y: cy - h / 2, width: w, height: h)
        window.setFrame(newFrame, display: true, animate: true)
    }

    private func hexColor(_ hex: String) -> NSColor? {
        var clean = hex.trimmingCharacters(in: .whitespacesAndNewlines)
        if clean.hasPrefix("#") { clean.removeFirst() }
        guard clean.count == 6, let val = UInt64(clean, radix: 16) else { return nil }
        return NSColor(
            srgbRed: CGFloat((val >> 16) & 0xff) / 255.0,
            green: CGFloat((val >> 8) & 0xff) / 255.0,
            blue: CGFloat(val & 0xff) / 255.0,
            alpha: 1.0
        )
    }

    func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        if message.name == "windowControl" {
            if let action = message.body as? String {
                if action == "drag" {
                    if let event = NSApp.currentEvent {
                        window.performDrag(with: event)
                    }
                } else if action == "zoom" {
                    window.performZoom(nil)
                } else if action == "openEditor" {
                    openEditorWindow()
                } else if action == "dragEditor" {
                    if let event = NSApp.currentEvent {
                        editorWindow?.performDrag(with: event)
                    }
                } else if action == "zoomEditor" {
                    editorWindow?.performZoom(nil)
                } else if action == "pickFolder" {
                    pickFolder()
                } else if action == "getWindowSize" {
                    let f = window.frame
                    sendJS("window.__jarvisWindowSize && window.__jarvisWindowSize(\(Int(round(f.width))), \(Int(round(f.height))));")
                }
            } else if let dict = message.body as? [String: Any],
                      let action = dict["action"] as? String {
                if action == "resize",
                   let w = (dict["width"] as? NSNumber)?.doubleValue,
                   let h = (dict["height"] as? NSNumber)?.doubleValue {
                    resizeWindowAnimated(width: CGFloat(w), height: CGFloat(h))
                } else if action == "setBackground",
                          let hex = dict["hex"] as? String,
                          let color = hexColor(hex) {
                    window.backgroundColor = color
                    let isLight = (color.redComponent * 0.299 + color.greenComponent * 0.587 + color.blueComponent * 0.114) > 0.55
                    window.appearance = NSAppearance(named: isLight ? .aqua : .darkAqua)
                } else if action == "setEditorBackground",
                          let hex = dict["hex"] as? String,
                          let color = hexColor(hex) {
                    editorWindow?.backgroundColor = color
                    let isLight = (color.redComponent * 0.299 + color.greenComponent * 0.587 + color.blueComponent * 0.114) > 0.55
                    editorWindow?.appearance = NSAppearance(named: isLight ? .aqua : .darkAqua)
                }
            }
            return
        }

        if message.name == "voiceControl" {
            if let action = message.body as? String {
                if action == "start" {
                    stopSpeaking()
                    requestPermissionsAndStartListening()
                } else if action == "stop" {
                    stopListening(emitDone: true)
                } else if action == "stopSpeak" {
                    stopSpeaking()
                } else if action == "listVoices" {
                    pushVoiceList()
                }
            } else if let dict = message.body as? [String: Any],
                      let action = dict["action"] as? String {
                if action == "speak", let text = dict["text"] as? String {
                    speak(text)
                } else if action == "config" {
                    if let auto = dict["autoSend"] as? Bool {
                        autoSendEnabled = auto
                    }
                    if let vid = dict["voiceId"] as? String {
                        selectedVoiceId = vid
                    }
                }
            }
        }
    }

    private func turkishVoices() -> [AVSpeechSynthesisVoice] {
        let all = AVSpeechSynthesisVoice.speechVoices()
        let tr = all.filter { $0.language.lowercased().hasPrefix("tr") }
        let sorted = tr.sorted { a, b in
            if a.quality.rawValue != b.quality.rawValue {
                return a.quality.rawValue > b.quality.rawValue
            }
            return a.name < b.name
        }
        return sorted
    }

    private func pushVoiceList() {
        let items: [[String: String]] = turkishVoices().map { v in
            let qLabel: String
            switch v.quality {
            case .premium: qLabel = "Premium"
            case .enhanced: qLabel = "Enhanced"
            default: qLabel = "Standart"
            }
            return ["id": v.identifier, "name": "\(v.name) (\(qLabel))"]
        }
        if let data = try? JSONSerialization.data(withJSONObject: items),
           let json = String(data: data, encoding: .utf8) {
            sendJS("window.__jarvisVoicesLoaded && window.__jarvisVoicesLoaded(\(json));")
        }
    }

    private func bestVoice() -> AVSpeechSynthesisVoice? {
        if !selectedVoiceId.isEmpty, let chosen = AVSpeechSynthesisVoice(identifier: selectedVoiceId) {
            return chosen
        }
        return turkishVoices().first
            ?? AVSpeechSynthesisVoice(language: "tr-TR")
            ?? AVSpeechSynthesisVoice(language: "en-US")
    }

    private func splitIntoSpeechChunks(_ text: String, maxLen: Int = 460) -> [String] {
        if text.count <= maxLen { return [text] }
        var chunks: [String] = []
        var current = ""
        let separators = CharacterSet(charactersIn: ".!?\n;")
        var buf = ""
        for ch in text {
            buf.append(ch)
            if let scalar = ch.unicodeScalars.first, separators.contains(scalar), buf.count >= 40 {
                if current.count + buf.count > maxLen && !current.isEmpty {
                    chunks.append(current.trimmingCharacters(in: .whitespacesAndNewlines))
                    current = buf
                } else {
                    current += buf
                }
                buf = ""
            } else if buf.count >= maxLen {
                if !current.isEmpty {
                    chunks.append(current.trimmingCharacters(in: .whitespacesAndNewlines))
                    current = ""
                }
                if let sp = buf.lastIndex(of: " ") {
                    chunks.append(String(buf[..<sp]).trimmingCharacters(in: .whitespacesAndNewlines))
                    buf = String(buf[buf.index(after: sp)...])
                } else {
                    chunks.append(buf.trimmingCharacters(in: .whitespacesAndNewlines))
                    buf = ""
                }
            }
        }
        let tail = (current + buf).trimmingCharacters(in: .whitespacesAndNewlines)
        if !tail.isEmpty { chunks.append(tail) }
        return chunks.filter { !$0.isEmpty }
    }

    private func speak(_ raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        stopSpeaking()
        // Queue sentence-sized utterances so long responses play completely without truncation
        let voice = bestVoice()
        for chunk in splitIntoSpeechChunks(trimmed) {
            let utterance = AVSpeechUtterance(string: chunk)
            utterance.voice = voice
            utterance.rate = 0.50
            utterance.pitchMultiplier = 1.0
            synthesizer.speak(utterance)
        }
    }

    private func stopSpeaking() {
        if synthesizer.isSpeaking {
            synthesizer.stopSpeaking(at: .immediate)
        }
    }

    private func pickFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = "Seç"
        panel.message = "Projenin çalışacağı klasörü seç"
        panel.beginSheetModal(for: window) { [weak self] resp in
            guard let self = self, resp == .OK, let url = panel.url else { return }
            let pathJSON = self.jsonString(url.path)
            let nameJSON = self.jsonString(url.lastPathComponent)
            self.sendJS("window.__jarvisFolderPicked && window.__jarvisFolderPicked(\(pathJSON), \(nameJSON));")
        }
    }

    private func requestPermissionsAndStartListening() {
        if isListening {
            stopListening(emitDone: true)
            return
        }

        SFSpeechRecognizer.requestAuthorization { [weak self] status in
            DispatchQueue.main.async {
                guard let self = self else { return }
                guard status == .authorized else {
                    self.sendJS("window.__jarvisVoiceError && window.__jarvisVoiceError(\"Konuşma tanıma izni verilmedi (Sistem Ayarları → Gizlilik → Konuşma Tanıma).\");")
                    return
                }
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    DispatchQueue.main.async {
                        if !granted {
                            self.sendJS("window.__jarvisVoiceError && window.__jarvisVoiceError(\"Mikrofon izni verilmedi (Sistem Ayarları → Gizlilik → Mikrofon).\");")
                            return
                        }
                        self.startListening()
                    }
                }
            }
        }
    }

    private func combinedTranscript(segment: String) -> String {
        let base = committedTranscript.trimmingCharacters(in: .whitespacesAndNewlines)
        let cur = segment.trimmingCharacters(in: .whitespacesAndNewlines)
        if base.isEmpty { return cur }
        if cur.isEmpty { return base }
        return "\(base) \(cur)"
    }

    private func startRecognitionTask(with recognizer: SFSpeechRecognizer) {
        guard isListening else { return }
        recognitionRequest?.endAudio()
        recognitionTask?.cancel()

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        if #available(macOS 13.0, *) {
            request.addsPunctuation = true
        }
        recognitionRequest = request

        recognitionTask = recognizer.recognitionTask(with: request) { [weak self, weak request] result, error in
            DispatchQueue.main.async {
                guard let self = self, self.isListening, let req = request, self.recognitionRequest === req else { return }
                if let result = result {
                    let seg = result.bestTranscription.formattedString
                    let full = self.combinedTranscript(segment: seg)
                    if full != self.lastTranscript {
                        self.lastTranscript = full
                        self.lastSpeechDate = Date()
                    }
                    self.sendJS("window.__jarvisVoiceTranscript && window.__jarvisVoiceTranscript(\(self.jsonString(full)), false);")
                    if result.isFinal {
                        // Commit this segment and keep listening seamlessly until user pauses long enough or stops manually
                        self.committedTranscript = full
                        self.recognitionTask = nil
                        self.recognitionRequest = nil
                        if self.isListening {
                            self.startRecognitionTask(with: recognizer)
                        }
                    }
                    return
                }
                if error != nil && self.isListening {
                    // Restart silently on Apple's ~60s recognition limit while keeping accumulated text
                    self.committedTranscript = self.lastTranscript
                    self.recognitionTask = nil
                    self.recognitionRequest = nil
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
                        guard let self = self, self.isListening else { return }
                        self.startRecognitionTask(with: recognizer)
                    }
                }
            }
        }
    }

    private func startListening() {
        stopListening(emitDone: false)

        if speechRecognizer == nil || !(speechRecognizer?.isAvailable ?? false) {
            speechRecognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
        }
        guard let recognizer = speechRecognizer, recognizer.isAvailable else {
            sendJS("window.__jarvisVoiceError && window.__jarvisVoiceError(\"macOS konuşma tanıma şu an kullanılamıyor.\");")
            return
        }

        let inputNode = audioEngine.inputNode
        let format = inputNode.outputFormat(forBus: 0)
        if hasInputTap {
            inputNode.removeTap(onBus: 0)
            hasInputTap = false
        }
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            guard let self = self else { return }
            self.recognitionRequest?.append(buffer)
            let now = Date()
            if now.timeIntervalSince(self.lastLevelEmitDate) < 0.08 { return }
            self.lastLevelEmitDate = now
            // Compute lightweight RMS level for the amber ring pulse (~12 fps)
            guard let ch = buffer.floatChannelData?[0] else { return }
            let n = Int(buffer.frameLength)
            if n == 0 { return }
            var sum: Float = 0
            for i in stride(from: 0, to: n, by: 4) {
                sum += ch[i] * ch[i]
            }
            let rms = min(1.0, sqrt(sum / Float(max(1, n / 4))) * 6.0)
            self.sendJS("window.__jarvisVoiceLevel && window.__jarvisVoiceLevel(\(String(format: "%.3f", rms)));")
        }
        hasInputTap = true

        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            hasInputTap = false
            sendJS("window.__jarvisVoiceError && window.__jarvisVoiceError(\(jsonString("Mikrofon başlatılamadı: \(error.localizedDescription)")));")
            return
        }

        isListening = true
        lastTranscript = ""
        committedTranscript = ""
        lastSpeechDate = Date.distantPast
        sendJS("window.__jarvisVoiceState && window.__jarvisVoiceState(\"listening\");")
        startRecognitionTask(with: recognizer)

        // Silence detector: auto-send only after a relaxed 2.8s pause so mid-sentence breaths never cut off
        silenceTimer?.invalidate()
        silenceTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            guard let self = self, self.isListening, self.autoSendEnabled else { return }
            let spoken = self.lastTranscript.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !spoken.isEmpty, self.lastSpeechDate != Date.distantPast else { return }
            if Date().timeIntervalSince(self.lastSpeechDate) >= 2.8 {
                let finalPrompt = spoken
                self.stopListening(emitDone: true)
                self.sendJS("window.__jarvisVoiceAutoSend && window.__jarvisVoiceAutoSend(\(self.jsonString(finalPrompt)));")
            }
        }
    }

    private func stopListening(emitDone: Bool) {
        silenceTimer?.invalidate()
        silenceTimer = nil
        if audioEngine.isRunning {
            audioEngine.stop()
        }
        if hasInputTap {
            audioEngine.inputNode.removeTap(onBus: 0)
            hasInputTap = false
        }
        recognitionRequest?.endAudio()
        recognitionRequest = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        let wasListening = isListening
        isListening = false
        committedTranscript = ""
        if wasListening {
            sendJS("window.__jarvisVoiceLevel && window.__jarvisVoiceLevel(0);")
        }
        if emitDone || wasListening {
            sendJS("window.__jarvisVoiceState && window.__jarvisVoiceState(\"idle\");")
        }
    }

    private func setupMenu() {
        let mainMenu = NSMenu()

        // App Menu
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Ayarlar…", action: #selector(openSettings), keyEquivalent: ",")
        appMenu.addItem(withTitle: "Kod Editörü", action: #selector(openEditorWindow), keyEquivalent: "e")
        appMenu.addItem(withTitle: "Yenile", action: #selector(reloadPage), keyEquivalent: "r")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Korteks'i Gizle", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthersItem = appMenu.addItem(withTitle: "Diğerlerini Gizle", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthersItem.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "Tümünü Göster", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Korteks'ten Çık", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        // Standard Edit menu so Cmd+C / Cmd+V / Cmd+A / Cmd+Z work inside editor & prompt input
        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Düzenle")
        editMenu.addItem(withTitle: "Geri Al", action: Selector(("undo:")), keyEquivalent: "z")
        let redoItem = editMenu.addItem(withTitle: "Yinele", action: Selector(("redo:")), keyEquivalent: "z")
        redoItem.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Kes", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Kopyala", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Yapıştır", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Tümünü Seç", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        // Standard Window menu so Cmd+W / Cmd+M / Shift+Cmd+M / Ctrl+Cmd+F work everywhere
        let windowItem = NSMenuItem()
        mainMenu.addItem(windowItem)
        let windowMenu = NSMenu(title: "Pencere")
        windowMenu.addItem(withTitle: "Kapat", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "Küçült", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        let zoomItem = windowMenu.addItem(withTitle: "Büyüt", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "m")
        zoomItem.keyEquivalentModifierMask = [.command, .shift]
        let fullScreenItem = windowMenu.addItem(withTitle: "Tam Ekran", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fullScreenItem.keyEquivalentModifierMask = [.command, .control]
        windowMenu.addItem(NSMenuItem.separator())
        windowMenu.addItem(withTitle: "Tümünü Öne Getir", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: "")
        windowItem.submenu = windowMenu
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    private func setupWindow() {
        let initialSize = loadStartupWindowSize()
        let rect = NSRect(x: 0, y: 0, width: initialSize.width, height: initialSize.height)
        window = NSWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "Korteks"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.isMovableByWindowBackground = false
        window.collectionBehavior = [.fullScreenPrimary]
        window.minSize = NSSize(width: 560, height: 520)
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(srgbRed: 0.027, green: 0.031, blue: 0.039, alpha: 1.0)
        window.delegate = self
        window.center()

        let contentController = WKUserContentController()
        contentController.add(self, name: "windowControl")
        contentController.add(self, name: "voiceControl")

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController = contentController

        webView = WKWebView(frame: window.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")

        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(nil)
    }

    @objc private func openSettings() {
        sendJS("window.__jarvisToggleSettings && window.__jarvisToggleSettings();")
    }

    @objc private func reloadPage() {
        if NSApp.keyWindow == editorWindow {
            editorWebView?.reloadFromOrigin()
        } else {
            webView.reloadFromOrigin()
        }
    }

    @objc private func openEditorWindow() {
        if let ew = editorWindow {
            ew.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let rect = NSRect(x: 0, y: 0, width: 1020, height: 700)
        let ew = NSWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        ew.title = "Korteks Kod"
        ew.titleVisibility = .hidden
        ew.titlebarAppearsTransparent = true
        ew.isMovableByWindowBackground = false
        ew.collectionBehavior = [.fullScreenPrimary]
        ew.minSize = NSSize(width: 620, height: 420)
        ew.appearance = window.appearance
        ew.backgroundColor = window.backgroundColor
        ew.isReleasedWhenClosed = false
        ew.delegate = self
        if !ew.setFrameUsingName("KorteksEditorWindow") {
            ew.center()
        } else if ew.frame.width < 620 || ew.frame.height < 420 {
            ew.setContentSize(NSSize(width: 1020, height: 700))
            ew.center()
        }
        ew.setFrameAutosaveName("KorteksEditorWindow")

        let contentController = WKUserContentController()
        contentController.add(self, name: "windowControl")

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController = contentController

        let wv = WKWebView(frame: ew.contentView!.bounds, configuration: config)
        wv.autoresizingMask = [.width, .height]
        wv.navigationDelegate = self
        wv.setValue(false, forKey: "drawsBackground")

        ew.contentView?.addSubview(wv)
        editorWindow = ew
        editorWebView = wv

        var req = URLRequest(url: editorURL)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        wv.load(req)

        ew.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func toggleFullScreen() {
        window.toggleFullScreen(nil)
    }

    private func checkHealth(completion: @escaping (Bool) -> Void) {
        var req = URLRequest(url: healthURL)
        req.timeoutInterval = 0.6
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { completion(ok) }
        }.resume()
    }

    private func startBackendIfNeeded() {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("scripts/jarvis_brain_app.py").path
        let fallback = "\(home)/.gemini/config/skills/jarvis-brain/scripts/jarvis_brain_app.py"
        let script = (bundled != nil && FileManager.default.fileExists(atPath: bundled!)) ? bundled! : fallback
        guard FileManager.default.fileExists(atPath: script) else { return }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [script, "--port", "8765"]
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        do {
            try proc.run()
            backendProcess = proc
        } catch {
            NSLog("Failed to spawn Korteks backend: \(error)")
        }
    }

    private func ensureBackendAndLoad(attempt: Int = 0) {
        checkHealth { [weak self] ok in
            guard let self = self else { return }
            if ok {
                var req = URLRequest(url: self.baseURL)
                req.cachePolicy = .reloadIgnoringLocalCacheData
                self.webView.load(req)
                return
            }
            if attempt == 0 {
                self.startBackendIfNeeded()
            }
            if attempt < 25 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
                    self.ensureBackendAndLoad(attempt: attempt + 1)
                }
            }
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
