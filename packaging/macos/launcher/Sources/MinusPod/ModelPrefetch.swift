import Foundation

@MainActor
final class ModelPrefetch {
    var onProgress: ((Int?) -> Void)?
    var onFinish: ((Bool) -> Void)?

    private var process: Process?
    private var buffer = Data()
    private var cancelled = false

    var isRunning: Bool { process != nil }

    func start() {
        guard process == nil else { return }
        let p = Process()
        p.executableURL = Settings.pythonURL
        p.arguments = ["-m", "transcribe_helper", "--prefetch-parakeet"]
        p.currentDirectoryURL = Settings.srcDir
        p.environment = ServerEnvironment.make()
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice

        out.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            Task { @MainActor in self?.consume(data) }
        }
        p.terminationHandler = { [weak self] proc in
            let ok = proc.terminationStatus == 0 && proc.terminationReason == .exit
            Task { @MainActor in self?.finished(ok) }
        }

        do {
            cancelled = false
            try p.run()
            process = p
        } catch {
            NSLog("MinusPod: model download could not start: %@", error.localizedDescription)
            onFinish?(false)
        }
    }

    func cancel() {
        cancelled = true
        process?.terminate()
    }

    private func finished(_ ok: Bool) {
        process = nil
        buffer.removeAll()
        onProgress?(nil)
        if !cancelled { onFinish?(ok) }
    }

    private func consume(_ data: Data) {
        buffer.append(data)
        while let nl = buffer.firstIndex(of: 0x0A) {
            let line = buffer.subdata(in: buffer.startIndex..<nl)
            buffer.removeSubrange(buffer.startIndex...nl)
            handle(line)
        }
    }

    private func handle(_ line: Data) {
        guard let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
              let event = obj["event"] as? String else { return }
        switch event {
        case "progress":
            guard let done = (obj["done"] as? NSNumber)?.doubleValue,
                  let total = (obj["total"] as? NSNumber)?.doubleValue, total > 0 else { return }
            onProgress?(min(100, Int(done * 100 / total)))
        case "error":
            NSLog("MinusPod: model download error: %@", (obj["message"] as? String) ?? "unknown")
        default:
            break
        }
    }
}
