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
            if serverRunning { refresh() } else { apply(nil) }
        }
    }

    private var timer: Timer?
    private var wakeObserver: NSObjectProtocol?
    private var activity: NSObjectProtocol?
    private var polling = false
    private var lastReconnect = Date.distantPast

    private static let pollInterval: TimeInterval = 30
    private static let reconnectGap: TimeInterval = 5

    // Short form for the menu bar status line; nil for a state with nothing useful to show.
    var statusText: String? {
        switch state {
        case "connected": return "connected"
        case "connecting": return "connecting"
        case "reconnecting": return "reconnecting"
        case "offline": return "offline"
        case "limited": return "limited"
        case "address_lost": return "address lost"
        case "secret_rejected": return "secret rejected"
        case "in_use_elsewhere": return "in use elsewhere"
        case "version_not_supported": return "update needed"
        default: return nil
        }
    }

    func start() {
        guard timer == nil else { return }
        let timer = Timer(timeInterval: Self.pollInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.reconnect() }
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        if let observer = wakeObserver { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        wakeObserver = nil
        apply(nil)
    }

    // Takes or drops the idle-sleep assertion to match Culvert and the menu choice; display sleep is never held off.
    func syncAwake() {
        if state != nil && Settings.keepAwakeForCulvert {
            if activity == nil {
                activity = ProcessInfo.processInfo.beginActivity(
                    options: .idleSystemSleepDisabled, reason: "Serving podcast feeds through Culvert")
            }
        } else if let held = activity {
            ProcessInfo.processInfo.endActivity(held)
            activity = nil
        }
    }

    // After a wake or a network change the relay socket is stale, so the server reconnects at once.
    func reconnect() {
        guard serverRunning, state != nil, Date().timeIntervalSince(lastReconnect) >= Self.reconnectGap else { return }
        lastReconnect = Date()
        Task { await CulvertAPI.reconnect() }
    }

    private func refresh() {
        guard serverRunning, !polling else { return }
        polling = true
        Task { [self] in
            let answer = await CulvertAPI.state()
            polling = false
            guard serverRunning, let answer else { return }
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
