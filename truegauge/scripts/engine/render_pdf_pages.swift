import Foundation
import PDFKit
import AppKit

guard CommandLine.arguments.count >= 3 else {
    fputs("Usage: swift render_pdf_pages.swift <input.pdf> <output_dir> [dpi] [text_json_out]\n", stderr)
    exit(2)
}

let pdfPath = CommandLine.arguments[1]
let outDir = CommandLine.arguments[2]
let dpi = CommandLine.arguments.count >= 4 ? (Double(CommandLine.arguments[3]) ?? 150.0) : 150.0
let textOutPath: String? = CommandLine.arguments.count >= 5 ? CommandLine.arguments[4] : nil
let scale = CGFloat(dpi / 72.0)

guard let doc = PDFDocument(url: URL(fileURLWithPath: pdfPath)) else {
    fputs("ERROR: Failed to open PDF: \(pdfPath)\n", stderr)
    exit(1)
}

let fm = FileManager.default
try? fm.createDirectory(atPath: outDir, withIntermediateDirectories: true)

let pageCount = doc.pageCount
var pageMetaList: [[String: Any]] = []

for idx in 0..<pageCount {
    guard let page = doc.page(at: idx) else { continue }
    let bounds = page.bounds(for: .mediaBox)
    let width = Int(round(bounds.width * scale))
    let height = Int(round(bounds.height * scale))
    let orient = bounds.width > bounds.height ? "landscape" : "portrait"

    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: width,
        pixelsHigh: height,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        fputs("ERROR: Failed to create bitmap for page \(idx + 1)\n", stderr)
        exit(1)
    }

    NSGraphicsContext.saveGraphicsState()
    guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
        fputs("ERROR: Failed to create NSGraphicsContext\n", stderr)
        exit(1)
    }
    NSGraphicsContext.current = ctx
    let cgCtx = ctx.cgContext
    cgCtx.setFillColor(NSColor.white.cgColor)
    cgCtx.fill(CGRect(x: 0, y: 0, width: width, height: height))
    cgCtx.scaleBy(x: scale, y: scale)
    page.draw(with: .mediaBox, to: cgCtx)
    NSGraphicsContext.restoreGraphicsState()

    guard let pngData = rep.representation(using: .png, properties: [:]) else {
        fputs("ERROR: Failed to encode PNG for page \(idx + 1)\n", stderr)
        exit(1)
    }
    let fname = String(format: "page_%02d.png", idx + 1)
    let outFile = URL(fileURLWithPath: outDir).appendingPathComponent(fname)
    try pngData.write(to: outFile)

    let pageText = (page.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let nonEmptyLines = pageText.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }.count
    pageMetaList.append([
        "page": idx + 1,
        "file": fname,
        "width_px": width,
        "height_px": height,
        "orientation": orient,
        "non_empty_lines": nonEmptyLines,
        "text_preview": String(pageText.prefix(240)),
    ])
}

if let outJson = textOutPath {
    let payload: [String: Any] = ["page_count": pageCount, "pages": pageMetaList]
    let data = try JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys])
    try data.write(to: URL(fileURLWithPath: outJson))
}
