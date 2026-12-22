import AppKit
import SwiftUI
import SQLite3

let root = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/share/token-max-meter")
struct Metrics {
    var input = 0, cached = 0, output = 0, full = 0, sent = 0, samples = 0
    var large = 0, drops = 0, exposure = 0, switches = 0, gaps = 0
    var cacheRate: String { input == 0 ? "—" : String(format:"%.1f%%",100 * Double(cached) / Double(input)) }
    var saved: Int { full - sent }
    var fresh: Int { max(0, input - cached) }
    var active: Int { fresh + output }
    var seen: Int { input + output }
    func estimatedRate(against tokens: Int) -> String {
        let baseline = tokens + saved
        guard samples > 0, full > 0, tokens > 0, baseline > 0 else { return "—" }
        let rate = 100 * Double(saved) / Double(baseline)
        if rate != 0 && abs(rate) < 0.05 { return rate < 0 ? ">−0.1%" : "<0.1%" }
        return String(format: "%.1f%%", rate)
    }
    var percent: String {
        guard full > 0 else { return "—" }
        let p = 100 * Double(saved) / Double(full)
        return String(format: "%.1f%%", p)
    }
    mutating func add(_ v: Metrics) {
        input += v.input; cached += v.cached; output += v.output
        large += v.large; drops += v.drops; exposure += v.exposure; switches += v.switches; gaps += v.gaps
        full += v.full; sent += v.sent; samples += v.samples
    }
}
struct Snapshot {
    var total = Metrics(), groups = [String:Metrics](), phases = [String:Metrics]()
    var skills = ["PR Kit":Metrics(),"Targeted reads":Metrics(),"Scoped searches":Metrics(),"Context handoffs":Metrics()]
    var skillClients = [String:[String:Metrics]]()
    func breakdown(_ skill:String) -> String {
        guard let rows = skillClients[skill] else { return "" }
        return rows.keys.sorted().compactMap { client in
            rows[client].map { "\(client)  ·  \($0.saved.formatted()) saved  ·  \($0.samples) comparisons" }
        }.joined(separator:"\n")
    }
    var linked = Metrics()
    var estimate: String {
        if total.samples == 0 && total.active > 0 { return "0.0%" }
        return linked.estimatedRate(against: total.active)
    }
    var headline: String {
        if estimate == "—" { return "TM —" }
        return total.samples == 0 ? "0.0%" : "≈" + estimate
    }
    var last = 0
    var error: String?
    var stale: Bool { Date().timeIntervalSince1970 - Double(last) > 180 }
    static func read(_ window: Int, file: String = root.appendingPathComponent("counts.db").path) -> Snapshot {
        var db: OpaquePointer?
        defer { sqlite3_close(db) }
        func failure() -> Snapshot {
            let code = sqlite3_extended_errcode(db)
            return Snapshot(error: "Meter unavailable (SQLite \(code))")
        }
        // Allow SQLite to recreate WAL sidecars after the last writer exits.
        // Never create the database and disallow application writes.
        guard sqlite3_open_v2(file,&db,SQLITE_OPEN_READWRITE,nil)==SQLITE_OK else { return failure() }
        sqlite3_busy_timeout(db,250)
        guard sqlite3_exec(db,"PRAGMA query_only=ON",nil,nil,nil)==SQLITE_OK else { return failure() }
        let now = Int(Date().timeIntervalSince1970)
        let start = window == 0 ? 0 : now-window
        let query = """
        SELECT client,coalesce(model,'Unknown model'),'usage',sum(i),sum(c),sum(o),0,0,0,'',sum(i>=100000),
        count(loss.id),sum(case when loss.id is not null then i else 0 end),coalesce(sum(changed),0),coalesce(sum(idle),0)
        FROM usage LEFT JOIN loss USING(id) LEFT JOIN models USING(id) WHERE t > ?1 AND t <= ?2 GROUP BY 1,2
        UNION ALL
        SELECT coalesce(a.client,'Unattributed'),coalesce(
        (SELECT model FROM contexts c WHERE c.sid=a.sid AND c.t<=p.t ORDER BY c.t DESC LIMIT 1),'Unknown model'),
        p.phase,0,0,0,sum(p.full),sum(p.sent),count(*),
        case p.op when 'focus-read' then 'Targeted reads' when 'focus-search' then 'Scoped searches'
        when 'focus-handoff' then 'Context handoffs' else 'PR Kit' end,0,0,0,0,0
        FROM pairs p LEFT JOIN attribution a ON a.pair=p.rowid WHERE p.t > ?1 AND p.t <= ?2 GROUP BY 1,2,3,10
        UNION ALL SELECT '', '', 'heartbeat',last,0,0,0,0,0,'',0,0,0,0,0 FROM heartbeat
        """
        var stmt:OpaquePointer?
        defer { sqlite3_finalize(stmt) }
        guard sqlite3_prepare_v2(db,query,-1,&stmt,nil)==SQLITE_OK else { return failure() }
        sqlite3_bind_int64(stmt,1,Int64(start)); sqlite3_bind_int64(stmt,2,Int64(now))
        var snap = Snapshot()
        func num(_ i:Int32)->Int { Int(sqlite3_column_int64(stmt,i)) }
        func str(_ i:Int32)->String { String(cString:sqlite3_column_text(stmt,i)) }
        var clients = [String:Metrics]()
        while true {
            let result = sqlite3_step(stmt)
            if result == SQLITE_DONE {
                for (client,v) in clients where client != "Unattributed" && v.active > 0 {
                    snap.linked.add(v)
                }
                return snap
            }
            guard result == SQLITE_ROW else { return failure() }
            if str(2) == "heartbeat" { snap.last=num(3);continue }
            let data = Metrics(input:num(3),cached:num(4),output:num(5),full:num(6),sent:num(7),samples:num(8),
                               large:num(10),drops:num(11),exposure:num(12),switches:num(13),gaps:num(14))
            if data.samples > 0 {
                snap.skills[str(9),default:Metrics()].add(data)
                snap.skillClients[str(9),default:[:]][str(0),default:Metrics()].add(data)
            }
            snap.total.add(data)
            clients[str(0),default:Metrics()].add(data)
            let name = str(0)=="Unattributed" ? str(0) : str(0)+" · "+str(1)
            snap.groups[name,default:Metrics()].add(data)
            if data.samples>0 { snap.phases[str(2),default:Metrics()].add(data) }
        }
    }
}

