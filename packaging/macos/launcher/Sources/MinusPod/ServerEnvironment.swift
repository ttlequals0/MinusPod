import Foundation
import Darwin

enum ServerEnvironment {
    static func networkAddress() -> String {
        "http://\(networkHost()):\(Settings.port)"
    }

    // Feed address the server uses until one is saved in Settings, so setup never asks for it.
    static func feedAddress() -> String {
        Settings.allowNetwork ? networkAddress() : Settings.localBase
    }

    // Random per launcher run, shared by every server restart.
    static let launcherSecret: String = {
        var rng = SystemRandomNumberGenerator()
        return (0..<32).map { _ in String(format: "%02x", UInt8.random(in: 0...255, using: &rng)) }.joined()
    }()

    // The Mac's mDNS name, or nil when the host name is a real domain.
    static func localName() -> String? {
        let name = ProcessInfo.processInfo.hostName
        if name.hasSuffix(".local") { return name }
        return name.contains(".") ? nil : name + ".local"
    }

    static func make() -> [String: String] {
        let parent = ProcessInfo.processInfo.environment
        let res = Settings.resources.path
        let bind = Settings.allowNetwork ? "0.0.0.0" : "127.0.0.1"

        // Static defaults live in server.env; the values below are per-launch.
        var env = staticDefaults()
        env.merge([
            "HOME": parent["HOME"] ?? NSHomeDirectory(),
            "USER": parent["USER"] ?? NSUserName(),
            "TMPDIR": parent["TMPDIR"] ?? NSTemporaryDirectory(),
            "LANG": parent["LANG"] ?? "en_US.UTF-8",
            "PATH": "\(res)/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "DYLD_FALLBACK_LIBRARY_PATH": "\(res)/lib",
            "GUNICORN_BIND": "\(bind):\(Settings.port)",
            "MINUSPOD_APP_BASE_URL": feedAddress(),
            "MINUSPOD_YTDLP_PATH": "\(res)/bin/yt-dlp",
            "MINUSPOD_LOG_FILE": Settings.logFile.path,
        ]) { _, new in new }
        if let local = localName() { env["MINUSPOD_APP_LOCAL_NAME"] = local }
        // Developer overrides, applied last so they win.
        for (key, value) in parent where key == "DATA_DIR" || key.hasPrefix("MINUSPOD_") {
            env[key] = value
        }
        // Set after the overrides: the launcher must know the secret it sends.
        env["MINUSPOD_APP_LAUNCHER_SECRET"] = launcherSecret
        return env
    }

    private static func staticDefaults() -> [String: String] {
        let file = Settings.resources.appendingPathComponent("server.env")
        guard let text = try? String(contentsOf: file, encoding: .utf8) else {
            NSLog("MinusPod: server.env is missing from the app bundle")
            return [:]
        }
        var result: [String: String] = [:]
        for line in text.split(whereSeparator: \.isNewline) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty, !trimmed.hasPrefix("#"),
                  let eq = trimmed.firstIndex(of: "=") else { continue }
            result[String(trimmed[..<eq])] = String(trimmed[trimmed.index(after: eq)...])
        }
        return result
    }

    // mDNS names (.local) work for phones; other names may not resolve, so use the IPv4.
    private static func networkHost() -> String {
        let name = ProcessInfo.processInfo.hostName
        if name.hasSuffix(".local") { return name }
        if let ip = primaryIPv4() { return ip }
        return name.contains(".") ? name : name + ".local"
    }

    static func primaryIPv4() -> String? {
        var head: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&head) == 0, let first = head else { return nil }
        defer { freeifaddrs(head) }

        var found: [String: String] = [:]
        var cursor: UnsafeMutablePointer<ifaddrs>? = first
        while let ifa = cursor {
            defer { cursor = ifa.pointee.ifa_next }
            let flags = Int32(ifa.pointee.ifa_flags)
            guard flags & IFF_UP != 0, flags & IFF_LOOPBACK == 0,
                  let addr = ifa.pointee.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            let rc = getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count),
                                 nil, 0, NI_NUMERICHOST)
            if rc == 0 { found[String(cString: ifa.pointee.ifa_name)] = String(cString: host) }
        }
        if let ip = found["en0"] ?? found["en1"] { return ip }
        return found.filter { $0.key.hasPrefix("en") }.sorted { $0.key < $1.key }.first?.value
    }
}
