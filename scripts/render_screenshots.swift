import AppKit
import SwiftUI

// Renders synthetic @2x PNG screenshots of the Token Max menu bar strip and dropdown popover.
// Uses 100% fake sample data—never reads counts.db or captures the live screen.

struct SampleMetrics {
    var input = 0, cached = 0, output = 0, full = 0, sent = 0, samples = 0
    var large = 0, drops = 0, exposure = 0, switches = 0, gaps = 0
    var cacheRate: String { input == 0 ? "—" : String(format: "%.1f%%", 100 * Double(cached) / Double(input)) }
    var saved: Int { full - sent }
    var fresh: Int { max(0, input - cached) }
    var active: Int { fresh + output }
    var seen: Int { input + output }
    func estimatedRate(against tokens: Int) -> String {
        let baseline = tokens + saved
        guard samples > 0, full > 0, tokens > 0, baseline > 0 else { return "—" }
        return String(format: "%.1f%%", 100 * Double(saved) / Double(baseline))
    }
    var percent: String {
        guard full > 0 else { return "—" }
        return String(format: "%.1f%%", 100 * Double(saved) / Double(full))
    }
}

struct SampleSnapshot {
    let total = SampleMetrics(
        input: 1_240_000, cached: 1_054_000, output: 54_000,
        full: 38_000, sent: 4_500, samples: 12,
        large: 2, drops: 1, exposure: 28_500, switches: 1, gaps: 0
    )
    let estimate = "12.2%"
    let headline = "≈12.2%"
    let scanLabel = "Scanned 2:15:00 PM"
    let skills: [(String, SampleMetrics)] = [
        ("Context handoffs", SampleMetrics(full: 4_000, sent: 500, samples: 2)),
        ("PR Kit", SampleMetrics(full: 18_000, sent: 2_100, samples: 4)),
        ("Scoped searches", SampleMetrics(full: 6_000, sent: 700, samples: 3)),
        ("Targeted reads", SampleMetrics(full: 10_000, sent: 1_200, samples: 3)),
    ]
    let prKitByHarness: [(String, SampleMetrics)] = [
        ("Antigravity", SampleMetrics(full: 3_000, sent: 300, samples: 1)),
        ("Claude", SampleMetrics(full: 5_000, sent: 600, samples: 1)),
        ("Codex", SampleMetrics(full: 10_000, sent: 1_200, samples: 2)),
    ]
    let groups: [(String, SampleMetrics)] = [
        ("Antigravity · gemini-2.5-pro", SampleMetrics(input: 240_000, cached: 192_000, output: 12_000, full: 8_000, sent: 900, samples: 3, large: 1, drops: 1, exposure: 28_500, switches: 1)),
        ("Claude · claude-sonnet-4-6", SampleMetrics(input: 400_000, cached: 336_000, output: 18_000, full: 12_000, sent: 1_500, samples: 5)),
        ("Codex · gpt-5.4", SampleMetrics(input: 600_000, cached: 526_000, output: 24_000, full: 18_000, sent: 2_100, samples: 4, large: 1)),
    ]
    let phases: [(String, SampleMetrics)] = [
        ("CI", SampleMetrics(full: 11_000, sent: 1_200, samples: 2)),
        ("review", SampleMetrics(full: 7_000, sent: 900, samples: 2)),
    ]
}

struct MenuBarStripView: View {
    let snap = SampleSnapshot()