@MainActor final class Dashboard: ObservableObject {
    static let periodKey = "selectedWindowSeconds"
    @Published var snap = Snapshot()
    let hover = HoverState()
    @Published var window: Int = {
        if UserDefaults.standard.object(forKey: periodKey) != nil {
            let saved = UserDefaults.standard.integer(forKey: periodKey)
            if [3600, 86400, 0].contains(saved) { return saved }
        }
        return 86400
    }() {
        didSet {
            hover.reset()
            UserDefaults.standard.set(window, forKey: Self.periodKey)
            refresh()
        }
    }
    var status: NSStatusItem!
    var timer: Timer?
    private var previous = [Int:Snapshot]()
    private func load(_ period: Int) -> Snapshot {
        let next = Snapshot.read(period)
        if let message = next.error {
            guard var cached = previous[period] else { return next }
            cached.error = message + " · Showing last good scan"
            return cached
        }
        previous[period] = next
        return next
    }
    var periodLabel: String {
        switch window {
        case 3600: return "Last hour"
        case 86400: return "Last 24 hours"
        default: return "All tracked history"
        }
    }
    func refresh() {
        let current = load(window)
        snap = current
        let title = current.error == nil ? current.headline : (previous[window] == nil ? "!" : current.headline + " ⚠")
        status.button?.title = " " + title + (current.stale && current.error == nil ? " ⚠" : "")
        status.button?.toolTip = current.error ?? "\(periodLabel)\nTool output reduction: \(current.total.percent)\nEstimated token savings: \(current.estimate)"
        hover.revalidateCurrent()
    }
}
struct HoveredSkill: Equatable {
    let name: String
    let frame: CGRect
}

