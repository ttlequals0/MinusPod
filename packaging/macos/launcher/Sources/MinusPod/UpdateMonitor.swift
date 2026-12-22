import AppKit
import UserNotifications

struct UpdateNotice {
    let version: String
    let releaseURL: URL?
    let downloadURL: URL?
}

// Calls the local server's launcher-only update and activity endpoints.
enum UpdateAPI {
    // The announced update, .some(nil) when none is announced, or nil when the server does not answer.
    static func notice() async -> UpdateNotice?? {
        guard let (data, status) = await PairingAPI.send("GET", path: "/api/v1/app/update"), status == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let available = json["updateAvailable"] as? Bool else { return nil }
        guard available, let version = json["version"] as? String else { return .some(nil) }
        return .some(UpdateNotice(
            version: version,
            releaseURL: webURL(json["releaseUrl"]),
            downloadURL: webURL(json["macDownloadUrl"])))
    }

    // Episodes processing now, or nil when the server does not answer in time.
    static func processingCount() async -> Int? {
        guard let (data, status) = await PairingAPI.send("GET", path: "/api/v1/app/processing", timeout: 2), status == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return json["count"] as? Int
    }

    private static func webURL(_ value: Any?) -> URL? {
        guard let text = value as? String, let url = URL(string: text), url.scheme == "https" else { return nil }
        return url
    }
}

// Follows the server's update notice for the menu item and posts one notification per new version.
@MainActor
final class UpdateMonitor: NSObject, UNUserNotificationCenterDelegate {
    // The announced update while there is one, nil otherwise or while the server is not running.
    private(set) var notice: UpdateNotice?
    var onChange: (() -> Void)?
    var serverRunning = false {
        didSet {
            guard serverRunning != oldValue else { return }
            generation += 1
            if serverRunning { refresh() } else { apply(nil) }
        }
    }

    private var timer: Timer?
    private var polling = false
    private var stopped = false
    private var generation = 0

    // The server caches the GitHub answer for hours, so a slow local poll is enough.
    private static let pollInterval: TimeInterval = 30 * 60
    private static let notifiedKey = "lastNotifiedUpdateVersion"

    func start() {
        guard timer == nil else { return }
        stopped = false
        UNUserNotificationCenter.current().delegate = self
        let timer = Timer(timeInterval: Self.pollInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
        refresh()
    }

    func stop() {
        stopped = true
        generation += 1
        timer?.invalidate()
        timer = nil
        apply(nil)
    }

    func openDownload() {
        guard let url = notice?.downloadURL else { return }
        NSWorkspace.shared.open(url)
    }

    func openReleaseNotes() {
        guard let url = notice?.releaseURL else { return }
        NSWorkspace.shared.open(url)
    }

    private func refresh() {
        guard !stopped, serverRunning, !polling else { return }
        polling = true
        let requestedGeneration = generation
        Task { [self] in
            let answer = await UpdateAPI.notice()
            polling = false
            guard !stopped, serverRunning else { return }
            guard generation == requestedGeneration else {
                refresh()
                return
            }
            guard let answer else { return }
            apply(answer)
        }
    }

    private func apply(_ new: UpdateNotice?) {
        let changed = new?.version != notice?.version
        notice = new
        if changed { onChange?() }
        if let new, UserDefaults.standard.string(forKey: Self.notifiedKey) != new.version {
            UserDefaults.standard.set(new.version, forKey: Self.notifiedKey)
            Task { await notify(new) }
        }
    }

    private func notify(_ update: UpdateNotice) async {
        let center = UNUserNotificationCenter.current()
        guard (try? await center.requestAuthorization(options: [.alert])) == true else { return }
        let content = UNMutableNotificationContent()
        content.title = "MinusPod \(update.version) is available"
        content.body = "Click to download the update."
        if let url = update.downloadURL ?? update.releaseURL { content.userInfo = ["url": url.absoluteString] }
        try? await center.add(UNNotificationRequest(identifier: "update-available", content: content, trigger: nil))
    }

    // Without this a notification is silent while the app is frontmost.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification, withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler completionHandler: @escaping () -> Void) {
        let link = response.notification.request.content.userInfo["url"] as? String
        DispatchQueue.main.async {
            if let link, let url = URL(string: link), url.scheme == "https" { NSWorkspace.shared.open(url) }
        }
        completionHandler()
    }
}