    var body: some View {
        ZStack(alignment: .topTrailing) {
            LinearGradient(
                colors: [Color(red: 0.90, green: 0.92, blue: 0.94), Color(red: 0.80, green: 0.85, blue: 0.88)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )

            VStack(alignment: .trailing, spacing: 8) {
                // Simulated macOS menu bar strip
                HStack(spacing: 14) {
                    Image(systemName: "chart.bar.xaxis")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color(white: 0.25))
                    Spacer()
                    // Highlighted Token Max status item
                    HStack(spacing: 4) {
                        Text(snap.headline)
                            .font(.system(size: 12.5, weight: .semibold, design: .default).monospacedDigit())
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3)
                    .background(
                        RoundedRectangle(cornerRadius: 5)
                            .fill(Color(red: 0.0, green: 0.48, blue: 1.0).opacity(0.18))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 5)
                            .stroke(Color(red: 0.0, green: 0.48, blue: 1.0).opacity(0.35), lineWidth: 1)
                    )
                    .foregroundStyle(Color(white: 0.1))

                    Image(systemName: "wifi")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color(white: 0.18))
                    Image(systemName: "battery.100")
                        .font(.system(size: 13, weight: .regular))
                        .foregroundStyle(Color(white: 0.18))
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color(white: 0.18))
                    Image(systemName: "switch.2")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color(white: 0.18))
                    Text("Mon 2:15 PM")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(Color(white: 0.12))
                }
                .padding(.horizontal, 16)
                .frame(height: 30)
                .background(Color.white.opacity(0.84))
                .overlay(alignment: .bottom) {
                    Rectangle().fill(Color.black.opacity(0.10)).frame(height: 0.5)
                }

                // Tooltip card anchored beneath the status item
                VStack(alignment: .leading, spacing: 3) {
                    Text("Last 24 hours (sample data)")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Color(white: 0.12))
                    Text("Tool output reduction: \(snap.total.percent)")
                        .font(.system(size: 11))
                        .foregroundStyle(Color(white: 0.28))
                    Text("Estimated token savings: \(snap.estimate)")
                        .font(.system(size: 11))
                        .foregroundStyle(Color(white: 0.28))
                }
                .padding(.horizontal, 11)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 7)
                        .fill(Color(red: 0.99, green: 0.99, blue: 0.98))
                        .shadow(color: .black.opacity(0.16), radius: 8, x: 0, y: 3)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 7)
                        .stroke(Color.black.opacity(0.10), lineWidth: 0.75)
                )
                .padding(.trailing, 98)

                Spacer()
            }
        }
        .frame(width: 620, height: 118)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .stroke(Color.black.opacity(0.10), lineWidth: 1)
        )
    }
}

struct PopoverTriangle: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: rect.midX, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        p.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        p.closeSubpath()
        return p
    }
}

struct DropdownPanelView: View {
    let snap = SampleSnapshot()