@MainActor final class HoverState: NSObject, ObservableObject {
    @Published var current: HoveredSkill?
    private var isLiveScrolling = false
    private var scrollCooldownUntil: CFAbsoluteTime = 0
    private weak var observedClip: NSClipView?
    private weak var observedScroll: NSScrollView?
    private var observingPopoverClose = false
    private var postScrollArea: NSTrackingArea?
    private struct WeakDetector {
        weak var view: HoverTrackingView?
    }
    private var detectors: [WeakDetector] = []

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    var canActivate: Bool {
        !isLiveScrolling && CFAbsoluteTimeGetCurrent() >= scrollCooldownUntil
    }

    var hasScrollObserver: Bool {
        observedClip != nil && observedScroll != nil
    }

    func register(_ view: HoverTrackingView) {
        detectors.removeAll { $0.view == nil || $0.view === view }
        detectors.append(WeakDetector(view: view))
    }

    func unregister(_ view: HoverTrackingView) {
        detectors.removeAll { $0.view == nil || $0.view === view }
        if detectors.isEmpty {
            detachObservers()
        }
    }

    func attachScrollIfNeeded(from view: HoverTrackingView) {
        register(view)
        if let scroll = view.enclosingScrollView {
            let clip = scroll.contentView
            if clip !== observedClip {
                removePostScrollArea()
                if let old = observedClip {
                    NotificationCenter.default.removeObserver(self, name: NSView.boundsDidChangeNotification, object: old)
                }
                observedClip = clip
                clip.postsBoundsChangedNotifications = true
                NotificationCenter.default.addObserver(
                    self,
                    selector: #selector(clipBoundsChanged(_:)),
                    name: NSView.boundsDidChangeNotification,
                    object: clip
                )
            }
            if scroll !== observedScroll {
                if let old = observedScroll {
                    NotificationCenter.default.removeObserver(self, name: NSScrollView.willStartLiveScrollNotification, object: old)
                    NotificationCenter.default.removeObserver(self, name: NSScrollView.didEndLiveScrollNotification, object: old)
                }
                observedScroll = scroll
                NotificationCenter.default.addObserver(
                    self,
                    selector: #selector(willStartLiveScroll(_:)),
                    name: NSScrollView.willStartLiveScrollNotification,
                    object: scroll
                )
                NotificationCenter.default.addObserver(
                    self,
                    selector: #selector(didEndLiveScroll(_:)),
                    name: NSScrollView.didEndLiveScrollNotification,
                    object: scroll
                )
            }
        }
        if view.window != nil && !observingPopoverClose {
            NotificationCenter.default.addObserver(
                self,
                selector: #selector(popoverWillCloseNotification(_:)),
                name: NSPopover.willCloseNotification,
                object: nil
            )
            observingPopoverClose = true
        }
    }

    private func detachObservers() {
        removePostScrollArea()
        if let old = observedClip {
            NotificationCenter.default.removeObserver(self, name: NSView.boundsDidChangeNotification, object: old)
            observedClip = nil
        }
        if let old = observedScroll {
            NotificationCenter.default.removeObserver(self, name: NSScrollView.willStartLiveScrollNotification, object: old)
            NotificationCenter.default.removeObserver(self, name: NSScrollView.didEndLiveScrollNotification, object: old)
            observedScroll = nil
        }
        if observingPopoverClose {
            NotificationCenter.default.removeObserver(self, name: NSPopover.willCloseNotification, object: nil)
            observingPopoverClose = false
        }
    }

    private func removePostScrollArea() {
        if let area = postScrollArea {
            observedClip?.removeTrackingArea(area)
            postScrollArea = nil
        }
    }

    private func clearActive() {
        for item in detectors {
            item.view?.clearActiveFlag()
        }
        if current != nil {
            current = nil
        }
    }

