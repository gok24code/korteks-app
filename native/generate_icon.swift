import Cocoa
import CoreGraphics

let size: CGFloat = 1024
let rect = CGRect(x: 0, y: 0, width: size, height: size)

guard let ctx = CGContext(
    data: nil,
    width: Int(size),
    height: Int(size),
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: CGColorSpaceCreateDeviceRGB(),
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else {
    fatalError("Failed to create CGContext")
}

ctx.setAllowsAntialiasing(true)
ctx.setShouldAntialias(true)

// macOS-style inset squircle container
let pad: CGFloat = 92
let iconRect = rect.insetBy(dx: pad, dy: pad)
let radius: CGFloat = 192
let bgPath = CGPath(roundedRect: iconRect, cornerWidth: radius, cornerHeight: radius, transform: nil)

ctx.saveGState()
ctx.addPath(bgPath)
ctx.clip()

// Deep matte obsidian vertical gradient
let bgColors = [
    CGColor(srgbRed: 0.085, green: 0.095, blue: 0.118, alpha: 1.0),
    CGColor(srgbRed: 0.032, green: 0.036, blue: 0.045, alpha: 1.0)
] as CFArray
if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: bgColors, locations: [0.0, 1.0]) {
    ctx.drawLinearGradient(grad, start: CGPoint(x: size / 2, y: size), end: CGPoint(x: size / 2, y: 0), options: [])
}

// Subtle warm radial glow behind central core
let glowColors = [
    CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 0.20),
    CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 0.0)
] as CFArray
if let glow = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: glowColors, locations: [0.0, 1.0]) {
    ctx.drawRadialGradient(
        glow,
        startCenter: CGPoint(x: size / 2, y: size / 2),
        startRadius: 10,
        endCenter: CGPoint(x: size / 2, y: size / 2),
        endRadius: 340,
        options: []
    )
}

let cx = size / 2
let cy = size / 2

// Concentric precision blueprint rings
ctx.setLineWidth(3)
ctx.setStrokeColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.08))
for r in [165.0, 265.0, 345.0] as [CGFloat] {
    ctx.strokeEllipse(in: CGRect(x: cx - r, y: cy - r, width: r * 2, height: r * 2))
}

// Thin crosshair hairlines
ctx.setLineWidth(2)
ctx.setStrokeColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.06))
ctx.move(to: CGPoint(x: cx - 380, y: cy))
ctx.addLine(to: CGPoint(x: cx + 380, y: cy))
ctx.move(to: CGPoint(x: cx, y: cy - 380))
ctx.addLine(to: CGPoint(x: cx, y: cy + 380))
ctx.strokePath()

// Constellation nodes (outer ring)
let satelliteAngles: [CGFloat] = [0.25, 1.05, 1.95, 2.75, 3.65, 4.55, 5.45]
let satelliteRadii: [CGFloat] = [265, 215, 265, 235, 265, 225, 250]
let satellites: [CGPoint] = zip(satelliteAngles, satelliteRadii).map { a, r in
    CGPoint(x: cx + cos(a) * r, y: cy + sin(a) * r)
}

// Draw clean edges from center to satellites + ring neighbors
ctx.setLineWidth(3.5)
ctx.setStrokeColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.22))
for p in satellites {
    ctx.move(to: CGPoint(x: cx, y: cy))
    ctx.addLine(to: p)
}
ctx.strokePath()

ctx.setLineWidth(2.5)
ctx.setStrokeColor(CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 0.36))
for i in 0..<satellites.count {
    let a = satellites[i]
    let b = satellites[(i + 1) % satellites.count]
    ctx.move(to: a)
    ctx.addLine(to: b)
}
ctx.strokePath()

// Satellite geometric dots
for (i, p) in satellites.enumerated() {
    let isAmber = i % 2 == 0
    let nr: CGFloat = isAmber ? 18 : 14
    ctx.setFillColor(CGColor(srgbRed: 0.045, green: 0.050, blue: 0.062, alpha: 1.0))
    ctx.setLineWidth(6)
    ctx.setStrokeColor(
        isAmber
            ? CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 1.0)
            : CGColor(srgbRed: 0.82, green: 0.85, blue: 0.90, alpha: 0.95)
    )
    if isAmber {
        // Diamond
        ctx.move(to: CGPoint(x: p.x, y: p.y + nr))
        ctx.addLine(to: CGPoint(x: p.x + nr, y: p.y))
        ctx.addLine(to: CGPoint(x: p.x, y: p.y - nr))
        ctx.addLine(to: CGPoint(x: p.x - nr, y: p.y))
        ctx.closePath()
        ctx.drawPath(using: .fillStroke)
    } else {
        ctx.addEllipse(in: CGRect(x: p.x - nr, y: p.y - nr, width: nr * 2, height: nr * 2))
        ctx.drawPath(using: .fillStroke)
    }
}

// Central tungsten-amber precision ring + hexagon core
let hexOuter: CGFloat = 92
ctx.setLineWidth(7)
ctx.setStrokeColor(CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 0.92))
ctx.strokeEllipse(in: CGRect(x: cx - 116, y: cy - 116, width: 232, height: 232))

ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.96, blue: 0.98, alpha: 1.0))
for i in 0..<6 {
    let a = CGFloat.pi / 6 + CGFloat(i) * (CGFloat.pi / 3)
    let px = cx + cos(a) * hexOuter
    let py = cy + sin(a) * hexOuter
    if i == 0 { ctx.move(to: CGPoint(x: px, y: py)) } else { ctx.addLine(to: CGPoint(x: px, y: py)) }
}
ctx.closePath()
ctx.fillPath()

// Small dark precision cutout inside hex
let innerR: CGFloat = 34
ctx.setFillColor(CGColor(srgbRed: 0.055, green: 0.062, blue: 0.075, alpha: 1.0))
ctx.fillEllipse(in: CGRect(x: cx - innerR, y: cy - innerR, width: innerR * 2, height: innerR * 2))

let coreDot: CGFloat = 14
ctx.setFillColor(CGColor(srgbRed: 0.898, green: 0.663, blue: 0.235, alpha: 1.0))
ctx.fillEllipse(in: CGRect(x: cx - coreDot, y: cy - coreDot, width: coreDot * 2, height: coreDot * 2))

ctx.restoreGState()

// Crisp outer hairline rim
ctx.addPath(bgPath)
ctx.setLineWidth(5)
ctx.setStrokeColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.14))
ctx.strokePath()

guard let image = ctx.makeImage() else {
    fatalError("Failed to make image")
}
let outPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "icon_1024.png"
let rep = NSBitmapImageRep(cgImage: image)
guard let data = rep.representation(using: .png, properties: [:]) else {
    fatalError("Failed to encode PNG")
}
try data.write(to: URL(fileURLWithPath: outPath))
print("Generated \(outPath)")
