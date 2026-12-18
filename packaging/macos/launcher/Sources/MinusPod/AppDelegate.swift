import AppKit
import ServiceManagement

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let server = ServerController()
    private let prefetch = ModelPrefetch()
    private var statusItem: NSStatusItem?
    private var addressItem = NSMenuItem()
    private let statusLine = NSMenuItem(title: "Starting...", action: nil, keyEquivalent: "")
    private let networkItem = NSMenuItem(title: "Allow Other Devices on My Network", action: #selector(toggleNetwork), keyEquivalent: "")
    private let loginItem = NSMenuItem(title: "Open at Login", action: #selector(toggleLogin), keyEquivalent: "")
    private var prefetchPercent: Int?
    private var openedUI = false
    private var launchedAtLogin = false
    private var terminating = false
    private var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        launchedAtLogin = Self.wasLaunchedAsLoginItem()
        installSignalHandlers()
        buildStatusItem()
        wireCallbacks()

        if !Settings.didFirstRun { askFirstRunQuestion() }
        server.start()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if terminating { return .terminateLater }
        terminating = true
        prefetch.cancel()
        guard server.isActive else { return .terminateNow }
        server.stop { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }

    // MARK: setup

    private func wireCallbacks() {
        server.onStateChange = { [weak self] in self?.refreshStatus() }
        server.onReady = { [weak self] in self?.serverBecameReady() }
        server.onPortBusy = { [weak self] port in self?.showPortBusy(port) }
        server.onGaveUp = { [weak self] message in self?.showServerFailure(message) }
        prefetch.onProgress = { [weak self] pct in
            self?.prefetchPercent = pct
            self?.refreshStatus()
        }
        prefetch.onFinish = { Settings.didPrefetchModel = $0 }
    }

    private func buildStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            if let image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "MinusPod") {
                image.isTemplate = true
                button.image = image
            } else {
                button.title = "MP"
            }
        }

        let menu = NSMenu()
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(makeItem("Open MinusPod", #selector(openUI)))
        addressItem = makeItem("Copy Address for Other Devices", #selector(copyAddress))
        menu.addItem(addressItem)
        menu.addItem(.separator())
        networkItem.target = self
        loginItem.target = self
        menu.addItem(networkItem)
        menu.addItem(loginItem)
        menu.addItem(.separator())
        menu.addItem(makeItem("Show Log", #selector(showLog)))
        menu.addItem(makeItem("Open Data Folder", #selector(openDataFolder)))
        menu.addItem(makeItem("Restart Server", #selector(restartServer)))
        menu.addItem(.separator())
        menu.addItem(makeItem("About MinusPod", #selector(showAbout)))
        menu.addItem(makeItem("Quit MinusPod", #selector(quit), key: "q"))
        item.menu = menu
        statusItem = item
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
            source.setEventHandler { NSApp.terminate(nil) }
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
        if server.state == .running, let pct = prefetchPercent {
            statusLine.title = "Downloading speech model \(pct)%"
            return
        }
        switch server.state {
        case .starting: statusLine.title = "Starting..."
        case .running: statusLine.title = "Running"
        case .stopped: statusLine.title = "Stopped"
        }
    }

    private func serverBecameReady() {
        if !openedUI && !launchedAtLogin {
            openedUI = true
            NSWorkspace.shared.open(Settings.uiURL)
        }
        if !Settings.didPrefetchModel && !prefetch.isRunning { prefetch.start() }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        networkItem.state = Settings.allowNetwork ? .on : .off
        addressItem.isHidden = !Settings.allowNetwork
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
    }

    // MARK: actions

    @objc private func openUI() { NSWorkspace.shared.open(Settings.uiURL) }

    @objc private func copyAddress() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(ServerEnvironment.networkAddress(), forType: .string)
    }

    @objc private func toggleNetwork() {
        Settings.allowNetwork.toggle()
        server.restart()
        if Settings.allowNetwork { showNetworkAddress() }
    }

    private func showNetworkAddress() {
        let alert = NSAlert()
        alert.messageText = "Address for other devices"
        alert.informativeText = "Other devices reach MinusPod at \(ServerEnvironment.networkAddress()). Enter it as the feed address during setup, or later in Settings, so the feeds you add work on those devices."
        alert.addButton(withTitle: "Copy Address")
        alert.addButton(withTitle: "Close")
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn { copyAddress() }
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

    @objc private func restartServer() { server.restart() }

    @objc private func showAbout() {
        NSApp.activate()
        NSApp.orderFrontStandardAboutPanel(nil)
    }

    @objc private func quit() { NSApp.terminate(nil) }

    // MARK: alerts

    private func present(_ alert: NSAlert) {
        NSApp.activate()
        alert.runModal()
    }

    private func askFirstRunQuestion() {
        let alert = NSAlert()
        alert.messageText = "Will you listen on another device?"
        alert.informativeText = "Choose Yes if a phone or another computer on your network will play your podcasts from this Mac. macOS will ask you to allow incoming connections. Choose No to keep MinusPod reachable from this Mac only; feed addresses will then only work on this Mac. You can change this later from the menu bar."
        alert.addButton(withTitle: "Yes")
        alert.addButton(withTitle: "No, this Mac only")
        NSApp.activate()
        Settings.allowNetwork = alert.runModal() == .alertFirstButtonReturn
        Settings.didFirstRun = true
        if Settings.allowNetwork { showNetworkAddress() }
    }

    private func showPortBusy(_ port: Int) {
        let alert = NSAlert()
        alert.messageText = "Port \(port) is already in use"
        alert.informativeText = "Another program is using port \(port), so MinusPod cannot start its server. Quit that program and open MinusPod again."
        alert.addButton(withTitle: "Quit")
        alert.addButton(withTitle: "Close")
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn { NSApp.terminate(nil) }
    }

    private func showServerFailure(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "MinusPod stopped working"
        alert.informativeText = message
        alert.addButton(withTitle: "Show Log")
        alert.addButton(withTitle: "Close")
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn { showLog() }
    }
}