    private func armPostScrollPick() {
        guard postScrollArea == nil, let clip = observedClip else { return }
        let area = NSTrackingArea(
            rect: .zero,
            options: [.mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        clip.addTrackingArea(area)
        postScrollArea = area
    }

    @objc func mouseMoved(with event: NSEvent) {
        guard canActivate else { return }
        removePostScrollArea()
        for item in detectors {
            if let v = item.view, v.tryActivateFromCurrentMouse() {
                break
            }
        }
    }

    @objc private func willStartLiveScroll(_ note: Notification) {
        isLiveScrolling = true
        clearActive()
        armPostScrollPick()
    }

    @objc private func didEndLiveScroll(_ note: Notification) {
        isLiveScrolling = false
        scrollCooldownUntil = CFAbsoluteTimeGetCurrent() + 0.10
        armPostScrollPick()
    }

    @objc private func clipBoundsChanged(_ note: Notification) {
        if current != nil {
            clearActive()
        }
        if !isLiveScrolling {
            scrollCooldownUntil = CFAbsoluteTimeGetCurrent() + 0.10
        }
        armPostScrollPick()
    }

    @objc private func popoverWillCloseNotification(_ note: Notification) {
        if let popWin = (note.object as? NSPopover)?.contentViewController?.view.window,
           let myWin = observedClip?.window,
           popWin !== myWin {
            return
        }
        reset()
    }

    func noteWheelScroll() {
        if current != nil {
            clearActive()
        }
        if !isLiveScrolling {
            scrollCooldownUntil = CFAbsoluteTimeGetCurrent() + 0.10
        }
        armPostScrollPick()
    }

    func revalidateCurrent() {
        guard let activeName = current?.name else { return }
        for item in detectors {
            if let v = item.view, v.skillName == activeName {
                _ = v.tryActivateFromCurrentMouse()
                return
            }
        }
        current = nil
    }

    func activate(skill: String, frame: CGRect) {
        let next = HoveredSkill(name: skill, frame: frame)
        if current != next {
            current = next
        }
    }

    func deactivate(skill: String) {
        if current?.name == skill {
            current = nil
        }
    }

    func reset() {
        isLiveScrolling = false
        scrollCooldownUntil = 0
        removePostScrollArea()
        clearActive()
    }
}

@MainActor final class HoverTrackingView: NSView {
    var skillName: String = ""
    weak var hover: HoverState?
    private var area: NSTrackingArea?
    private var active = false

    func clearActiveFlag() {
        active = false
    }

    private func panelRootView(in win: NSWindow) -> NSView? {
        if let vcView = win.contentViewController?.view, isDescendant(of: vcView) {
            return vcView
        }
        guard let content = win.contentView else { return nil }
        var cur: NSView = self
        while let parent = cur.superview, parent !== content {
            cur = parent
        }
        return cur
    }

    @discardableResult
    func tryActivateFromCurrentMouse() -> Bool {
        guard !skillName.isEmpty,
              let hover, hover.canActivate,
              let win = window, win.isVisible, !isHiddenOrHasHiddenAncestor,
              let rootView = panelRootView(in: win) else {
            if active {
                active = false
                hover?.deactivate(skill: skillName)
            }
            return false
        }
        let vis = visibleRect
        guard !vis.isEmpty else {
            if active {
                active = false
                hover.deactivate(skill: skillName)
            }
            return false
        }
        let pt = convert(win.mouseLocationOutsideOfEventStream, from: nil)
        guard vis.contains(pt) else {
            if active {
                active = false
                hover.deactivate(skill: skillName)
            }
            return false
        }
        let r = convert(vis, to: rootView)
        let x = r.minX - rootView.bounds.minX
        let y = rootView.isFlipped ? (r.minY - rootView.bounds.minY) : (rootView.bounds.maxY - r.maxY)
        active = true
        hover.activate(skill: skillName, frame: CGRect(x: x, y: y, width: r.width, height: r.height))
        return true
    }

    override func viewDidMoveToSuperview() {
        super.viewDidMoveToSuperview()
        if window != nil {
            hover?.attachScrollIfNeeded(from: self)
        }
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window == nil {
            active = false
            hover?.deactivate(skill: skillName)
            hover?.unregister(self)
        } else {
            hover?.attachScrollIfNeeded(from: self)
        }
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let area { removeTrackingArea(area) }
        let next = NSTrackingArea(
            rect: .zero,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(next)
        area = next
    }

    override func mouseEntered(with event: NSEvent) {
        _ = tryActivateFromCurrentMouse()
    }

    override func mouseExited(with event: NSEvent) {
        guard active else { return }
        active = false
        hover?.deactivate(skill: skillName)
    }

    override func scrollWheel(with event: NSEvent) {
        hover?.noteWheelScroll()
        super.scrollWheel(with: event)
    }
}

struct HoverDetector: NSViewRepresentable {
    let name: String
    let hover: HoverState
    func makeNSView(context: Context) -> HoverTrackingView {
        let view = HoverTrackingView()
        view.skillName = name
        view.hover = hover
        hover.register(view)
        return view
    }
    func updateNSView(_ nsView: HoverTrackingView, context: Context) {
        nsView.skillName = name
        nsView.hover = hover
        hover.attachScrollIfNeeded(from: nsView)
    }
}

struct SkillRowHighlight: View {
    @ObservedObject var hover: HoverState
    let name: String
    var body: some View {
        RoundedRectangle(cornerRadius: 6, style: .continuous)
            .fill(hover.current?.name == name ? Color.primary.opacity(0.08) : Color.clear)
            .transaction { $0.animation = nil }
    }
}

struct SkillHoverOverlay: View {
    @ObservedObject var hover: HoverState
    let skillClients: [String: [String: Metrics]]
    var body: some View {
        GeometryReader { panelGeo in
            if let hovered = hover.current {
                let card = skillCard(hovered.name)
                if hovered.frame.midY < panelGeo.size.height * 0.58 {
                    card
                        .offset(x: 18, y: max(8, hovered.frame.maxY + 4))
                } else {
                    VStack {
                        Spacer(minLength: 0)
                        card
                    }
                    .frame(width: 369, height: max(40, hovered.frame.minY - 4), alignment: .bottomLeading)
                    .offset(x: 18, y: 0)
                }
            }
        }
        .transaction { $0.animation = nil }
        .allowsHitTesting(false)
    }
    private func skillCard(_ skill: String) -> some View {
        let clients = skillClients[skill] ?? [:]
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("\(skill) · by harness").font(.caption.weight(.semibold))
                Spacer()
                if !clients.isEmpty {
                    Text("Saved tokens · %").font(.caption2).foregroundStyle(.secondary)
                }
            }
            Divider()
            if clients.isEmpty {
                Text("No samples in this window").font(.caption).foregroundStyle(.secondary)
            } else {
                ForEach(clients.keys.sorted(), id: \.self) { client in
                    if let c = clients[client] {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(client).font(.caption.weight(.medium))
                            Text("\(c.samples) \(c.samples == 1 ? "sample" : "samples")")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                            Spacer()
                            Text("\(c.saved.formatted()) · \(c.percent)")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(c.saved < 0 ? Color.orange : Color.primary)
                        }
                    }
                }
            }
        }
        .padding(10)
        .frame(width: 369, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor))
                .shadow(color: .black.opacity(0.18), radius: 5, x: 0, y: 2)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.16), lineWidth: 1)
        )
    }
}

