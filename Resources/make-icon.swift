import AppKit
import CoreGraphics
import Foundation

let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!

func color(_ red: CGFloat, _ green: CGFloat, _ blue: CGFloat, _ alpha: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: red, green: green, blue: blue, alpha: alpha)
}

func rounded(_ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat, _ radius: CGFloat) -> CGPath {
    CGPath(roundedRect: CGRect(x: x, y: y, width: width, height: height), cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func line(_ points: [CGPoint], on context: CGContext) {
    guard let first = points.first else { return }
    context.beginPath()
    context.move(to: first)
    for point in points.dropFirst() { context.addLine(to: point) }
    context.strokePath()
}

let layers: [(Int, Int)] = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)]
for (base, scale) in layers {
    let side = base * scale
    let context = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
                            space: colorSpace, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    let unit = CGFloat(side) / 1024
    context.scaleBy(x: unit, y: unit)
    context.setShadow(offset: CGSize(width: 0, height: -19), blur: 40, color: color(0.01, 0.04, 0.08, 0.48))
    let tile = rounded(80, 90, 864, 864, 205)
    context.addPath(tile)
    context.setFillColor(color(0.07, 0.13, 0.23))
    context.fillPath()
    context.setShadow(offset: .zero, blur: 0, color: nil)
    context.saveGState()
    context.addPath(tile)
    context.clip()
    let gradient = CGGradient(colorsSpace: colorSpace,
                              colors: [color(0.12, 0.31, 0.46), color(0.06, 0.12, 0.22)] as CFArray,
                              locations: [0, 1])!
    context.drawLinearGradient(gradient, start: CGPoint(x: 180, y: 950), end: CGPoint(x: 815, y: 110), options: [])
    context.restoreGState()
    context.addPath(rounded(84, 94, 856, 856, 201))
    context.setStrokeColor(color(0.65, 0.85, 1, 0.22))
    context.setLineWidth(4)
    context.strokePath()

    let disk = rounded(247, 257, 530, 150, 44)
    context.addPath(disk)
    context.setFillColor(color(0.09, 0.20, 0.31))
    context.fillPath()
    context.addPath(disk)
    context.setStrokeColor(color(0.86, 0.94, 1))
    context.setLineWidth(26)
    context.strokePath()
    context.setFillColor(color(0.38, 0.92, 0.79))
    context.fillEllipse(in: CGRect(x: 683, y: 315, width: 35, height: 35))
    context.setStrokeColor(color(0.38, 0.92, 0.79))
    context.setLineWidth(48)
    context.setLineCap(.round)
    context.setLineJoin(.round)
    line([CGPoint(x: 512, y: 763), CGPoint(x: 512, y: 487)], on: context)
    line([CGPoint(x: 393, y: 603), CGPoint(x: 512, y: 483), CGPoint(x: 631, y: 603)], on: context)

    let image = NSBitmapImageRep(cgImage: context.makeImage()!)
    let suffix = scale == 2 ? "@2x" : ""
    let output = directory.appendingPathComponent("icon_\(base)x\(base)\(suffix).png")
    try image.representation(using: .png, properties: [:])!.write(to: output)
}
