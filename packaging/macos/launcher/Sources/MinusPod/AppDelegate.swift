import AppKit
import ServiceManagement

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let server = ServerController()
    private let prefetch = ModelPrefetch()
    private let mainWindow = MainWindowController()
    private let pairingWindow = PairingWindowController()
    private let addressWatcher = AddressWatcher()
    private let culvert = CulvertMonitor()
    private let updates = UpdateMonitor()
    private var statusItem: NSStatusItem?
    private var phoneItems: [NSMenuItem] = []
    private let statusLine = NSMenuItem(title: "Starting...", action: nil, keyEquivalent: "")
    private var updateItems: [NSMenuItem] = []
    private var networkItems: [NSMenuItem] = []
    private var loginItems: [NSMenuItem] = []
    private var awakeItems: [NSMenuItem] = []
    private var prefetchPercent: Int?
    private var openWhenReady = false
    private var terminating = false
    private var confirmingQuit = false
    private var confirmingRestart = false
    private var forceQuit = false
    private var jobsAlert: NSAlert?
    private var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        openWhenReady = !Self.wasLaunchedAsLoginItem()
        installSignalHandlers()
        buildMainMenu()
        buildStatusItem()
        wireCallbacks()

        server.start()
        addressWatcher.start()
        culvert.start()
        updates.start()
    }

    // Closing the window leaves the server running in the Dock and menu bar.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    // A click on the Dock icon opens the web UI.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openUI()
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // A second quit request does not wait for a clean stop.
        if terminating {
            server.killNow()
            return .terminateNow
        }
        // A repeat request while confirming skips the answer; the pending reply is sent once by the task below.
        if confirmingQuit {
            forceQuit = true
            dismissJobsAlert()
            return .terminateLater
        }
        // A quit replaces an open restart question.
        if confirmingRestart { dismissJobsAlert() }
        // A signal (logout, shutdown) never waits for an answer.
        guard server.state == .running, !forceQuit else { return shutDown() }
        confirmingQuit = true
        Task { [self] in
            let count = await UpdateAPI.processingCount() ?? 0
            let proceed = forceQuit || count == 0 || confirmQuit(episodes: count) || forceQuit
            confirmingQuit = false
            if !proceed {
                NSApp.reply(toApplicationShouldTerminate: false)
            } else if shutDown() == .terminateNow {
                NSApp.reply(toApplicationShouldTerminate: true)
            }
        }
        return .terminateLater
    }

    private func shutDown() -> NSApplication.TerminateReply {
        terminating = true
        prefetch.cancel()
        culvert.stop()
        updates.stop()
        guard server.isActive else { return .terminateNow }
        server.stop { NSApp.reply(toApplicationShouldTerminate: true) }
        // Quit must finish even if the stop callback never runs.
        let watchdog = Timer(timeInterval: 15, repeats: false) { [server] _ in
            MainActor.assumeIsolated { server.killNow() }
            exit(0)
        }
        RunLoop.main.add(watchdog, forMode: .common)
        return .terminateLater
    }

    // MARK: setup

    private func wireCallbacks() {
        server.onStateChange = { [weak self] in self?.refreshStatus() }
        server.onReady = { [weak self] in self?.serverBecameReady() }
        server.onPortBusy = { [weak self] port in self?.showPortBusy(port) }
        server.onGaveUp = { [weak self] message in self?.showServerFailure(message) }
        culvert.onChange = { [weak self] in self?.refreshStatus() }
        updates.onChange = { [weak self] in self?.refreshStatus() }
        addressWatcher.onPathChange = { [weak self] in self?.culvert.reconnect() }
        prefetch.onProgress = { [weak self] pct in
            self?.prefetchPercent = pct
            self?.refreshStatus()
        }
        prefetch.onFinish = { Settings.didPrefetchModel = $0 }
    }

    private func buildMainMenu() {
        let appMenu = NSMenu()
        appMenu.delegate = self
        appMenu.addItem(makeItem("About MinusPod", #selector(showAbout)))
        appMenu.addItem(makeUpdateItem())
        appMenu.addItem(.separator())
        addSharedItems(to: appMenu, openKey: "o")
        appMenu.addItem(.separator())
        appMenu.addItem(NSMenuItem(title: "Hide MinusPod", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        appMenu.addItem(makeItem("Quit MinusPod", #selector(quit), key: "q"))

        // Standard responder-chain items so text fields in the web view can edit.
        let editMenu = NSMenu(title: "Edit")
        let redo = NSMenuItem(title: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(NSMenuItem(title: "Undo", action: Selector(("undo:")), keyEquivalent: "z"))
        editMenu.addItem(redo)
        editMenu.addItem(.separator())
        editMenu.addItem(NSMenuItem(title: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x"))
        editMenu.addItem(NSMenuItem(title: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c"))
        editMenu.addItem(NSMenuItem(title: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v"))
        editMenu.addItem(NSMenuItem(title: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a"))

        let viewMenu = NSMenu(title: "View")
        viewMenu.addItem(makeItem("Reload", #selector(reloadUI), key: "r"))

        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(NSMenuItem(title: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        windowMenu.addItem(NSMenuItem(title: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w"))

        let main = NSMenu()
        for submenu in [appMenu, editMenu, viewMenu, windowMenu] {
            let root = NSMenuItem()
            root.submenu = submenu
            main.addItem(root)
        }
        NSApp.mainMenu = main
        NSApp.windowsMenu = windowMenu
    }

    private func buildStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            if let image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "MinusPod, Starting...") {
                image.isTemplate = true
                button.image = image
            } else {
                button.title = "MP"
            }
            button.setAccessibilityLabel("MinusPod, Starting...")
        }

        let menu = NSMenu()
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(makeUpdateItem())
        addSharedItems(to: menu)
        menu.addItem(.separator())
        menu.addItem(makeItem("About MinusPod", #selector(showAbout)))
        menu.addItem(makeItem("Quit MinusPod", #selector(quit), key: "q"))
        item.menu = menu
        statusItem = item
    }

    private func addSharedItems(to menu: NSMenu, openKey: String = "") {
        menu.addItem(makeItem("Open MinusPod", #selector(openUI), key: openKey))
        menu.addItem(makeItem("Open in Browser", #selector(openInBrowser)))
        menu.addItem(makeTrackedItem("Add to My Phone...", #selector(addToPhone), into: &phoneItems))
        menu.addItem(.separator())
        menu.addItem(makeTrackedItem("Allow Other Devices on My Network", #selector(toggleNetwork), into: &networkItems))
        menu.addItem(makeTrackedItem("Open at Login", #selector(toggleLogin), into: &loginItems))
        menu.addItem(makeTrackedItem("Keep Mac Awake for Culvert", #selector(toggleKeepAwake), into: &awakeItems))
        menu.addItem(.separator())
        menu.addItem(makeItem("Show Log", #selector(showLog)))
        menu.addItem(makeItem("Open Data Folder", #selector(openDataFolder)))
        menu.addItem(makeItem("Restart Server", #selector(restartServer)))
    }

    private func makeUpdateItem() -> NSMenuItem {
        let item = NSMenuItem(title: "Update Available", action: nil, keyEquivalent: "")
        let submenu = NSMenu()
        submenu.addItem(makeItem("Download Update", #selector(downloadUpdate)))
        submenu.addItem(makeItem("Release Notes", #selector(openReleaseNotes)))
        item.submenu = submenu
        item.isHidden = true
        updateItems.append(item)
        return item
    }

    private func makeTrackedItem(_ title: String, _ action: Selector, into list: inout [NSMenuItem]) -> NSMenuItem {
        let item = makeItem(title, action)
        list.append(item)
        return item
    }

    private func makeItem(_ title: String, _ action: Selector, key: String = "") -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        return item
    }

    // SIGTERM must stop the server too, so route it through a normal quit.
    private func installSignalHandlers() {
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            source.setEventHandler { [weak self] in
                guard let self else { return }
                forceQuit = true
                if confirmingQuit {
                    dismissJobsAlert()
                } else {
                    NSApp.terminate(nil)
                }
            }
            source.resume()
            signalSources.append(source)
        }
    }

    // 'prdt' property carrying 'lgit' marks a login-item launch.
    private static func wasLaunchedAsLoginItem() -> Bool {
        let event = NSAppleEventManager.shared().currentAppleEvent
        let code = event?.paramDescriptor(forKeyword: 0x7072_6474)?.enumCodeValue
        return code == 0x6C67_6974
    }

    // MARK: state

    private func refreshStatus() {
        culvert.serverRunning = server.state == .running
        updates.serverRunning = server.state == .running
        for item in updateItems {
            item.isHidden = updates.notice == nil
            if let update = updates.notice { item.title = "Update Available: \(update.version)" }
        }
        var title: String
        if server.state == .running, let pct = prefetchPercent {
            title = "Downloading speech model \(pct)%"
        } else {
            switch server.state {
            case .starting: title = "Starting..."
            case .running: title = "Running"
            case .stopped: title = "Stopped"
            }
        }
        if server.state == .running, let culvertText = culvert.statusText {
            title += ", Culvert: \(culvertText)"
        }
        statusLine.title = title
        let accessibleStatus = "MinusPod, \(title)"
        statusItem?.button?.setAccessibilityLabel(accessibleStatus)
        statusItem?.button?.image?.accessibilityDescription = accessibleStatus
    }

    private func serverBecameReady() {
        if openWhenReady {
            mainWindow.show()
            openWhenReady = false
        }
        if mainWindow.hasLoadedOnce { mainWindow.reload() }
        if !Settings.didPrefetchModel && !prefetch.isRunning { prefetch.start() }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        let allowNetwork = Settings.allowNetwork
        // On loopback the item stays while Culvert is on, because it then opens the feeds' QR buttons.
        let hidePhone = !allowNetwork && culvert.state == nil
        let loginEnabled = SMAppService.mainApp.status == .enabled
        let keepAwake = Settings.keepAwakeForCulvert
        for item in networkItems { item.state = allowNetwork ? .on : .off }
        for item in phoneItems { item.isHidden = hidePhone }
        for item in loginItems { item.state = loginEnabled ? .on : .off }
        for item in awakeItems { item.state = keepAwake ? .on : .off }
    }

    // MARK: actions

    // The window shows once the server answers; a stopped server is started first.
    @objc private func openUI() {
        switch server.state {
        case .running: mainWindow.show()
        case .starting: openWhenReady = true
        case .stopped:
            openWhenReady = true
            server.start()
        }
    }

    @objc private func openInBrowser() {
        guard server.state == .running else {
            NSSound.beep()
            return
        }
        NSWorkspace.shared.open(Settings.uiURL)
    }

    @objc private func reloadUI() { mainWindow.reload() }

    @objc private func addToPhone() {
        // No phone can load the pairing page on loopback, so open the app window where each feed has a QR button.
        if !Settings.allowNetwork && culvert.state != nil {
            openUI()
            return
        }
        guard Settings.allowNetwork else {
            showMessage("Turn on Allow Other Devices on My Network or Culvert to add feeds to your phone.")
            return
        }
        guard let ip = ServerEnvironment.primaryIPv4() else {
            showMessage("MinusPod could not find this Mac's network address.")
            return
        }
        Task { [self] in
            guard let path = await PairingAPI.create() else {
                showMessage("MinusPod could not create a pairing code. Make sure the server is running and try again.")
                return
            }
            pairingWindow.show(url: "http://\(ip):\(Settings.port)\(path)")
        }
    }

    @objc private func toggleNetwork() {
        restartAfterConfirm {
            Settings.allowNetwork.toggle()
        }
    }

    @objc private func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "Could not change the login setting"
            alert.informativeText = error.localizedDescription
            alert.addButton(withTitle: "OK")
            present(alert)
        }
    }

    @objc private func toggleKeepAwake() {
        Settings.keepAwakeForCulvert.toggle()
        culvert.syncAwake()
    }

    @objc private func showLog() {
        let file = Settings.logFile
        if FileManager.default.fileExists(atPath: file.path) {
            NSWorkspace.shared.activateFileViewerSelecting([file])
        } else {
            try? FileManager.default.createDirectory(at: Settings.logDir, withIntermediateDirectories: true)
            NSWorkspace.shared.open(Settings.logDir)
        }
    }

    @objc private func openDataFolder() {
        try? FileManager.default.createDirectory(at: Settings.dataDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(Settings.dataDir)
    }

    @objc private func restartServer() {
        restartAfterConfirm()
    }

    private func restartAfterConfirm(beforeRestart: (() -> Void)? = nil) {
        guard !confirmingRestart else { return }
        guard server.state == .running else {
            beforeRestart?()
            server.restart()
            return
        }
        confirmingRestart = true
        Task { [self] in
            let count = await UpdateAPI.processingCount() ?? 0
            let quitting = terminating || confirmingQuit || forceQuit
            let proceed = !quitting && (count == 0 || confirmRestart(episodes: count))
            confirmingRestart = false
            guard proceed, !terminating, !confirmingQuit else { return }
            beforeRestart?()
            server.restart()
        }
    }

    @objc private func showAbout() {
        let centered = NSMutableParagraphStyle()
        centered.alignment = .center
        var attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: NSFont.smallSystemFontSize),
            .paragraphStyle: centered,
        ]
        if let site = URL(string: "https://minuspod.app") { attributes[.link] = site }
        let credits = NSAttributedString(string: "minuspod.app", attributes: attributes)
        NSApp.activate()
        NSApp.orderFrontStandardAboutPanel(options: [.credits: credits])
    }

    @objc private func downloadUpdate() { updates.openDownload() }

    @objc private func openReleaseNotes() { updates.openReleaseNotes() }

    @objc private func quit() { NSApp.terminate(nil) }

    // MARK: alerts

    @discardableResult
    private func present(_ alert: NSAlert) -> NSApplication.ModalResponse {
        NSApp.activate()
        return alert.runModal()
    }

    // Cancel is the default button so a stray Return does not stop jobs.
    private func confirmActiveJobs(
        title: String,
        body: String,
        confirmTitle: String
    ) -> Bool {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = body
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: confirmTitle)
        jobsAlert = alert
        let response = present(alert)
        alert.window.orderOut(nil)
        if jobsAlert === alert { jobsAlert = nil }
        return response == .alertSecondButtonReturn
    }

    private func confirmQuit(episodes: Int) -> Bool {
        let body = episodes == 1
            ? "1 episode is being processed. Quitting stops it; it will resume next time you open MinusPod."
            : "\(episodes) episodes are being processed. Quitting stops them; they will resume next time you open MinusPod."
        return confirmActiveJobs(title: "Quit MinusPod?", body: body, confirmTitle: "Quit")
    }

    private func confirmRestart(episodes: Int) -> Bool {
        let body = episodes == 1
            ? "1 episode is being processed. Restarting stops it and resumes it when MinusPod is back."
            : "\(episodes) episodes are being processed. Restarting stops them and resumes them when MinusPod is back."
        return confirmActiveJobs(title: "Restart MinusPod?", body: body, confirmTitle: "Restart")
    }

    // Ends an open quit or restart dialog so the task waiting on it carries on.
    private func dismissJobsAlert() {
        if jobsAlert != nil { NSApp.abortModal() }
    }

    private func showMessage(_ text: String) {
        let alert = NSAlert()
        alert.messageText = text
        alert.addButton(withTitle: "OK")
        present(alert)
    }

    private func showPortBusy(_ port: Int) {
        let alert = NSAlert()
        alert.messageText = "Port \(port) is already in use"
        alert.informativeText = "Another program is using port \(port), so MinusPod cannot start its server. Quit that program, then choose Try Again."
        alert.addButton(withTitle: "Try Again")
        alert.addButton(withTitle: "Quit")
        if present(alert) == .alertFirstButtonReturn {
            server.start()
        } else {
            NSApp.terminate(nil)
        }
    }

    private func showServerFailure(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "MinusPod stopped working"
        alert.informativeText = message
        alert.addButton(withTitle: "Show Log")
        alert.addButton(withTitle: "Close")
        if present(alert) == .alertFirstButtonReturn { showLog() }
    }
}
