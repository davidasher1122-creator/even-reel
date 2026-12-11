// Even Reel — Native macOS SwiftUI Studio App
// Drag-and-drop AI video cadence smoother powered by ~/EvenReel/engine.py
// (Apple VideoToolbox VTFrameProcessor with automatic RIFE GPU fallback).

import AppKit
import Foundation
import SwiftUI
import UniformTypeIdentifiers

let kVideoExtensions: Set<String> = ["mp4", "mov", "m4v", "mkv", "webm", "avi"]

enum OutputCodec: String, CaseIterable, Identifiable {
    case prores = "prores"
    case mp4 = "mp4"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .prores: return "ProRes 422 HQ (.mov)"
        case .mp4: return "HEVC High Quality (.mp4)"
        }
    }
}

enum ClipStatus: Equatable {
    case queued
    case analyzing
    case smoothing(done: Int, total: Int, stage: String)
    case fixed(outputPath: String, seconds: Double, engine: String, unwrapped: Bool)
    case clean
    case failed(message: String)
    case cancelled
}

struct ClipItem: Identifiable {
    let id = UUID()
    let inputPath: String
    var fileName: String { URL(fileURLWithPath: inputPath).lastPathComponent }
    var metaText: String = ""
    var detectedSummary: String = ""
    var status: ClipStatus = .queued
}

@MainActor
final class QueueModel: ObservableObject {
    static let shared = QueueModel()

    @Published var items: [ClipItem] = []
    @Published var customOutputDir: String? = nil
    @Published var codec: OutputCodec = .prores
    @Published var vtAvailable: Bool = false
    @Published var engineBadgeText: String = "Checking engine…"
    @Published var isProcessing: Bool = false
    @Published var isDropTargeted: Bool = false

    private var activeProcess: Process? = nil
    private var activeItemId: UUID? = nil

    let homeDir: String = NSHomeDirectory()
    var evenReelDir: String { (homeDir as NSString).appendingPathComponent("EvenReel") }
    var pythonPath: String { (evenReelDir as NSString).appendingPathComponent("venv/bin/python") }
    var enginePath: String { (evenReelDir as NSString).appendingPathComponent("engine.py") }
    var abxPath: String { (evenReelDir as NSString).appendingPathComponent("abx.py") }
    var vtBinPath: String { (evenReelDir as NSString).appendingPathComponent("vt/evenreel-vt") }
    var logPath: String { (evenReelDir as NSString).appendingPathComponent("last_run.txt") }

    init() {
        checkBackend()
    }

