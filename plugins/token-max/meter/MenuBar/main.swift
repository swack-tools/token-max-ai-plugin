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
    @Published var window: Int = {
        if UserDefaults.standard.object(forKey: periodKey) != nil {
            let saved = UserDefaults.standard.integer(forKey: periodKey)
            if [3600, 86400, 0].contains(saved) { return saved }
        }
        return 86400
    }() {
        didSet {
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
    func section(_ title:String,_ rows:[String:Metrics])->some View {
        VStack(alignment:.leading,spacing:10) {
            HStack { Text(title).bold();Spacer();Text("Saved tokens · %").font(.caption).foregroundStyle(.secondary) }
            ForEach(rows.keys.sorted(),id:\.self) { name in
                if let v = rows[name] {
                    HStack(alignment:.top) {
                        VStack(alignment:.leading,spacing:3) {
                            Text(name).fontWeight(.medium).lineLimit(2).help(s.skillClients[name] == nil ? name : s.breakdown(name))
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
                    section("By skill",s.skills)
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
    }
}

@MainActor final class Delegate:NSObject,NSApplicationDelegate {
    let data = Dashboard()
    let popup = NSPopover()
    func applicationDidFinishLaunching(_ notification:Notification) {
        data.status = NSStatusBar.system.statusItem(withLength:NSStatusItem.variableLength)
        let button=data.status.button!
        button.font=NSFont.monospacedDigitSystemFont(ofSize:12,weight:.medium)
        button.target=self;button.action = #selector(toggle)
        popup.behavior = .transient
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
                let valid = popup.isShown && size.width >= 380 && size.height >= 400
                toggle()
                exit(valid && !popup.isShown ? 0 : 1)
                }
            }
        }
    }
    @objc func toggle(){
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
