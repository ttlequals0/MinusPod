import Foundation
import Darwin

@MainActor
final class ServerController {
    enum State { case stopped, starting, running }

    private(set) var state: State = .stopped
    var onStateChange: (() -> Void)?
    var onReady: (() -> Void)?
    var onPortBusy: ((Int) -> Void)?
    var onGaveUp: ((String) -> Void)?

    private var pid: pid_t = 0
    private var groupID: pid_t = 0
    private var exitSource: DispatchSourceProcess?
    private var generation = 0
    private var intentionalStop = false
    private var restartTimes: [Date] = []
    private var cleaningUp = false
    private var logTimer: Timer?

    private static let backoff: [TimeInterval] = [2, 5, 15]
    private static let readyTimeout: TimeInterval = 180
    private static let stopTimeout: TimeInterval = 10

    var isActive: Bool { pid != 0 || groupID != 0 }

    func start() {
        guard pid == 0, !cleaningUp else { return }
        let port = Settings.port
        if Self.portIsFree(port) {
            launch()
            return
        }
        // Stopping a leftover server takes seconds, so keep it off the main thread.
        cleaningUp = true
        let cleanupGeneration = generation
        setState(.starting)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            Self.stopOrphanedServer(port: port)
            DispatchQueue.main.async {
                MainActor.assumeIsolated { self?.finishCleanup(port: port, generation: cleanupGeneration) }
            }
        }
    }

    private func finishCleanup(port: Int, generation requestedGeneration: Int) {
        cleaningUp = false
        guard generation == requestedGeneration else {
            if !intentionalStop { start() }
            return
        }
        guard Self.portIsFree(port) else {
            setState(.stopped)
            onPortBusy?(port)
            return
        }
        launch()
    }

    private func launch() {
        try? FileManager.default.createDirectory(at: Settings.logDir, withIntermediateDirectories: true)
        intentionalStop = false
        generation += 1
        guard spawn() else {
            setState(.stopped)
            onGaveUp?("The server process could not be started.")
            return
        }
        setState(.starting)
        startLogTimer()
        poll(gen: generation, deadline: Date().addingTimeInterval(Self.readyTimeout))
    }

    func restart() {
        stop { [weak self] in
            self?.restartTimes.removeAll()
            self?.intentionalStop = false
            self?.start()
        }
    }

    // SIGTERM to the server, SIGKILL to the whole group after the timeout.
    func stop(completion: @escaping () -> Void) {
        intentionalStop = true
        generation += 1
        guard groupID != 0 else {
            setState(.stopped)
            completion()
            return
        }
        // Only the leader: gunicorn forwards the signal, and a worker that gets it twice skips its drain.
        kill(pid != 0 ? pid : -groupID, SIGTERM)
        waitForGroupExit(deadline: Date().addingTimeInterval(Self.stopTimeout), completion: completion)
    }

    func killNow() {
        if groupID != 0 { kill(-groupID, SIGKILL) }
    }

    private func waitForGroupExit(deadline: Date, completion: @escaping () -> Void) {
        if groupID == 0 || !Self.groupExists(groupID) {
            if pid == 0 { groupID = 0 }
            setState(.stopped)
            completion()
            return
        }
        if Date() >= deadline {
            kill(-groupID, SIGKILL)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                self?.groupID = 0
                self?.setState(.stopped)
                completion()
            }
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in
            self?.waitForGroupExit(deadline: deadline, completion: completion)
        }
    }

    // A force-killed launcher leaves its server holding the port; stop it before starting a new one.
    private nonisolated static func stopOrphanedServer(port: Int) {
        let pids = listenerPIDs(port).filter(isBundledServer)
        guard !pids.isEmpty else { return }
        pids.forEach { kill($0, SIGTERM) }
        for _ in 0..<50 {
            if !pids.contains(where: { kill($0, 0) == 0 }) { break }
            usleep(100_000)
        }
        pids.forEach { kill($0, SIGKILL) }
        usleep(300_000)
    }

    private nonisolated static func listenerPIDs(_ port: Int) -> [pid_t] {
        let lsof = Process()
        lsof.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        lsof.arguments = ["-nP", "-t", "-iTCP:\(port)", "-sTCP:LISTEN"]
        let pipe = Pipe()
        lsof.standardOutput = pipe
        lsof.standardError = FileHandle.nullDevice
        guard (try? lsof.run()) != nil else { return [] }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        lsof.waitUntilExit()
        return String(decoding: data, as: UTF8.self)
            .split(whereSeparator: \.isNewline).compactMap { pid_t($0) }
    }

    private nonisolated static func isBundledServer(_ pid: pid_t) -> Bool {
        let suffix = "/Contents/Resources/python/bin/" + Settings.pythonURL.lastPathComponent
        var buf = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
        return proc_pidpath(pid, &buf, UInt32(buf.count)) > 0
            && String(cString: buf).hasSuffix(suffix)
    }

    private static func groupExists(_ gid: pid_t) -> Bool {
        kill(-gid, 0) == 0 || errno != ESRCH
    }

    private func setState(_ new: State) {
        state = new
        onStateChange?()
    }

    // MARK: spawn

    private func spawn() -> Bool {
        let python = Settings.pythonURL.path
        let args = [python, "-m", "gunicorn", "-c", Settings.gunicornConf.path, "main_app:app"]
        let env = ServerEnvironment.make().map { "\($0.key)=\($0.value)" }

        var attr: posix_spawnattr_t? = nil
        posix_spawnattr_init(&attr)
        defer { posix_spawnattr_destroy(&attr) }
        var allSignals = sigset_t()
        sigfillset(&allSignals)
        var noSignals = sigset_t()
        sigemptyset(&noSignals)
        // The launcher ignores SIGTERM; reset it so the child does not inherit that.
        posix_spawnattr_setsigdefault(&attr, &allSignals)
        posix_spawnattr_setsigmask(&attr, &noSignals)
        posix_spawnattr_setpgroup(&attr, 0)
        posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK))

        var actions: posix_spawn_file_actions_t? = nil
        posix_spawn_file_actions_init(&actions)
        defer { posix_spawn_file_actions_destroy(&actions) }
        let console = Settings.consoleLogFile.path
        if Self.consoleLogIsLarge() {
            try? FileManager.default.removeItem(atPath: console + ".1")
            try? FileManager.default.moveItem(atPath: console, toPath: console + ".1")
        }
        chmod(console, 0o600)  // a log created by an earlier version is world-readable
        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_addopen(&actions, 1, console, O_WRONLY | O_CREAT | O_APPEND, 0o600)
        posix_spawn_file_actions_addopen(&actions, 2, console, O_WRONLY | O_CREAT | O_APPEND, 0o600)

        let argv: [UnsafeMutablePointer<CChar>?] = args.map { strdup($0) } + [nil]
        let envp: [UnsafeMutablePointer<CChar>?] = env.map { strdup($0) } + [nil]
        defer {
            argv.forEach { free($0) }
            envp.forEach { free($0) }
        }

        // posix_spawn has no portable cwd action in older SDKs; the launcher needs no cwd of its own.
        guard chdir(Settings.srcDir.path) == 0 else { return false }

        var child: pid_t = 0
        let rc = posix_spawn(&child, python, &actions, &attr, argv, envp)
        guard rc == 0 else {
            NSLog("MinusPod: posix_spawn failed with code %d", rc)
            return false
        }
        pid = child
        groupID = child
        watchExit(of: child)
        return true
    }

    private func watchExit(of child: pid_t) {
        let source = DispatchSource.makeProcessSource(identifier: child, eventMask: .exit, queue: .main)
        source.setEventHandler { [weak self] in self?.reap(child) }
        source.resume()
        exitSource = source
        // The child may have exited before the source was armed.
        var status: Int32 = 0
        if waitpid(child, &status, WNOHANG) == child {
            DispatchQueue.main.async { [weak self] in self?.handleExit(child, status: status) }
            source.cancel()
            exitSource = nil
        }
    }

    private func reap(_ child: pid_t) {
        var status: Int32 = 0
        _ = waitpid(child, &status, 0)
        exitSource?.cancel()
        exitSource = nil
        handleExit(child, status: status)
    }

    private func handleExit(_ child: pid_t, status: Int32) {
        guard child == pid else { return }
        pid = 0
        if intentionalStop { return }
        // Stragglers from the dead leader would keep the port busy.
        if groupID != 0 { kill(-groupID, SIGKILL) }
        groupID = 0
        generation += 1
        NSLog("MinusPod: server exited unexpectedly (status %d)", status)
        setState(.stopped)
        scheduleRestart()
    }

    private func scheduleRestart() {
        let now = Date()
        restartTimes.removeAll { now.timeIntervalSince($0) > 300 }
        guard restartTimes.count < Self.backoff.count else {
            onGaveUp?("The server stopped several times in a row and was not restarted.")
            return
        }
        let delay = Self.backoff[restartTimes.count]
        restartTimes.append(now)
        let gen = generation
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.generation == gen, self.pid == 0 else { return }
            self.start()
        }
    }

    // MARK: console log

    private static func consoleLogIsLarge() -> Bool {
        let size = (try? FileManager.default.attributesOfItem(atPath: Settings.consoleLogFile.path))?[.size] as? Int
        return (size ?? 0) > 10_000_000
    }

    // The server holds the file open with O_APPEND, so truncating in place is safe.
    private func startLogTimer() {
        guard logTimer == nil else { return }
        let timer = Timer(timeInterval: 600, repeats: true) { _ in
            MainActor.assumeIsolated {
                guard ServerController.consoleLogIsLarge() else { return }
                let console = Settings.consoleLogFile.path
                try? FileManager.default.removeItem(atPath: console + ".1")
                try? FileManager.default.copyItem(atPath: console, toPath: console + ".1")
                // Lines written between the copy and the truncate are lost; the server keeps the file open, so it cannot be renamed.
                truncate(console, 0)
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        logTimer = timer
    }

    // MARK: readiness

    private func poll(gen: Int, deadline: Date) {
        guard gen == generation, state == .starting else { return }
        if Date() >= deadline {
            // Stop it so the app is not left showing "Starting..." with a dead poll.
            stop { [weak self] in self?.onGaveUp?("The server did not become ready within 3 minutes.") }
            return
        }
        var request = URLRequest(url: Settings.healthURL)
        request.timeoutInterval = 2
        request.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: request) { [weak self] _, response, _ in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200
            Task { @MainActor in
                guard let self, gen == self.generation, self.state == .starting else { return }
                if ok {
                    self.setState(.running)
                    self.onReady?()
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                        self?.poll(gen: gen, deadline: deadline)
                    }
                }
            }
        }.resume()
    }

    // MARK: port check

    private static func portIsFree(_ port: Int) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return true }
        defer { close(fd) }

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)

        // A connect probe catches listeners bound to a specific address.
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let connected = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if connected == 0 { return false }

        let probe = socket(AF_INET, SOCK_STREAM, 0)
        guard probe >= 0 else { return true }
        defer { close(probe) }
        var on: Int32 = 1
        setsockopt(probe, SOL_SOCKET, SO_REUSEADDR, &on, socklen_t(MemoryLayout<Int32>.size))
        addr.sin_addr.s_addr = in_addr_t(0)
        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(probe, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return bound == 0
    }
}