    func checkBackend() {
        let vtPath = self.vtBinPath
        DispatchQueue.global(qos: .userInitiated).async {
            var ok = false
            if FileManager.default.isExecutableFile(atPath: vtPath) {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: vtPath)
                p.arguments = ["--check"]
                let pipe = Pipe()
                p.standardOutput = pipe
                p.standardError = FileHandle.nullDevice
                if (try? p.run()) != nil {
                    p.waitUntilExit()
                    let data = pipe.fileHandleForReading.readDataToEndOfFile()
                    if let s = String(data: data, encoding: .utf8),
                       s.contains("\"supported\":true") || s.contains("\"supported\": true") {
                        ok = true
                    }
                }
            }
            DispatchQueue.main.async {
                self.vtAvailable = ok
                self.engineBadgeText = ok ? "Apple VideoToolbox · Local" : "RIFE GPU · Local"
            }
        }
    }

    func enqueueURLs(_ urls: [URL]) {
        let expanded = expandVideoURLs(urls)
        guard !expanded.isEmpty else { return }
        for path in expanded {
            // Skip duplicate if currently queued or actively running
            let alreadyPending = items.contains { item in
                item.inputPath == path && (item.status == .queued || item.status == .analyzing || {
                    if case .smoothing = item.status { return true }
                    return false
                }())
            }
            if !alreadyPending {
                items.append(ClipItem(inputPath: path))
            }
        }
        processNextIfNeeded()
    }

    func retryItem(_ id: UUID) {
        guard let idx = items.firstIndex(where: { $0.id == id }) else { return }
        items[idx].status = .queued
        items[idx].detectedSummary = ""
        processNextIfNeeded()
    }

    func removeItem(_ id: UUID) {
        if activeItemId == id {
            cancelActive()
        }
        items.removeAll { $0.id == id }
    }

    func clearFinished() {
        items.removeAll { item in
            switch item.status {
            case .fixed, .clean, .failed, .cancelled:
                return true
            default:
                return false
            }
        }
    }

    func cancelActive() {
        if let proc = activeProcess, proc.isRunning {
            proc.terminate()
        }
        if let aid = activeItemId, let idx = items.firstIndex(where: { $0.id == aid }) {
            items[idx].status = .cancelled
        }
    }

    func chooseClips() {
        let panel = NSOpenPanel()
        panel.title = "Choose AI Video Clips"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.movie, .mpeg4Movie, .quickTimeMovie, .avi]
        if panel.runModal() == .OK {
            enqueueURLs(panel.urls)
        }
    }

    func chooseFolder() {
        let panel = NSOpenPanel()
        panel.title = "Choose Folder of Video Clips"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        if panel.runModal() == .OK {
            enqueueURLs(panel.urls)
        }
    }

    func chooseOutputDir() {
        let panel = NSOpenPanel()
        panel.title = "Choose Output Folder"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            customOutputDir = url.path
        }
    }

    func revealInFinder(_ path: String) {
        let url = URL(fileURLWithPath: path)
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            let dir = url.deletingLastPathComponent()
            NSWorkspace.shared.open(dir)
        }
    }

    func openOutputDirInFinder() {
        if let custom = customOutputDir {
            NSWorkspace.shared.open(URL(fileURLWithPath: custom))
            return
        }
        if let lastFixed = items.reversed().compactMap({ item -> String? in
            if case .fixed(let out, _, _, _) = item.status { return out }
            return nil
        }).first {
            revealInFinder(lastFixed)
        }
    }

    func launchABX(originalPath: String, fixedPath: String) {
        let py = pythonPath
        let abx = abxPath
        DispatchQueue.global(qos: .userInitiated).async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: py)
            p.arguments = [abx, originalPath, fixedPath, "--trials", "6", "--open"]
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            try? p.run()
        }
    }

    private func expandVideoURLs(_ urls: [URL]) -> [String] {
        var out: [String] = []
        var seen = Set<String>()
        let fm = FileManager.default

        func addFile(_ path: String) {
            let std = URL(fileURLWithPath: path).standardized.path
            guard !seen.contains(std) else { return }
            let ext = URL(fileURLWithPath: std).pathExtension.lowercased()
            guard kVideoExtensions.contains(ext) else { return }
            if std.hasSuffix("_ER.mov") || std.hasSuffix("_ER2.mov") || std.hasSuffix("_ER.mp4") {
                return
            }
            seen.insert(std)
            out.append(std)
        }

        for url in urls {
            let path = url.path
            var isDir: ObjCBool = false
            guard fm.fileExists(atPath: path, isDirectory: &isDir) else { continue }
            if isDir.boolValue {
                if let enumerator = fm.enumerator(
                    at: url,
                    includingPropertiesForKeys: [.isDirectoryKey],
                    options: [.skipsHiddenFiles]
                ) {
                    for case let fileURL as URL in enumerator {
                        if fileURL.lastPathComponent == "Even Reel" {
                            enumerator.skipDescendants()
                            continue
                        }
                        var subDir: ObjCBool = false
                        if fm.fileExists(atPath: fileURL.path, isDirectory: &subDir), !subDir.boolValue {
                            addFile(fileURL.path)
                        }
                    }
                }
            } else {
                addFile(path)
            }
        }
        return out
    }

    private func processNextIfNeeded() {
        guard !isProcessing else { return }
        guard let nextIdx = items.firstIndex(where: { $0.status == .queued }) else { return }

        isProcessing = true
        let item = items[nextIdx]
        let itemId = item.id
        activeItemId = itemId
        items[nextIdx].status = .analyzing

        let py = pythonPath
        let engine = enginePath
        let clipPath = item.inputPath
        let outDir = customOutputDir
        let codecVal = codec.rawValue
        let logFile = logPath
        let workDir = evenReelDir

        DispatchQueue.global(qos: .userInitiated).async {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: py)
            var args = [
                engine, clipPath,
                "--codec", codecVal,
                "--log", logFile,
                "--events",
                "--no-notify"
            ]
            if let dir = outDir, !dir.isEmpty {
                args += ["--out", dir]
            }
            proc.arguments = args
            proc.currentDirectoryURL = URL(fileURLWithPath: workDir)

            let outPipe = Pipe()
            let errPipe = Pipe()
            proc.standardOutput = outPipe
            proc.standardError = errPipe

            DispatchQueue.main.async {
                self.activeProcess = proc
            }

            var receivedDone = false
            var lineBuffer = ""

            let handleLine: (String) -> Void = { line in
                guard line.hasPrefix("EVENREEL_EVENT:") else { return }
                let jsonStr = String(line.dropFirst("EVENREEL_EVENT:".count))
                guard let data = jsonStr.data(using: .utf8),
                      let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                      let ev = obj["event"] as? String else { return }

                DispatchQueue.main.async {
                    guard let idx = self.items.firstIndex(where: { $0.id == itemId }) else { return }
                    switch ev {
                    case "clip_start":
                        let w = obj["w"] as? Int ?? 0
                        let h = obj["h"] as? Int ?? 0
                        let rate = obj["rate"] as? String ?? ""
                        let frames = obj["frames"] as? Int ?? 0
                        if w > 0 && h > 0 {
                            self.items[idx].metaText = "\(w)×\(h) · \(rate) fps · \(frames)f"
                        }
                    case "analyzed":
                        let summary = obj["summary"] as? String ?? ""
                        let total = obj["total"] as? Int ?? 1
                        let unwrapped = obj["unwrapped_24fps"] as? Bool ?? false
                        self.items[idx].detectedSummary = unwrapped
                            ? "\(summary) → lossless 24 fps unwrap"
                            : summary
                        self.items[idx].status = .smoothing(done: 0, total: total, stage: unwrapped ? "unwrap" : "vt")
                    case "progress":
                        let done = obj["done"] as? Int ?? 0
                        let total = max(1, obj["total"] as? Int ?? 1)
                        let stage = obj["stage"] as? String ?? "vt"
                        self.items[idx].status = .smoothing(done: done, total: total, stage: stage)
                    case "clip_done":
                        receivedDone = true
                        let result = obj["result"] as? String ?? "failed"
                        if let sum = obj["summary"] as? String, !sum.isEmpty {
                            if self.items[idx].detectedSummary.isEmpty {
                                self.items[idx].detectedSummary = sum
                            }
                        }
                        if result == "fixed", let outPath = obj["output"] as? String {
                            let secs = obj["seconds"] as? Double ?? 0
                            let eng = obj["engine"] as? String ?? "videotoolbox"
                            let unwrapped = obj["unwrapped_24fps"] as? Bool ?? false
                            self.items[idx].status = .fixed(
                                outputPath: outPath, seconds: secs, engine: eng, unwrapped: unwrapped
                            )
                        } else if result == "clean" {
                            self.items[idx].status = .clean
                        } else {
                            let errMsg = obj["error"] as? String ?? "Unknown error"
                            self.items[idx].status = .failed(message: errMsg)
                        }
                    default:
                        break
                    }
                }
            }

            outPipe.fileHandleForReading.readabilityHandler = { fh in
                let chunk = fh.availableData
                guard !chunk.isEmpty, let str = String(data: chunk, encoding: .utf8) else { return }
                lineBuffer += str
                while let nl = lineBuffer.firstIndex(of: "\n") {
                    let line = String(lineBuffer[..<nl]).trimmingCharacters(in: .whitespacesAndNewlines)
                    lineBuffer = String(lineBuffer[lineBuffer.index(after: nl)...])
                    if !line.isEmpty { handleLine(line) }
                }
            }

            do {
                try proc.run()
                proc.waitUntilExit()
            } catch {
                DispatchQueue.main.async {
                    if let idx = self.items.firstIndex(where: { $0.id == itemId }) {
                        self.items[idx].status = .failed(message: error.localizedDescription)
                    }
                }
            }

            outPipe.fileHandleForReading.readabilityHandler = nil
            if !lineBuffer.isEmpty {
                handleLine(lineBuffer.trimmingCharacters(in: .whitespacesAndNewlines))
            }
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            let errText = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let termStatus = proc.terminationStatus

            DispatchQueue.main.async {
                if let idx = self.items.firstIndex(where: { $0.id == itemId }) {
                    if !receivedDone && self.items[idx].status != .cancelled {
                        if termStatus != 0 {
                            self.items[idx].status = .failed(
                                message: errText.isEmpty ? "Process exited with code \(termStatus)" : String(errText.suffix(220))
                            )
                        }
                    }
                }
                self.activeProcess = nil
                self.activeItemId = nil
                self.isProcessing = false
                self.processNextIfNeeded()
            }
        }
    }

    var fixedCount: Int {
        items.filter { if case .fixed = $0.status { return true }; return false }.count
    }
    var cleanCount: Int {
        items.filter { $0.status == .clean }.count
    }
    var hasFinishedItems: Bool {
        items.contains {
            switch $0.status {
            case .fixed, .clean, .failed, .cancelled: return true
            default: return false
            }
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        Task { @MainActor in
            QueueModel.shared.enqueueURLs(urls)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }
}

struct ClipRowView: View {
    let item: ClipItem
    @ObservedObject var model: QueueModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                statusIcon
                    .frame(width: 22, height: 22)

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 8) {
                        Text(item.fileName)
                            .font(.system(size: 13.5, weight: .semibold))
                            .lineLimit(1)
                            .truncationMode(.middle)
                        if !item.metaText.isEmpty {
                            Text(item.metaText)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(.secondary)
                        }
                    }
                    statusSubtitle
                }

                Spacer(minLength: 8)

                actionButtons
            }

            if case .smoothing(let done, let total, _) = item.status {
                ProgressView(value: Double(done), total: Double(max(1, total)))
                    .progressViewStyle(.linear)
                    .tint(.accentColor)
            } else if item.status == .analyzing {
                ProgressView()
                    .progressViewStyle(.linear)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.white.opacity(0.05))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(borderColor, lineWidth: 1)
                )
        )
    }

    private var borderColor: Color {
        switch item.status {
        case .fixed: return Color.green.opacity(0.32)
        case .clean: return Color.teal.opacity(0.28)
        case .failed: return Color.red.opacity(0.4)
        case .analyzing, .smoothing: return Color.accentColor.opacity(0.45)
        default: return Color.white.opacity(0.08)
        }
    }

    @ViewBuilder
    private var statusIcon: some View {
        switch item.status {
        case .queued:
            Image(systemName: "clock")
                .foregroundColor(.secondary)
        case .analyzing, .smoothing:
            ProgressView()
                .controlSize(.small)
        case .fixed:
            Image(systemName: "checkmark.circle.fill")
                .foregroundColor(.green)
                .font(.system(size: 16))
        case .clean:
            Image(systemName: "sparkles")
                .foregroundColor(.teal)
                .font(.system(size: 15))
        case .failed:
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundColor(.red)
                .font(.system(size: 15))
        case .cancelled:
            Image(systemName: "xmark.circle")
                .foregroundColor(.secondary)
                .font(.system(size: 15))
        }
    }

    @ViewBuilder
    private var statusSubtitle: some View {
        switch item.status {
        case .queued:
            Text("Queued…")
                .font(.system(size: 11.5))
                .foregroundColor(.secondary)
        case .analyzing:
            Text("Analyzing motion & frame cadence…")
                .font(.system(size: 11.5))
                .foregroundColor(.secondary)
        case .smoothing(let done, let total, let stage):
            let stageLabel = stage == "mux" ? "Muxing bit-exact audio…" :
                             stage == "unwrap" ? "Lossless 25→24 unwrap (\(done)/\(total))…" :
                             "Smoothing (\(done) / \(total))…"
            let detail = item.detectedSummary.isEmpty ? stageLabel : "\(stageLabel) · \(item.detectedSummary)"
            Text(detail)
                .font(.system(size: 11.5))
                .foregroundColor(.secondary)
                .lineLimit(1)
        case .fixed(let outputPath, let seconds, _, let unwrapped):
            VStack(alignment: .leading, spacing: 2) {
                let tag = unwrapped ? "Lossless 24 fps unwrap" : (item.detectedSummary.isEmpty ? "Smoothed" : item.detectedSummary)
                Text(String(format: "Fixed in %.1fs · %@", seconds, tag))
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundColor(.green.opacity(0.95))
                    .lineLimit(1)
                let shortOut = shortenPath(outputPath)
                Text("Saved to: \(shortOut)")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        case .clean:
            Text("Already clean — skipped (no file written)")
                .font(.system(size: 11.5, weight: .medium))
                .foregroundColor(.teal)
        case .failed(let message):
            Text("Failed: \(message)")
                .font(.system(size: 11.5))
                .foregroundColor(.red.opacity(0.9))
                .lineLimit(2)
        case .cancelled:
            Text("Cancelled")
                .font(.system(size: 11.5))
                .foregroundColor(.secondary)
        }
    }

    @ViewBuilder
    private var actionButtons: some View {
        switch item.status {
        case .fixed(let outputPath, _, _, _):
            HStack(spacing: 6) {
                Button {
                    model.revealInFinder(outputPath)
                } label: {
                    Label("Reveal in Finder", systemImage: "folder")
                        .font(.system(size: 11.5, weight: .medium))
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)

                Button {
                    model.launchABX(originalPath: item.inputPath, fixedPath: outputPath)
                } label: {
                    Label("ABX", systemImage: "eye")
                        .font(.system(size: 11.5, weight: .medium))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .help("Open Original vs. Fixed in Video ABX")
            }
        case .analyzing, .smoothing:
            Button("Cancel") {
                model.cancelActive()
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
        case .failed, .cancelled:
            HStack(spacing: 6) {
                Button("Retry") {
                    model.retryItem(item.id)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    model.removeItem(item.id)
                } label: {
                    Image(systemName: "xmark")
                }
                .buttonStyle(.borderless)
                .foregroundColor(.secondary)
            }
        case .queued, .clean:
            Button {
                model.removeItem(item.id)
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11))
            }
            .buttonStyle(.borderless)
            .foregroundColor(.secondary)
        }
    }

    private func shortenPath(_ path: String) -> String {
        let home = NSHomeDirectory()
        if path.hasPrefix(home) {
            return "~" + path.dropFirst(home.count)
        }
        return path
    }
}

