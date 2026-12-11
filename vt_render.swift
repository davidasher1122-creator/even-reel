// Even Reel — Native Apple VideoToolbox frame-interpolation & ProRes 422 HQ renderer.
// Uses Apple's VTFrameProcessor (VTFrameRateConversionConfiguration, macOS 15.4+ Apple Silicon)
// to stay in native IOSurface YUV pixel buffers end-to-end: exact source color/NCLC/HDR/rotation
// preservation, zero temp PNGs, and ~10x faster rendering than external RIFE.
//
// Usage:
//   evenreel-vt --check
//   evenreel-vt --job <job.json>

import AVFoundation
import CoreMedia
import CoreVideo
import Foundation
import VideoToolbox

struct PlanItem: Decodable {
    let outIndex: Int
    let kind: String   // "copy" | "mix"
    let srcIndex: Int?
    let a: Int?
    let b: Int?
    let phase: Float?
}

struct JobSpec: Decodable {
    let inputPath: String
    let outputPath: String
    let fpsNum: Int
    let fpsDen: Int
    let codec: String?       // "prores" (default) | "mp4"
    let prefer10Bit: Bool?
    let plan: [PlanItem]
}

func emitJSON(_ dict: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: dict),
       let str = String(data: data, encoding: .utf8) {
        print(str)
        fflush(stdout)
    }
}

func fail(_ message: String) -> Never {
    emitJSON(["type": "error", "message": message])
    fputs("evenreel-vt error: \(message)\n", stderr)
    exit(1)
}

func checkSupport() -> Never {
    var supported = false
    if #available(macOS 15.4, *) {
        supported = VTFrameRateConversionConfiguration.isSupported
    }
    emitJSON([
        "supported": supported,
        "osVersion": ProcessInfo.processInfo.operatingSystemVersionString
    ])
    exit(0)
}

func extractColorProperties(from track: AVAssetTrack) async -> [String: Any]? {
    guard let descs = try? await track.load(.formatDescriptions),
          let desc = descs.first else {
        return nil
    }
    let primaries = CMFormatDescriptionGetExtension(
        desc, extensionKey: kCMFormatDescriptionExtension_ColorPrimaries
    ) as? String
    let transfer = CMFormatDescriptionGetExtension(
        desc, extensionKey: kCMFormatDescriptionExtension_TransferFunction
    ) as? String
    let matrix = CMFormatDescriptionGetExtension(
        desc, extensionKey: kCMFormatDescriptionExtension_YCbCrMatrix
    ) as? String

    var props: [String: Any] = [:]
    if let p = primaries { props[AVVideoColorPrimariesKey] = p }
    if let t = transfer { props[AVVideoTransferFunctionKey] = t }
    if let m = matrix { props[AVVideoYCbCrMatrixKey] = m }

    // AVAssetWriter requires all three keys when AVVideoColorPropertiesKey is provided.
    if props.isEmpty {
        return [
            AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
            AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
            AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2
        ]
    }
    if props[AVVideoColorPrimariesKey] == nil {
        props[AVVideoColorPrimariesKey] = AVVideoColorPrimaries_ITU_R_709_2
    }
    if props[AVVideoTransferFunctionKey] == nil {
        props[AVVideoTransferFunctionKey] = AVVideoTransferFunction_ITU_R_709_2
    }
    if props[AVVideoYCbCrMatrixKey] == nil {
        props[AVVideoYCbCrMatrixKey] = AVVideoYCbCrMatrix_ITU_R_709_2
    }
    return props
}

