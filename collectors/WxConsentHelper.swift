import ApplicationServices
import CoreGraphics
import Foundation

private func findConsentWindow() -> CGRect? {
    guard let raw = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else {
        return nil
    }
    for win in raw {
        guard let owner = win[kCGWindowOwnerName as String] as? String, owner == "微信" else { continue }
        let layer = (win[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
        guard layer >= 3 else { continue }
        guard let boundsDict = win[kCGWindowBounds as String] as? NSDictionary,
              let rect = CGRect(dictionaryRepresentation: boundsDict) else { continue }
        if rect.width >= 320, rect.width <= 420, rect.height >= 220, rect.height <= 320 {
            return rect
        }
    }
    return nil
}

private func writeResult(_ dict: [String: Any], outPath: String?) {
    guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []),
          let json = String(data: data, encoding: .utf8) else { return }
    if let path = outPath, path.hasPrefix("/tmp/") || path.hasPrefix("/var/folders/") {
        let tmp = path + ".tmp"
        try? (json + "\n").write(toFile: tmp, atomically: true, encoding: .utf8)
        _ = rename(tmp, path)
    } else {
        print(json)
    }
}

let args = CommandLine.arguments
let rawMs = args.count > 1 ? (Int(args[1]) ?? 10000) : 10000
let maxMs = max(1000, min(15000, rawMs))
let outPath: String? = args.count > 2 ? args[2] : nil

guard AXIsProcessTrusted() else {
    writeResult(["clicked": false, "trusted": false], outPath: outPath)
    exit(0)
}

let deadline = Date().addingTimeInterval(Double(maxMs) / 1000.0)
while Date() < deadline {
    if let rect = findConsentWindow() {
        Thread.sleep(forTimeInterval: 0.3)
        let pt = CGPoint(x: rect.origin.x + rect.width * 0.723, y: rect.origin.y + rect.height * 0.824)
        if let move = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left),
           let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left),
           let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
            move.post(tap: .cghidEventTap)
            Thread.sleep(forTimeInterval: 0.08)
            down.post(tap: .cghidEventTap)
            Thread.sleep(forTimeInterval: 0.06)
            up.post(tap: .cghidEventTap)
            Thread.sleep(forTimeInterval: 0.8)
            writeResult([
                "clicked": true,
                "trusted": true,
                "dismissed": findConsentWindow() == nil
            ], outPath: outPath)
            exit(0)
        }
    }
    Thread.sleep(forTimeInterval: 0.35)
}

writeResult(["clicked": false, "trusted": true], outPath: outPath)