struct ContentView: View {
    @ObservedObject var model: QueueModel

    var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider().opacity(0.35)
            outputLocationBar
            Divider().opacity(0.35)

            ZStack {
                if model.items.isEmpty {
                    emptyDropZone
                } else {
                    queueListView
                }

                if model.isDropTargeted {
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.accentColor, style: StrokeStyle(lineWidth: 2.5, dash: [8, 6]))
                        .background(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .fill(Color.accentColor.opacity(0.10))
                        )
                        .padding(14)
                        .allowsHitTesting(false)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            if !model.items.isEmpty {
                Divider().opacity(0.35)
                footerBar
            }
        }
        .frame(minWidth: 680, minHeight: 500)
        .background(Color(NSColor.windowBackgroundColor))
        .onDrop(of: [.fileURL], isTargeted: $model.isDropTargeted) { providers in
            handleDrop(providers)
        }
    }

    private var headerBar: some View {
        HStack(spacing: 12) {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(
                            LinearGradient(
                                colors: [Color.blue, Color.cyan.opacity(0.85)],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                        .frame(width: 34, height: 34)
                    Image(systemName: "film.stack")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundColor(.white)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("Even Reel")
                        .font(.system(size: 16, weight: .bold))
                    Text("AI Video Cadence Smoother")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                }
            }

            Spacer()

            HStack(spacing: 6) {
                Circle()
                    .fill(model.vtAvailable ? Color.green : Color.blue)
                    .frame(width: 7, height: 7)
                Text(model.engineBadgeText)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundColor(.secondary)
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Capsule().fill(Color.white.opacity(0.06)))

            Picker("", selection: $model.codec) {
                ForEach(OutputCodec.allCases) { c in
                    Text(c.label).tag(c)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .frame(width: 185)
            .disabled(model.isProcessing)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 13)
    }

    private var outputLocationBar: some View {
        HStack(spacing: 10) {
            Image(systemName: "folder.badge.gearshape")
                .foregroundColor(.secondary)
                .font(.system(size: 13))
            Text("Output:")
                .font(.system(size: 12, weight: .semibold))
                .foregroundColor(.secondary)

            if let custom = model.customOutputDir {
                Button {
                    NSWorkspace.shared.open(URL(fileURLWithPath: custom))
                } label: {
                    Text(shortenPath(custom))
                        .font(.system(size: 12, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .buttonStyle(.link)
                .help("Open output folder in Finder")
            } else {
                Text("\"Even Reel\" folder next to each source clip")
                    .font(.system(size: 12))
                    .foregroundColor(.primary.opacity(0.85))
            }

            Spacer()

            if model.customOutputDir != nil {
                Button("Reset") {
                    model.customOutputDir = nil
                }
                .buttonStyle(.borderless)
                .font(.system(size: 11.5))
                .foregroundColor(.secondary)
            }

            Button("Choose Output Folder…") {
                model.chooseOutputDir()
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 9)
        .background(Color.white.opacity(0.025))
    }

    private var emptyDropZone: some View {
        VStack(spacing: 16) {
            Image(systemName: "arrow.down.doc.fill")
                .font(.system(size: 38, weight: .light))
                .foregroundColor(.accentColor.opacity(0.9))

            VStack(spacing: 6) {
                Text("Drop AI video clips or folders here")
                    .font(.system(size: 17, weight: .semibold))
                Text("Fixes HappyWan 4-frame stutter, MAGI-2 25→24 pulldown, Wan 2.6 blends, MiniMax jumps & stuck frames.\nAlready-clean clips are skipped automatically. 100% local.")
                    .font(.system(size: 12))
                    .foregroundColor(.secondary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 460)
            }

            HStack(spacing: 10) {
                Button {
                    model.chooseClips()
                } label: {
                    Label("Choose Clips…", systemImage: "film")
                        .padding(.horizontal, 6)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)

                Button {
                    model.chooseFolder()
                } label: {
                    Label("Choose Folder…", systemImage: "folder")
                        .padding(.horizontal, 4)
                }
                .buttonStyle(.bordered)
                .controlSize(.large)
            }
            .padding(.top, 4)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(32)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(Color.white.opacity(0.12), style: StrokeStyle(lineWidth: 1.5, dash: [7, 6]))
                .padding(20)
        )
    }

    private var queueListView: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Clips (\(model.items.count))")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(.secondary)
                Spacer()
                Button {
                    model.chooseClips()
                } label: {
                    Label("Add Clips", systemImage: "plus")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    model.chooseFolder()
                } label: {
                    Label("Add Folder", systemImage: "folder.badge.plus")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
            .padding(.horizontal, 18)
            .padding(.top, 12)
            .padding(.bottom, 8)

            ScrollView {
                LazyVStack(spacing: 8) {
                    ForEach(model.items) { item in
                        ClipRowView(item: item, model: model)
                    }
                }
                .padding(.horizontal, 18)
                .padding(.bottom, 16)
            }
        }
    }

    private var footerBar: some View {
        HStack(spacing: 12) {
            let fixed = model.fixedCount
            let clean = model.cleanCount
            if model.isProcessing {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("Smoothing in progress… drop more clips anytime to queue.")
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                }
            } else {
                Text("\(fixed) fixed · \(clean) already clean")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundColor(.secondary)
            }

            Spacer()

            if model.fixedCount > 0 {
                Button {
                    model.openOutputDirInFinder()
                } label: {
                    Label("Open Output Folder", systemImage: "folder")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            if model.hasFinishedItems {
                Button("Clear Finished") {
                    model.clearFinished()
                }
                .buttonStyle(.borderless)
                .font(.system(size: 12))
                .foregroundColor(.secondary)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 10)
        .background(Color.white.opacity(0.02))
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        var matched = false
        let group = DispatchGroup()
        var urls: [URL] = []
        let lock = NSLock()

        for provider in providers {
            if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                matched = true
                group.enter()
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    defer { group.leave() }
                    var resolved: URL? = nil
                    if let data = item as? Data {
                        resolved = URL(dataRepresentation: data, relativeTo: nil)
                    } else if let url = item as? URL {
                        resolved = url
                    }
                    if let u = resolved {
                        lock.lock()
                        urls.append(u)
                        lock.unlock()
                    }
                }
            }
        }

        group.notify(queue: .main) {
            if !urls.isEmpty {
                model.enqueueURLs(urls)
            }
        }
        return matched
    }

    private func shortenPath(_ path: String) -> String {
        let home = NSHomeDirectory()
        if path.hasPrefix(home) {
            return "~" + path.dropFirst(home.count)
        }
        return path
    }
}

@main
struct EvenReelDesktopApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @StateObject private var model = QueueModel.shared

    var body: some Scene {
        WindowGroup("Even Reel") {
            ContentView(model: model)
                .preferredColorScheme(.dark)
        }
        .windowStyle(.titleBar)
        .defaultSize(width: 740, height: 540)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("Choose Clips…") {
                    model.chooseClips()
                }
                .keyboardShortcut("o", modifiers: .command)

                Button("Choose Folder…") {
                    model.chooseFolder()
                }
                .keyboardShortcut("o", modifiers: [.command, .shift])
            }
        }
    }
}