func isSource10BitOrHDR(track: AVAssetTrack) async -> Bool {
    guard let descs = try? await track.load(.formatDescriptions),
          let desc = descs.first else {
        return false
    }
    if let transfer = CMFormatDescriptionGetExtension(
        desc, extensionKey: kCMFormatDescriptionExtension_TransferFunction
    ) as? String {
        if transfer == (kCMFormatDescriptionTransferFunction_SMPTE_ST_2084_PQ as String) ||
           transfer == (kCMFormatDescriptionTransferFunction_ITU_R_2100_HLG as String) {
            return true
        }
    }
    if let bits = CMFormatDescriptionGetExtension(
        desc, extensionKey: kCMFormatDescriptionExtension_BitsPerComponent
    ) as? NSNumber, bits.intValue >= 10 {
        return true
    }
    let subType = CMFormatDescriptionGetMediaSubType(desc)
    // ProRes / 10-bit HEVC / v210
    if subType == kCMVideoCodecType_AppleProRes422HQ ||
       subType == kCMVideoCodecType_AppleProRes422 ||
       subType == kCMVideoCodecType_AppleProRes4444 ||
       subType == kCMVideoCodecType_AppleProRes4444XQ {
        return true
    }
    return false
}

func choosePixelFormat(supported: [OSType], want10Bit: Bool) -> OSType {
    let preferred10: [OSType] = [
        kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange,
        kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
        kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
    ]
    let preferred8: [OSType] = [
        kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
        kCVPixelFormatType_422YpCbCr8BiPlanarVideoRange,
        kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange
    ]
    for fmt in (want10Bit ? preferred10 : preferred8) {
        if supported.contains(fmt) { return fmt }
    }
    return supported.first ?? kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
}

func resolvePixelBufferAttrs(base: [String: Any], width: Int, height: Int, pixFmt: OSType) -> [String: Any] {
    var req: [String: Any] = [
        kCVPixelBufferPixelFormatTypeKey as String: Int(pixFmt),
        kCVPixelBufferWidthKey as String: width,
        kCVPixelBufferHeightKey as String: height,
        kCVPixelBufferIOSurfacePropertiesKey as String: [:] as [String: Any]
    ]
    var resolved: CFDictionary?
    let list = [base as CFDictionary, req as CFDictionary] as CFArray
    if CVPixelBufferCreateResolvedAttributesDictionary(kCFAllocatorDefault, list, &resolved) == kCVReturnSuccess,
       let dict = resolved as? [String: Any] {
        req = dict
        req[kCVPixelBufferPixelFormatTypeKey as String] = Int(pixFmt)
        req[kCVPixelBufferWidthKey as String] = width
        req[kCVPixelBufferHeightKey as String] = height
        if req[kCVPixelBufferIOSurfacePropertiesKey as String] == nil {
            req[kCVPixelBufferIOSurfacePropertiesKey as String] = [:] as [String: Any]
        }
    }
    return req
}

