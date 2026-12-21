import AppKit
import CoreImage
import Network
import UserNotifications

// Calls the local server's launcher-only endpoints, authenticated by the launcher secret.
enum PairingAPI {
    static let pairingPath = "/api/v1/app/pairing"

    static func send(_ method: String, path: String = pairingPath) async -> (Data, Int)? {
        guard let url = URL(string: "http://127.0.0.1:\(Settings.port)\(path)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 5
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue(ServerEnvironment.launcherSecret, forHTTPHeaderField: "X-MinusPod-Launcher-Secret")
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              let status = (response as? HTTPURLResponse)?.statusCode else { return nil }
        return (data, status)
    }

    // Returns the pairing path, or nil on any failure.
    static func create() async -> String? {
        guard let (data, status) = await send("POST"), status == 201,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let path = json["path"] as? String, path.hasPrefix("/") else { return nil }
        return path
    }

    static func ipPaired() async -> Bool {
        guard let (data, status) = await send("GET"), status == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        return json["ipPaired"] as? Bool ?? false
    }
}

@MainActor
final class PairingWindowController {
    private let window: NSWindow

    init() {
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 400),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        win.title = "Add to My Phone"
        win.isReleasedWhenClosed = false
        window = win
    }

    func show(url: String) {
        let wasVisible = window.isVisible
        window.contentView = makeContent(url: url)
        if let content = window.contentView { window.setContentSize(content.fittingSize) }
        if !wasVisible { window.center() }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    private func makeContent(url: String) -> NSView {
        let width: CGFloat = 280
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 12
        stack.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)

        if let image = Self.qrImage(url, side: 260) {
            let view = NSImageView(image: image)
            view.wantsLayer = true
            view.layer?.magnificationFilter = .nearest
            stack.addArrangedSubview(view)
        }
        let steps = NSTextField(wrappingLabelWithString: "Scan with your phone's camera. Your phone must be on the same network as this Mac.")
        steps.alignment = .center
        let expiry = NSTextField(wrappingLabelWithString: "This code works for 10 minutes.")
        expiry.alignment = .center
        expiry.textColor = .secondaryLabelColor
        let link = NSTextField(wrappingLabelWithString: url)
        link.isSelectable = true
        link.alignment = .center
        link.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        link.textColor = .secondaryLabelColor
        for label in [steps, expiry, link] {
            label.widthAnchor.constraint(equalToConstant: width).isActive = true
            stack.addArrangedSubview(label)
        }
        return stack
    }

    // Integer scale keeps the module edges sharp.
    private static func qrImage(_ text: String, side: CGFloat) -> NSImage? {
        guard let filter = CIFilter(name: "CIQRCodeGenerator") else { return nil }
        filter.setValue(Data(text.utf8), forKey: "inputMessage")
        filter.setValue("M", forKey: "inputCorrectionLevel")
        guard let output = filter.outputImage, output.extent.width > 0 else { return nil }
        let factor = max(1, (side / output.extent.width).rounded(.down))
        let scaled = output.transformed(by: CGAffineTransform(scaleX: factor, y: factor))
        let rep = NSCIImageRep(ciImage: scaled)
        let image = NSImage(size: rep.size)
        image.addRepresentation(rep)
        return image
    }
}

// Warns when this Mac's IPv4 changes and a paired phone depends on the old one.
@MainActor
final class AddressWatcher: NSObject, UNUserNotificationCenterDelegate {
    private let monitor = NWPathMonitor()
    var onPathChange: (() -> Void)?
    private static let savedKey = "lastPrimaryIPv4"

    func start() {
        UNUserNotificationCenter.current().delegate = self
        monitor.pathUpdateHandler = { [weak self] _ in
            Task { @MainActor in
                self?.onPathChange?()
                await self?.check()
            }
        }
        monitor.start(queue: DispatchQueue(label: "MinusPod.AddressWatcher"))
    }

    private func check() async {
        guard let ip = ServerEnvironment.primaryIPv4() else { return }
        let saved = UserDefaults.standard.string(forKey: Self.savedKey)
        guard saved != ip else { return }
        UserDefaults.standard.set(ip, forKey: Self.savedKey)
        guard saved != nil, Settings.allowNetwork, await PairingAPI.ipPaired() else { return }
        await notify()
    }

    private func notify() async {
        let center = UNUserNotificationCenter.current()
        guard (try? await center.requestAuthorization(options: [.alert])) == true else { return }
        let content = UNMutableNotificationContent()
        content.title = "MinusPod address changed"
        content.body = "This Mac's network address changed. Phones added with Add to My Phone need to scan the code again."
        try? await center.add(UNNotificationRequest(identifier: "ip-changed", content: content, trigger: nil))
    }

    // Without this a notification is silent while the app is frontmost.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification, withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner])
    }
}
