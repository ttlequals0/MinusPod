import Foundation

enum Settings {
    private static let defaults = UserDefaults.standard

    static var port: Int {
        let p = defaults.integer(forKey: "port")
        return (1...65535).contains(p) ? p : 8000
    }

    // On unless the user turned it off: podcast apps on other devices must reach the server.
    static var allowNetwork: Bool {
        get { defaults.object(forKey: "allowNetwork") as? Bool ?? true }
        set { defaults.set(newValue, forKey: "allowNetwork") }
    }

    // On unless the user turned it off: a sleeping Mac answers every remote feed request with an error.
    static var keepAwakeForCulvert: Bool {
        get { defaults.object(forKey: "keepAwakeForCulvert") as? Bool ?? true }
        set { defaults.set(newValue, forKey: "keepAwakeForCulvert") }
    }

    static var didPrefetchModel: Bool {
        get { defaults.bool(forKey: "didPrefetchModel") }
        set { defaults.set(newValue, forKey: "didPrefetchModel") }
    }

    static var resources: URL { Bundle.main.resourceURL ?? Bundle.main.bundleURL }
    static var pythonURL: URL { resources.appendingPathComponent("python/bin/python3.12") }
    static var srcDir: URL { resources.appendingPathComponent("app/src", isDirectory: true) }
    static var gunicornConf: URL { resources.appendingPathComponent("app/gunicorn.conf.py") }

    static var logDir: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/MinusPod", isDirectory: true)
    }
    static var logFile: URL { logDir.appendingPathComponent("minuspod.log") }
    static var consoleLogFile: URL { logDir.appendingPathComponent("server-console.log") }

    static var dataDir: URL {
        if let d = ProcessInfo.processInfo.environment["DATA_DIR"], !d.isEmpty {
            return URL(fileURLWithPath: d, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/MinusPod", isDirectory: true)
    }

    static var localBase: String { "http://localhost:\(port)" }
    static var uiURL: URL { URL(string: "\(localBase)/ui/")! }
    static var healthURL: URL { URL(string: "http://127.0.0.1:\(port)/api/v1/health")! }
}