@available(macOS 15.4, *)
func runJob(_ spec: JobSpec) async throws {
    let inURL = URL(fileURLWithPath: spec.inputPath)
    let outURL = URL(fileURLWithPath: spec.outputPath)
    try? FileManager.default.removeItem(at: outURL)

    let asset = AVURLAsset(url: inURL)
    let videoTracks = try await asset.loadTracks(withMediaType: .video)
    guard let videoTrack = videoTracks.first else {
        fail("No video track found in \(spec.inputPath)")
    }

    let naturalSize = try await videoTrack.load(.naturalSize)
    let preferredTransform = try await videoTrack.load(.preferredTransform)
    let width = Int(round(naturalSize.width))
    let height = Int(round(naturalSize.height))
    guard width > 0 && height > 0 else {
        fail("Invalid video dimensions \(width)x\(height)")
    }

    let colorProps = await extractColorProperties(from: videoTrack)
    let src10Bit = await isSource10BitOrHDR(track: videoTrack)
    let want10Bit = (spec.prefer10Bit ?? false) || src10Bit

    let needsMix = spec.plan.contains { $0.kind == "mix" }

    var vtProcessor: VTFrameProcessor? = nil
    var srcAttrs: [String: Any]
    var dstPool: CVPixelBufferPool? = nil

    if needsMix {
        guard VTFrameRateConversionConfiguration.isSupported else {
            fail("Apple VideoToolbox VTFrameRateConversionConfiguration is not supported on this Mac")
        }
        guard let config = VTFrameRateConversionConfiguration(
            frameWidth: width,
            frameHeight: height,
            usePrecomputedFlow: false,
            qualityPrioritization: .quality,
            revision: .revision1
        ) else {
            fail("Failed to create VTFrameRateConversionConfiguration for \(width)x\(height)")
        }

        let supportedFmts = config.supportedPixelFormats
        let pixFmt = choosePixelFormat(supported: supportedFmts, want10Bit: want10Bit)

        srcAttrs = resolvePixelBufferAttrs(
            base: config.sourcePixelBufferAttributes,
            width: width,
            height: height,
            pixFmt: pixFmt
        )
        let dstAttrs = resolvePixelBufferAttrs(
            base: config.destinationPixelBufferAttributes,
            width: width,
            height: height,
            pixFmt: pixFmt
        )

        var pool: CVPixelBufferPool?
        let poolStatus = CVPixelBufferPoolCreate(
            kCFAllocatorDefault,
            [kCVPixelBufferPoolMinimumBufferCountKey: 6] as CFDictionary,
            dstAttrs as CFDictionary,
            &pool
        )
        guard poolStatus == kCVReturnSuccess, let createdPool = pool else {
            fail("Failed to create destination CVPixelBufferPool (status \(poolStatus))")
        }
        dstPool = createdPool

        let proc = VTFrameProcessor()
        try proc.startSession(configuration: config)
        vtProcessor = proc
    } else {
        let pixFmt: OSType = want10Bit
            ? kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange
            : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        srcAttrs = [
            kCVPixelBufferPixelFormatTypeKey as String: Int(pixFmt),
            kCVPixelBufferWidthKey as String: width,
            kCVPixelBufferHeightKey as String: height,
            kCVPixelBufferIOSurfacePropertiesKey as String: [:] as [String: Any]
        ]
    }

    // Set up AVAssetReader
    let reader = try AVAssetReader(asset: asset)
    let readerOutput = AVAssetReaderTrackOutput(track: videoTrack, outputSettings: srcAttrs)
    readerOutput.alwaysCopiesSampleData = false
    guard reader.canAdd(readerOutput) else {
        fail("Cannot add video track output to AVAssetReader")
    }
    reader.add(readerOutput)
    guard reader.startReading() else {
        fail("AVAssetReader failed to start: \(reader.error?.localizedDescription ?? "unknown")")
    }

    // Set up AVAssetWriter (ProRes 422 HQ .mov or high-bitrate HEVC .mp4, preserving color tags & rotation)
    let isMP4 = (spec.codec?.lowercased() == "mp4")
    let fileType: AVFileType = isMP4 ? .mp4 : .mov
    let writer = try AVAssetWriter(outputURL: outURL, fileType: fileType)
    var videoSettings: [String: Any]
    if isMP4 {
        let fpsVal = Double(spec.fpsNum) / Double(max(1, spec.fpsDen))
        let targetBitrate = max(18_000_000, min(120_000_000, Int(Double(width * height) * fpsVal * 0.35)))
        videoSettings = [
            AVVideoCodecKey: AVVideoCodecType.hevc,
            AVVideoWidthKey: width,
            AVVideoHeightKey: height,
            AVVideoCompressionPropertiesKey: [
                AVVideoAverageBitRateKey: targetBitrate
            ]
        ]
    } else {
        videoSettings = [
            AVVideoCodecKey: AVVideoCodecType.proRes422HQ,
            AVVideoWidthKey: width,
            AVVideoHeightKey: height
        ]
    }
    if let cp = colorProps {
        videoSettings[AVVideoColorPropertiesKey] = cp
    }

    let writerInput = AVAssetWriterInput(mediaType: .video, outputSettings: videoSettings)
    writerInput.expectsMediaDataInRealTime = false
    writerInput.transform = preferredTransform

    let adaptor = AVAssetWriterInputPixelBufferAdaptor(
        assetWriterInput: writerInput,
        sourcePixelBufferAttributes: nil
    )
    guard writer.canAdd(writerInput) else {
        fail("Cannot add video input to AVAssetWriter")
    }
    writer.add(writerInput)
    guard writer.startWriting() else {
        fail("AVAssetWriter failed to start: \(writer.error?.localizedDescription ?? "unknown")")
    }
    writer.startSession(atSourceTime: .zero)

    // Precompute last output index where each source frame is needed so cache stays tiny.
    var lastUsed: [Int: Int] = [:]
    for item in spec.plan {
        if item.kind == "mix", let a = item.a, let b = item.b {
            lastUsed[a] = max(lastUsed[a] ?? -1, item.outIndex)
            lastUsed[b] = max(lastUsed[b] ?? -1, item.outIndex)
        } else if let s = item.srcIndex {
            lastUsed[s] = max(lastUsed[s] ?? -1, item.outIndex)
        }
    }

    var cache: [Int: CVPixelBuffer] = [:]
    var nextDecodeIdx = 0
    var eof = false

    func decodeUpTo(_ targetIdx: Int) {
        while !eof && nextDecodeIdx <= targetIdx {
            guard let sb = readerOutput.copyNextSampleBuffer() else {
                eof = true
                break
            }
            if lastUsed[nextDecodeIdx] != nil, let pb = CMSampleBufferGetImageBuffer(sb) {
                cache[nextDecodeIdx] = pb
            }
            nextDecodeIdx += 1
        }
    }

    func evictThrough(_ outIdx: Int) {
        for (k, lu) in lastUsed where lu <= outIdx {
            cache.removeValue(forKey: k)
        }
    }

    func appendBuffer(_ pb: CVPixelBuffer, outIdx: Int) async {
        while !writerInput.isReadyForMoreMediaData {
            try? await Task.sleep(nanoseconds: 2_000_000)
        }
        let pts = CMTime(
            value: CMTimeValue(outIdx) * CMTimeValue(spec.fpsDen),
            timescale: CMTimeScale(spec.fpsNum)
        )
        if !adaptor.append(pb, withPresentationTime: pts) {
            fail("AVAssetWriter append failed at frame \(outIdx): \(writer.error?.localizedDescription ?? "unknown")")
        }
    }

    func makeDestinationBuffer(propagatingFrom src: CVPixelBuffer) -> CVPixelBuffer {
        var pb: CVPixelBuffer?
        let st = CVPixelBufferPoolCreatePixelBuffer(kCFAllocatorDefault, dstPool!, &pb)
        guard st == kCVReturnSuccess, let dst = pb else {
            fail("Failed to allocate destination CVPixelBuffer (status \(st))")
        }
        CVBufferPropagateAttachments(src, dst)
        return dst
    }

    let totalOut = spec.plan.count
    var outIdx = 0
    var copiedCount = 0
    var interpCount = 0
    var prevPairA: Int? = nil
    var prevPairB: Int? = nil
    var lastProgressReport = Date()

    while outIdx < totalOut {
        let item = spec.plan[outIdx]
        if item.kind == "mix", let a = item.a, let b = item.b, let firstPhase = item.phase {
            // Batch consecutive output frames referencing the exact same (a, b) pair
            var phases: [Float] = [max(0.001, min(0.999, firstPhase))]
            var indices: [Int] = [item.outIndex]
            var look = outIdx + 1
            while look < totalOut {
                let nxt = spec.plan[look]
                if nxt.kind == "mix", nxt.a == a, nxt.b == b, let ph = nxt.phase {
                    phases.append(max(0.001, min(0.999, ph)))
                    indices.append(nxt.outIndex)
                    look += 1
                } else {
                    break
                }
            }

            decodeUpTo(max(a, b))
            guard let bufA = cache[a], let bufB = cache[b] else {
                let fallback = cache[a] ?? cache[b]
                if let fb = fallback {
                    for oi in indices {
                        await appendBuffer(fb, outIdx: oi)
                        copiedCount += 1
                    }
                }
                evictThrough(look - 1)
                outIdx = look
                continue
            }

            let ptsA = CMTime(value: CMTimeValue(a) * CMTimeValue(spec.fpsDen), timescale: CMTimeScale(spec.fpsNum))
            let ptsB = CMTime(value: CMTimeValue(b) * CMTimeValue(spec.fpsDen), timescale: CMTimeScale(spec.fpsNum))
            guard let frameA = VTFrameProcessorFrame(buffer: bufA, presentationTimeStamp: ptsA),
                  let frameB = VTFrameProcessorFrame(buffer: bufB, presentationTimeStamp: ptsB) else {
                fail("Failed creating VTFrameProcessorFrame for pair (\(a), \(b))")
            }

            var dstBuffers: [CVPixelBuffer] = []
            var dstFrames: [VTFrameProcessorFrame] = []
            for (k, ph) in phases.enumerated() {
                let db = makeDestinationBuffer(propagatingFrom: bufA)
                let dur = Double(b - a) * Double(spec.fpsDen) / Double(spec.fpsNum)
                let tSec = (Double(a) * Double(spec.fpsDen) / Double(spec.fpsNum)) + Double(ph) * dur
                let dstPts = CMTime(seconds: tSec, preferredTimescale: CMTimeScale(max(600, spec.fpsNum * 100)))
                guard let df = VTFrameProcessorFrame(buffer: db, presentationTimeStamp: dstPts) else {
                    fail("Failed creating destination VTFrameProcessorFrame #\(k)")
                }
                dstBuffers.append(db)
                dstFrames.append(df)
            }

            let submissionMode: VTFrameRateConversionParameters.SubmissionMode
            if prevPairA == a && prevPairB == b {
                submissionMode = .sequentialReferencesUnchanged
            } else if let pb = prevPairB, a == pb {
                submissionMode = .sequential
            } else {
                submissionMode = .random
            }

            guard let params = VTFrameRateConversionParameters(
                sourceFrame: frameA,
                nextFrame: frameB,
                opticalFlow: nil,
                interpolationPhase: phases,
                submissionMode: submissionMode,
                destinationFrames: dstFrames
            ) else {
                fail("Invalid VTFrameRateConversionParameters for pair (\(a), \(b))")
            }

            try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Void, Error>) in
                vtProcessor!.process(parameters: params) { _, err in
                    if let err = err {
                        cont.resume(throwing: err)
                    } else {
                        cont.resume(returning: ())
                    }
                }
            }

            prevPairA = a
            prevPairB = b

            for (k, oi) in indices.enumerated() {
                await appendBuffer(dstBuffers[k], outIdx: oi)
                interpCount += 1
            }

            evictThrough(look - 1)
            outIdx = look
        } else {
            let sIdx = item.srcIndex ?? item.outIndex
            decodeUpTo(sIdx)
            if let pb = cache[sIdx] {
                await appendBuffer(pb, outIdx: item.outIndex)
                copiedCount += 1
            }
            evictThrough(outIdx)
            outIdx += 1
        }

        let now = Date()
        if now.timeIntervalSince(lastProgressReport) >= 0.4 || outIdx == totalOut {
            lastProgressReport = now
            emitJSON([
                "type": "progress",
                "done": outIdx,
                "total": totalOut,
                "interpolated": interpCount,
                "copied": copiedCount
            ])
        }
    }

    vtProcessor?.endSession()
    writerInput.markAsFinished()
    await writer.finishWriting()
    if writer.status != .completed {
        fail("AVAssetWriter finish failed: \(writer.error?.localizedDescription ?? "unknown")")
    }

    emitJSON([
        "type": "done",
        "outputPath": spec.outputPath,
        "copied": copiedCount,
        "interpolated": interpCount,
        "engine": "Apple VideoToolbox"
    ])
}

// Entry point
let args = CommandLine.arguments
if args.contains("--check") {
    checkSupport()
}
guard let jobFlagIdx = args.firstIndex(of: "--job"), jobFlagIdx + 1 < args.count else {
    fputs("Usage: evenreel-vt --check | --job <job.json>\n", stderr)
    exit(2)
}
let jobPath = args[jobFlagIdx + 1]
guard let data = try? Data(contentsOf: URL(fileURLWithPath: jobPath)),
      let spec = try? JSONDecoder().decode(JobSpec.self, from: data) else {
    fail("Could not read or parse job JSON: \(jobPath)")
}

let sem = DispatchSemaphore(value: 0)
Task {
    do {
        if #available(macOS 15.4, *) {
            try await runJob(spec)
        } else {
            fail("Apple VideoToolbox frame interpolation requires macOS 15.4 or later")
        }
    } catch {
        fail(error.localizedDescription)
    }
    sem.signal()
}
sem.wait()