    func stat(_ name: String, _ n: Int) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(name).font(.system(size: 11)).foregroundStyle(Color(white: 0.42))
            Text(n.formatted())
                .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(Color(white: 0.10))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    func section(_ title: String, _ rows: [(String, SampleMetrics)]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title)
                    .font(.system(size: 12.5, weight: .bold))
                    .foregroundStyle(Color(white: 0.12))
                Spacer()
                Text("Saved tokens · %")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Color(white: 0.45))
            }
            ForEach(rows, id: \.0) { name, v in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name)
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(Color(white: 0.10))
                        if v.input + v.output > 0 {
                            Text("\(v.active.formatted()) fresh+out · \(v.cacheRate) cached")
                                .font(.system(size: 10.5))
                                .foregroundStyle(Color(white: 0.44))
                            if v.large + v.drops > 0 {
                                Text("\(v.large) large · \(v.drops) drops")
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(Color(white: 0.44))
                            }
                            Text("Estimated savings  \(v.estimatedRate(against: v.active))")
                                .font(.system(size: 10.5))
                                .foregroundStyle(Color(white: 0.44))
                        } else {
                            Text("\(v.full.formatted()) full → \(v.sent.formatted()) sent")
                                .font(.system(size: 10.5))
                                .foregroundStyle(Color(white: 0.44))
                        }
                    }
                    Spacer(minLength: 10)
                    Text("\(v.saved.formatted()) · \(v.percent)")
                        .font(.system(size: 12, weight: .medium))
                        .monospacedDigit()
                        .foregroundStyle(Color(white: 0.12))
                }
            }
        }
    }

    var body: some View {
        let m = snap.total
        ZStack {
            LinearGradient(
                colors: [Color(red: 0.93, green: 0.93, blue: 0.90), Color(red: 0.87, green: 0.88, blue: 0.85)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )

            VStack(spacing: 0) {
                // Popover caret arrow
                PopoverTriangle()
                    .fill(Color(red: 0.985, green: 0.985, blue: 0.98))
                    .frame(width: 22, height: 10)
                    .shadow(color: .black.opacity(0.08), radius: 2, x: 0, y: -1)
                    .zIndex(1)

                VStack(alignment: .leading, spacing: 12) {
                    // Header
                    HStack {
                        HStack(spacing: 6) {
                            Image(systemName: "chart.bar.xaxis")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Color(white: 0.15))
                            Text("Token Max")
                                .font(.system(size: 14.5, weight: .semibold))
                                .foregroundStyle(Color(white: 0.10))
                        }
                        Spacer()
                        // Segmented control mock-up: 1-hour, 24-hour, and All buttons
                        HStack(spacing: 0) {
                            Text("1h")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(Color(white: 0.36))
                                .frame(width: 44, height: 22)
                            Text("24h")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(Color(white: 0.10))
                                .frame(width: 44, height: 22)
                                .background(
                                    RoundedRectangle(cornerRadius: 5)
                                        .fill(Color.white)
                                        .shadow(color: .black.opacity(0.10), radius: 1, y: 0.5)
                                )
                            Text("All")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(Color(white: 0.36))
                                .frame(width: 44, height: 22)
                        }
                        .padding(2)
                        .background(
                            RoundedRectangle(cornerRadius: 7)
                                .fill(Color.black.opacity(0.07))
                        )
                    }

                    // Tool output headline
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text("Tool output")
                                .font(.system(size: 13.5, weight: .semibold))
                                .foregroundStyle(Color(white: 0.10))
                            Spacer()
                            Text(m.percent)
                                .font(.system(size: 23, weight: .bold))
                                .monospacedDigit()
                                .foregroundStyle(Color(red: 0.0, green: 0.50, blue: 0.50))
                        }
                        Text("\(m.full.formatted()) full → \(m.sent.formatted()) emitted · \(m.saved.formatted()) saved")
                            .font(.system(size: 12))
                            .foregroundStyle(Color(white: 0.25))
                    }

                    Divider()

                    // All sessions savings headline
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text("All sessions · savings")
                                .font(.system(size: 13.5, weight: .semibold))
                                .foregroundStyle(Color(white: 0.10))
                            Spacer()
                            Text(snap.estimate)
                                .font(.system(size: 23, weight: .bold))
                                .monospacedDigit()
                                .foregroundStyle(Color(red: 0.05, green: 0.41, blue: 0.85))
                        }
                        Text("\(m.active.formatted()) fresh + output tokens (\(m.seen.formatted()) with cache)")
                            .font(.system(size: 12))
                            .foregroundStyle(Color(white: 0.25))
                        Text("\(m.saved.formatted()) fresh tokens avoided on entry")
                            .font(.system(size: 12))
                            .foregroundStyle(Color(white: 0.25))
                    }

                    HStack {
                        stat("Fresh input", m.fresh)
                        stat("Cached input", m.cached)
                        stat("Output", m.output)
                    }

                    Divider()

                    section("By skill", snap.skills)
                    Text("Hover over a skill name for savings by harness.")
                        .font(.system(size: 10.5))
                        .foregroundStyle(Color(white: 0.46))

                    Divider()

                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text("Cache & context")
                                .font(.system(size: 12.5, weight: .bold))
                                .foregroundStyle(Color(white: 0.12))
                            Spacer()
                            Text("\(m.cacheRate) cached")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(Color(white: 0.25))
                        }
                        Text("\((m.input - m.cached).formatted()) fresh input · \(m.large) requests ≥100k")
                            .font(.system(size: 11.5))
                            .foregroundStyle(Color(white: 0.22))
                        Text("\(m.drops) cache drops · \(m.exposure.formatted()) input tokens")
                            .font(.system(size: 11.5))
                            .foregroundStyle(Color(white: 0.22))
                        Text("\(m.switches) model changes · \(m.gaps) gaps ≥15 min")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(Color(red: 0.80, green: 0.36, blue: 0.04))
                        Text("Batch lookups and hand off at a task boundary.")
                            .font(.system(size: 10.5))
                            .foregroundStyle(Color(white: 0.28))
                    }

                    Divider()

                    section("Harness & model", snap.groups)

                    Divider()

                    section("Workflow", snap.phases)

                    Text("Illustrative fake data. Tool reductions use offline o200k counts; actual billing savings are unknown.")
                        .font(.system(size: 10))
                        .foregroundStyle(Color(white: 0.46))

                    Divider()

                    // Footer
                    HStack {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Color(white: 0.35))
                        Text(snap.scanLabel)
                            .font(.system(size: 11))
                            .foregroundStyle(Color(white: 0.44))
                        Spacer()
                        Text("Guide")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Color(white: 0.18))
                        Spacer().frame(width: 14)
                        Text("Quit")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Color(white: 0.18))
                    }
                }
                .padding(18)
                .frame(width: 405)
                .background(
                    RoundedRectangle(cornerRadius: 13)
                        .fill(Color(red: 0.985, green: 0.985, blue: 0.98))
                        .shadow(color: .black.opacity(0.18), radius: 18, x: 0, y: 10)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 13)
                        .stroke(Color.black.opacity(0.10), lineWidth: 0.75)
                )
            }
            .padding(.horizontal, 28)
            .padding(.vertical, 22)
        }
        .fixedSize()
    }
}