struct Panel: View {
    @ObservedObject var data: Dashboard
    var s: Snapshot { data.snap }
    var m: Metrics { s.total }
    func stat(_ name:String,_ n:Int)->some View {
        VStack(alignment:.leading,spacing:4) {
            Text(name).font(.caption).foregroundStyle(.secondary)
            Text(n.formatted()).font(.system(size:13,weight:.semibold,design:.rounded)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
        }.frame(maxWidth:.infinity,alignment:.leading)
    }
    @ViewBuilder
    func section(_ title:String,_ rows:[String:Metrics],trackSkills:Bool=false)->some View {
        VStack(alignment:.leading,spacing:10) {
            HStack { Text(title).bold();Spacer();Text("Saved tokens · %").font(.caption).foregroundStyle(.secondary) }
            ForEach(rows.keys.sorted(),id:\.self) { name in
                if let v = rows[name] {
                    let row = HStack(alignment:.top) {
                        VStack(alignment:.leading,spacing:3) {
                            Text(name).fontWeight(.medium).lineLimit(2)
                            if v.input+v.output>0 {
                                Text("\(v.active.formatted()) fresh+out · \(v.cacheRate) cached").font(.caption).foregroundStyle(.secondary)
                                if v.large + v.drops > 0 {
                                    Text("\(v.large) large · \(v.drops) drops").font(.caption).foregroundStyle(.secondary)
                                }
                                if v.samples > 0 {
                                    Text("Estimated savings  \(v.estimatedRate(against:v.active))").font(.caption).foregroundStyle(.secondary)
                                }
                            } else {
                                Text(v.samples == 0 ? "No samples" : "\(v.full.formatted()) full → \(v.sent.formatted()) sent").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        Spacer()
                        Text(v.samples == 0 ? "—" : "\(v.saved.formatted()) · \(v.percent)").monospacedDigit().foregroundStyle(v.saved<0 ? Color.orange : Color.primary)
                    }
                    if trackSkills {
                        row
                            .padding(.vertical, 3)
                            .padding(.horizontal, 6)
                            .padding(.horizontal, -6)
                            .background(SkillRowHighlight(hover: data.hover, name: name))
                            .contentShape(Rectangle())
                            .background(HoverDetector(name: name, hover: data.hover))
                    } else {
                        row.help(s.skillClients[name] == nil ? name : s.breakdown(name))
                    }
                }
            }
        }
    }
    var body:some View {
        VStack(alignment:.leading,spacing:14) {
            HStack {
                Label("Token Max",systemImage:"chart.bar.xaxis").font(.headline)
                Spacer()
                Picker("Period",selection:$data.window) {
                    Text("1h").tag(3600); Text("24h").tag(86400); Text("All").tag(0)
                }.labelsHidden().pickerStyle(.segmented).frame(width:144)
            }
            if let error=s.error { Text(error).foregroundStyle(.orange) }
            else if s.stale { Text("Collector hasn't updated in over 3 minutes").foregroundStyle(.orange) }
            if s.error == nil || s.last > 0 {
                VStack(alignment:.leading,spacing:6) {
                    HStack {
                        Text("Tool output").font(.headline)
                        Spacer()
                        Text(m.percent).font(.title2.bold()).foregroundStyle(m.saved < 0 ? Color.orange : .teal)
                    }
                    if m.samples > 0 {
                        Text("\(m.full.formatted()) full → \(m.sent.formatted()) emitted · \(abs(m.saved).formatted()) \(m.saved < 0 ? "extra" : "saved")")
                    } else { Text("No tool comparisons") }
                }
                Divider()
                VStack(alignment:.leading,spacing:6) {
                    HStack {
                        Text("All sessions · savings").font(.headline)
                        Spacer()
                        Text(s.estimate).font(.title2.bold()).foregroundStyle(s.linked.saved < 0 ? Color.orange : .blue)
                    }
                    Text("\(m.active.formatted()) fresh + output tokens (\(m.seen.formatted()) with cache)")
                    if s.linked.samples > 0 && s.estimate != "—" {
                        Text("\(abs(s.linked.saved).formatted()) \(s.linked.saved < 0 ? "extra" : "fresh tokens avoided") on entry")
                    } else if m.active > 0 && m.samples == 0 {
                        Text("No bounded reads, searches, or PR Kit calls in this window").foregroundStyle(.secondary)
                    } else if m.samples > 0 {
                        Text("Waiting for matching harness usage").foregroundStyle(.secondary)
                    } else {
                        Text("No session activity in this window").foregroundStyle(.secondary)
                    }
                    if m.samples > s.linked.samples {
                        Text("\(m.samples-s.linked.samples) comparisons excluded without matching harness usage").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if s.error == nil || s.last > 0 { HStack { stat("Fresh input",m.fresh);stat("Cached input",m.cached);stat("Output",m.output) } }
            Divider()
            ScrollView {
                VStack(alignment:.leading,spacing:14) {
                    section("By skill",s.skills,trackSkills:true)
                    Text("Hover over a skill name for savings by harness.").font(.caption).foregroundStyle(.secondary)
                    Divider()
                    VStack(alignment:.leading,spacing:5) {
                        HStack { Text("Cache & context").bold(); Spacer(); Text("\(m.cacheRate) cached") }
                        Text("\((m.input-m.cached).formatted()) fresh input · \(m.large.formatted()) requests ≥100k")
                        Text("\(m.drops) cache drops · \(m.exposure.formatted()) input tokens")
                        if m.drops > 0 {
                            Text("\(m.switches) model changes · \(m.gaps) gaps ≥15 min").foregroundStyle(.orange)
                        }
                        if m.large > 0 { Text("Batch lookups and hand off at a task boundary.").font(.caption) }
                        Text("These signals have no measured savings. A drop means zero cache reads after a hit with ≥20k current input.").font(.caption).foregroundStyle(.secondary).fixedSize(horizontal:false,vertical:true)
                    }
                    if !s.groups.isEmpty { Divider();section("Harness & model",s.groups) }
                    if !s.phases.isEmpty { Divider();section("Workflow",s.phases) }
                    Text("Tool reductions use offline o200k counts. All sessions compares 1× avoided tool output against 1× fresh input + output (excluding repeated cache reads). Actual billing savings depend on cache reuse and provider pricing.").font(.caption).foregroundStyle(.secondary).fixedSize(horizontal:false,vertical:true)
                }.padding(.trailing,6)
            }.frame(height:216)
            Divider()
            HStack {
                Button("Refresh",systemImage:"arrow.clockwise"){data.refresh()}.labelStyle(.iconOnly).help("Refresh from local meter")
                Text(s.last>0 ? "Scanned "+Date(timeIntervalSince1970:Double(s.last)).formatted(date:.omitted,time:.standard) : "No recent scan").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Guide"){NSWorkspace.shared.open(root.appendingPathComponent("README.md"))}
                Button("Quit"){NSApp.terminate(nil)}
            }.buttonStyle(.borderless)
        }.padding(18).frame(width:405)
        .onDisappear { data.hover.reset() }
        .overlay(alignment: .topLeading) {
            SkillHoverOverlay(hover: data.hover, skillClients: s.skillClients)
        }
    }
}

@MainActor final class Delegate:NSObject,NSApplicationDelegate,NSPopoverDelegate {
    let data = Dashboard()
    let popup = NSPopover()
    func applicationDidFinishLaunching(_ notification:Notification) {
        data.status = NSStatusBar.system.statusItem(withLength:NSStatusItem.variableLength)
        let button=data.status.button!
        button.font=NSFont.monospacedDigitSystemFont(ofSize:12,weight:.medium)
        button.target=self;button.action = #selector(toggle)
        popup.behavior = .transient
        popup.delegate = self
        data.refresh()
        let host = NSHostingController(rootView:Panel(data:data))
        host.sizingOptions = [.preferredContentSize]
        popup.contentViewController = host
        popup.contentSize = host.view.fittingSize
        let timer=Timer.scheduledTimer(withTimeInterval:30,repeats:true){ [weak self] _ in
            Task { @MainActor in self?.data.refresh() }
        }
        timer.tolerance=4;data.timer=timer
        if CommandLine.arguments.contains("--test-popup") {
            popup.animates = false
            DispatchQueue.main.asyncAfter(deadline:.now()+0.8) { [self] in
                print("Before",popup.contentSize,button.window?.isVisible ?? false)
                toggle()
                DispatchQueue.main.asyncAfter(deadline:.now()+0.4) { [self] in
                let size = popup.contentSize
                print("Panel",size.width,size.height,"visible",popup.isShown,button.title,button.bounds.width)
                let probe = HoverTrackingView(frame: NSRect(x: 0, y: 0, width: 100, height: 24))
                let testHover = HoverState()
                probe.skillName = "PR Kit"
                probe.hover = testHover
                probe.updateTrackingAreas()
                let hasAlways = probe.trackingAreas.contains {
                    $0.options.contains(.activeAlways) && !$0.options.contains(.mouseMoved)
                }
                let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 200, height: 80))
                let doc = NSView(frame: NSRect(x: 0, y: 0, width: 200, height: 240))
                scroll.documentView = doc
                doc.addSubview(probe)
                testHover.attachScrollIfNeeded(from: probe)
                testHover.activate(skill: "PR Kit", frame: NSRect(x: 18, y: 340, width: 369, height: 36))
                scroll.contentView.scroll(to: NSPoint(x: 0, y: 40))
                let clearedOnScroll = (testHover.current == nil) && !testHover.canActivate
                testHover.reset()
                @MainActor func findDetectors(_ root: NSView) -> [HoverTrackingView] {
                    var out: [HoverTrackingView] = []
                    if let h = root as? HoverTrackingView { out.append(h) }
                    for child in root.subviews { out.append(contentsOf: findDetectors(child)) }
                    return out
                }
                let liveDetectors = popup.contentViewController.map { findDetectors($0.view) } ?? []
                let liveAttached = liveDetectors.count == 4 && data.hover.hasScrollObserver
                let shownBeforeClose = popup.isShown
                data.hover.activate(skill: "PR Kit", frame: NSRect(x: 18, y: 340, width: 369, height: 36))
                toggle()
                let clearedOnClose = data.hover.current == nil
                let valid = shownBeforeClose && !popup.isShown && size.width >= 380 && size.height >= 400 && hasAlways && clearedOnScroll && liveAttached && clearedOnClose
                print("HoverCheck", hasAlways, clearedOnScroll, liveDetectors.count, liveAttached, clearedOnClose)
                exit(valid ? 0 : 1)
                }
            }
        }
    }
    func popoverWillClose(_ notification: Notification) {
        data.hover.reset()
    }
    @objc func toggle(){
        data.hover.reset()
        if popup.isShown {popup.performClose(nil);return}
        data.refresh()
        let button=data.status.button!
        popup.show(relativeTo:button.bounds,of:button,preferredEdge:.minY)
        popup.contentViewController?.view.window?.makeKey()
    }
}
if CommandLine.arguments.contains("--check") {
    let args = Array(CommandLine.arguments.dropFirst())
    var window = 3600
    if let idx = args.firstIndex(of: "--window"), idx + 1 < args.count, let parsed = Int(args[idx + 1]) {
        window = parsed
    }
    let skipIndices = Set([args.firstIndex(of: "--check"), args.firstIndex(of: "--detail"), args.firstIndex(of: "--window"), args.firstIndex(of: "--window").map { $0 + 1 }].compactMap { $0 })
    let dbFile = args.enumerated().first(where: { !skipIndices.contains($0.offset) })?.element ?? root.appendingPathComponent("counts.db").path
    let snap = Snapshot.read(window, file: dbFile)
    if let err = snap.error { print(err); exit(1) }
    if CommandLine.arguments.contains("--detail") {
        for (k, v) in snap.skills.sorted(by: { $0.key < $1.key }) { print(k, v.saved, v.samples) }
        print("Signals", snap.total.cacheRate, snap.total.large, snap.total.drops, snap.total.exposure)
    }
    print(snap.total.percent, snap.total.saved, snap.groups.keys.sorted(), snap.phases.keys.sorted(), snap.estimate, snap.linked.saved, snap.total.active)
    exit(0)
}
let application=NSApplication.shared
let delegate=Delegate()
application.delegate=delegate
application.setActivationPolicy(.accessory)
application.run()
