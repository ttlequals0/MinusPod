import AppKit

// Calls the local server's Culvert endpoints, authenticated by the launcher secret.
enum CulvertAPI {
    // Whether Culvert is on and its connection state, or nil when the server does not answer.
    static func state() async -> (enabled: Bool, state: String)? {
        guard let (data, status) = await PairingAPI.send("GET", path: "/api/v1/app/culvert"), status == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let enabled = json["enabled"] as? Bool,
              let state = json["state"] as? String else { return nil }
        return (enabled, state)
    }

    static func reconnect() async {
        _ = await PairingAPI.send("POST", path: "/api/v1/app/culvert/reconnect")
    }
}

// Follows the server's Culvert state: keeps the Mac from idle sleep while it is on and asks it to reconnect after wake.
@MainActor
final class CulvertMonitor {
    // The server's Culvert state while it is on, nil while it is off or the server is not running.
    private(set) var state: String?
    var onChange: (() -> Void)?
    var serverRunning = false {
        didSet {
            guard serverRunning != oldValue else { return }
            generation += 1
            if serverRunning { refresh() } else { apply(nil) }
        }
    }

    private var timer: Timer?
    private var wakeObserver: NSObjectProtocol?
    private var activity: NSObjectProtocol?
    private var polling = false
    private var stopped = false
    private var generation = 0
    private var lastReconnect = Date.distantPast

    private static let pollInterval: TimeInterval = 30
    private static let reconnectGap: TimeInterval = 5

    // Short form for the menu bar status line; nil for a state with nothing useful to show.
    var statusText: String? {
        guard let current = state, current != "unknown", current != "disabled" else { return nil }
        return current == "version_not_supported" ? "update needed" : current.replacingOccurrences(of: "_", with: " ")
    }

    func start() {
        guard timer == nil else { return }
        stopped = false
        let timer = Timer(timeInterval: Self.pollInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
        refresh()
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.reconnect() }
        }
    }

    func stop() {
        stopped = true
        generation += 1
        timer?.invalidate()
        timer = nil
        if let observer = wakeObserver { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        wakeObserver = nil
        apply(nil)
    }

    // Takes or drops the idle-sleep assertion to match Culvert and the menu choice; display sleep is never held off.
    func syncAwake() {
        if !stopped && state != nil && Settings.keepAwakeForCulvert {
            if activity == nil {
                activity = ProcessInfo.processInfo.beginActivity(
                    options: .idleSystemSleepDisabled, reason: "Serving podcast feeds through Culvert")
                NSLog("MinusPod: idle sleep held off for Culvert")
            }
        } else if let held = activity {
            ProcessInfo.processInfo.endActivity(held)
            activity = nil
            NSLog("MinusPod: idle sleep no longer held off")
        }
    }

    // After a wake or a network change the relay socket is stale, so the server reconnects at once.
    func reconnect() {
        guard !stopped, serverRunning, state != nil, Date().timeIntervalSince(lastReconnect) >= Self.reconnectGap else { return }
        lastReconnect = Date()
        Task { await CulvertAPI.reconnect() }
    }

    private func refresh() {
        guard !stopped, serverRunning, !polling else { return }
        polling = true
        let requestedGeneration = generation
        Task { [self] in
            let answer = await CulvertAPI.state()
            polling = false
            guard !stopped, serverRunning else { return }
            guard generation == requestedGeneration else {
                refresh()
                return
            }
            guard let answer else { return }
            apply(answer.enabled ? answer.state : nil)
        }
    }

    private func apply(_ new: String?) {
        let changed = new != state
        state = new
        syncAwake()
        if changed { onChange?() }
    }
}