struct SkillHoverView: View {
    let snap = SampleSnapshot()

    var body: some View {
        ZStack {
            LinearGradient(
                colors: [Color(red: 0.93, green: 0.93, blue: 0.90), Color(red: 0.87, green: 0.88, blue: 0.85)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )

            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("By skill")
                        .font(.system(size: 12.5, weight: .bold))
                        .foregroundStyle(Color(white: 0.12))
                    Spacer()
                    Text("Saved tokens · %")
                        .font(.system(size: 10.5))
                        .foregroundStyle(Color(white: 0.45))
                }

                ForEach(snap.skills, id: \.0) { name, v in
                    let isHovered = name == "PR Kit"
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(name)
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(Color(white: 0.10))
                            Text("\(v.full.formatted()) full → \(v.sent.formatted()) sent")
                                .font(.system(size: 10.5))
                                .foregroundStyle(Color(white: 0.44))
                        }
                        Spacer(minLength: 10)
                        Text("\(v.saved.formatted()) · \(v.percent)")
                            .font(.system(size: 12, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(Color(white: 0.12))
                    }
                    .padding(.vertical, 3)
                    .padding(.horizontal, 6)
                    .padding(.horizontal, -6)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(isHovered ? Color.black.opacity(0.06) : Color.clear)
                    )
                }

                Text("Hover over a skill name for savings by harness.")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Color(white: 0.46))
            }
            .padding(18)
            .frame(width: 405, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 13)
                    .fill(Color(red: 0.985, green: 0.985, blue: 0.98))
                    .shadow(color: .black.opacity(0.18), radius: 18, x: 0, y: 10)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 13)
                    .stroke(Color.black.opacity(0.10), lineWidth: 0.75)
            )
            .overlay(alignment: .topLeading) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("PR Kit · by harness")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(Color(white: 0.12))
                        Spacer()
                        Text("Saved tokens · %")
                            .font(.system(size: 10))
                            .foregroundStyle(Color(white: 0.45))
                    }
                    Divider()
                    ForEach(snap.prKitByHarness, id: \.0) { client, c in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(client)
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(Color(white: 0.12))
                            Text("\(c.samples) \(c.samples == 1 ? "sample" : "samples")")
                                .font(.system(size: 10))
                                .foregroundStyle(Color(white: 0.46))
                            Spacer()
                            Text("\(c.saved.formatted()) · \(c.percent)")
                                .font(.system(size: 11.5))
                                .monospacedDigit()
                                .foregroundStyle(Color(white: 0.12))
                        }
                    }
                }
                .padding(10)
                .frame(width: 369, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(Color.white)
                        .shadow(color: .black.opacity(0.18), radius: 5, x: 0, y: 2)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .strokeBorder(Color.black.opacity(0.16), lineWidth: 1)
                )
                .offset(x: 18, y: 128)
            }
            .padding(.horizontal, 28)
            .padding(.vertical, 22)
        }
        .fixedSize()
    }
}

@MainActor
func renderPNG<V: View>(_ view: V, to path: String) throws {
    let renderer = ImageRenderer(content: view.environment(\.colorScheme, .light))
    renderer.scale = 2.0
    guard let cgImage = renderer.cgImage else {
        throw NSError(domain: "render", code: 1, userInfo: [NSLocalizedDescriptionKey: "ImageRenderer returned nil"])
    }
    let bitmap = NSBitmapImageRep(cgImage: cgImage)
    guard let png = bitmap.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "render", code: 2, userInfo: [NSLocalizedDescriptionKey: "PNG encoding failed"])
    }
    try png.write(to: URL(fileURLWithPath: path))
    print("Rendered \(path) (\(cgImage.width)x\(cgImage.height))")
}

let outDir = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "site/assets"
try FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)

Task { @MainActor in
    do {
        try renderPNG(MenuBarStripView(), to: "\(outDir)/menubar-strip.png")
        try renderPNG(DropdownPanelView(), to: "\(outDir)/menubar-dropdown.png")
        try renderPNG(SkillHoverView(), to: "\(outDir)/menubar-skill-hover.png")
        exit(0)
    } catch {
        fputs("Error: \(error)\n", stderr)
        exit(1)
    }
}
RunLoop.main.run()
