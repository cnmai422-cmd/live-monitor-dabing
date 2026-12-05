import AppKit
import WebKit

let backendURL: URL = {
    let args = ProcessInfo.processInfo.arguments
    if args.contains("--self-test"), let index = args.firstIndex(of: "--self-test-url"), index + 1 < args.count,
       let url = URL(string: args[index + 1]), url.scheme == "http", url.host == "127.0.0.1", url.port != nil {
        return url
    }
    return URL(string: "http://127.0.0.1:8878")!
}()

@main
final class LiveDesk: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var loading: NSView!
    var statusLabel: NSTextField!
    var spinner: NSProgressIndicator!
    var busy = false
    var dataFolder: URL?
    var startupLog = ""
    let selfTest = ProcessInfo.processInfo.arguments.contains("--self-test")
    var probeCount = 0
    var nativeStopIssued = false

    static func main() {
        let app = NSApplication.shared
        let delegate = LiveDesk()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
        withExtendedLifetime(delegate) {}
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        makeMenu()
        let config = WKWebViewConfiguration()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        config.websiteDataStore = .default()
        config.userContentController.addUserScript(WKUserScript(source:
            "window.__liveDeskErrors=[];addEventListener('error',e=>window.__liveDeskErrors.push(e.message));addEventListener('unhandledrejection',e=>window.__liveDeskErrors.push(String(e.reason)));",
            injectionTime: .atDocumentStart, forMainFrameOnly: true))
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false
        webView.setValue(false, forKey: "drawsBackground")
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 880),
            styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "直播采集台"
        window.minSize = NSSize(width: 880, height: 620)
        window.backgroundColor = NSColor(calibratedRed: 0.94, green: 0.96, blue: 0.98, alpha: 1)
        window.contentView = webView
        window.center()
        window.setFrameAutosaveName("LiveDeskMainWindow")
        window.isReleasedWhenClosed = false
        if !selfTest {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        makeLoading()
        connect()
        if selfTest {
            DispatchQueue.main.asyncAfter(deadline: .now() + 45) {
                print("FAIL: 原生 WebKit 检查超时")
                exit(1)
            }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        if !flag { connect() }
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func makeMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appItem.submenu = appMenu
        appMenu.addItem(withTitle: "关于直播采集台", action: #selector(about), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出直播采集台", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "编辑")
        editItem.submenu = edit
        main.addItem(editItem)
        edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let workspaceItem = NSMenuItem()
        let workspace = NSMenu(title: "工作台")
        workspaceItem.submenu = workspace
        main.addItem(workspaceItem)
        workspace.addItem(withTitle: "刷新控制台", action: #selector(reload), keyEquivalent: "r")
        workspace.addItem(withTitle: "连接 / 恢复后台", action: #selector(retry), keyEquivalent: "")
        workspace.addItem(withTitle: "打开数据文件夹", action: #selector(openData), keyEquivalent: "d")
        workspace.addItem(.separator())
        workspace.addItem(withTitle: "停止全部监控", action: #selector(stopAll), keyEquivalent: "")
        workspace.addItem(.separator())
        workspace.addItem(withTitle: "使用说明", action: #selector(help), keyEquivalent: "?")
        NSApp.mainMenu = main
    }

    func makeLoading() {
        loading = NSView()
        loading.wantsLayer = true
        loading.layer?.backgroundColor = NSColor(calibratedRed: 0.94, green: 0.96, blue: 0.98, alpha: 1).cgColor
        loading.translatesAutoresizingMaskIntoConstraints = false
        webView.addSubview(loading)
        NSLayoutConstraint.activate([
            loading.topAnchor.constraint(equalTo: webView.topAnchor), loading.bottomAnchor.constraint(equalTo: webView.bottomAnchor),
            loading.leadingAnchor.constraint(equalTo: webView.leadingAnchor), loading.trailingAnchor.constraint(equalTo: webView.trailingAnchor)])
        let title = NSTextField(labelWithString: "直播采集台")
        title.font = .systemFont(ofSize: 29, weight: .semibold)
        title.textColor = NSColor(calibratedRed: 0.15, green: 0.23, blue: 0.33, alpha: 1)
        title.alignment = .center
        statusLabel = NSTextField(wrappingLabelWithString: "正在连接本机采集后台…")
        statusLabel.font = .systemFont(ofSize: 13)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.alignment = .center
        spinner = NSProgressIndicator()
        spinner.style = .spinning
        spinner.controlSize = .regular
        spinner.startAnimation(nil)
        let retryButton = NSButton(title: "重新连接", target: self, action: #selector(retry))
        retryButton.bezelStyle = .rounded
        let stack = NSStackView(views: [title, spinner, statusLabel, retryButton])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 20
        stack.translatesAutoresizingMaskIntoConstraints = false
        loading.addSubview(stack)
        NSLayoutConstraint.activate([stack.centerXAnchor.constraint(equalTo: loading.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: loading.centerYAnchor), stack.widthAnchor.constraint(equalToConstant: 480),
            statusLabel.widthAnchor.constraint(equalTo: stack.widthAnchor)])
    }

    func checkBackend(_ completion: @escaping ([String: Any]?) -> Void) {
        var request = URLRequest(url: backendURL.appendingPathComponent("api/state"))
        request.timeoutInterval = 4
        request.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: request) { data, response, _ in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200
            let state = ok ? data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } : nil
            completion(state)
        }.resume()
    }

    func connect() {
        guard !busy else { return }
        busy = true
        loading.isHidden = false
        statusLabel.stringValue = "正在连接本机采集后台…"
        spinner.startAnimation(nil)
        checkBackend { state in
            if let state { DispatchQueue.main.async { self.ready(state) }; return }
            DispatchQueue.main.async { self.statusLabel.stringValue = "正在启动独立采集后台，已有监控配置会保留…" }
            DispatchQueue.global(qos: .userInitiated).async { self.startBackend() }
        }
    }

    func startBackend() {
        guard let resources = Bundle.main.resourceURL else { fail("App 资源缺失，请重新下载。"); return }
        let process = Process()
        let python = resources.appendingPathComponent("runtime/bin/python3.12")
        process.executableURL = python
        process.arguments = [resources.appendingPathComponent("desktop_bootstrap.py").path,
            Bundle.main.object(forInfoDictionaryKey: "LiveDeskWorkspacePath") as? String ?? ""]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONHOME"] = resources.appendingPathComponent("runtime").path
        env["PYTHONPATH"] = resources.appendingPathComponent("packages").path
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        process.environment = env
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        do {
            try process.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            startupLog = String(data: data, encoding: .utf8) ?? ""
            if process.terminationStatus != 0 { fail("后台启动失败。\n" + String(startupLog.suffix(500))); return }
            checkBackend { state in
                if let state { DispatchQueue.main.async { self.ready(state) } }
                else { self.fail("后台尚未就绪，请稍后点击重新连接。") }
            }
        } catch { fail("无法启动采集后台：\n" + error.localizedDescription) }
    }

    func ready(_ state: [String: Any]) {
        busy = false
        if let folder = state["data_dir"] as? String { dataFolder = URL(fileURLWithPath: folder) }
        webView.load(URLRequest(url: backendURL))
    }

    func fail(_ message: String) {
        DispatchQueue.main.async {
            if self.selfTest { print("FAIL: " + message); exit(1) }
            self.busy = false
            self.spinner.stopAnimation(nil)
            self.statusLabel.stringValue = message
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if webView.url?.host == "127.0.0.1" { loading.isHidden = true; spinner.stopAnimation(nil) }
        if selfTest { probe() }
    }

    func probe() {
        probeCount += 1
        webView.evaluateJavaScript("({title:document.title,connection:document.querySelector('#connection')?.textContent,accounts:document.querySelectorAll('#accounts-body tr').length,enabled:typeof state==='undefined'?null:state.accounts.filter(a=>a.enabled).length,active:typeof state==='undefined'?null:state.sessions.filter(s=>!s.ended).length,errors:window.__liveDeskErrors||[]})") { result, error in
            if let value = result as? [String: Any],
               let connection = value["connection"] as? String, connection.contains("运行中") {
                let errors = value["errors"] as? [String] ?? []
                guard errors.isEmpty, !self.local(URL(string: "https://live.douyin.com/123")) else {
                    print("FAIL: 原生页面脚本或导航检查失败", errors)
                    exit(1)
                }
                let testStop = ProcessInfo.processInfo.arguments.contains("--self-test-stop-all") && backendURL.port != 8876 && backendURL.port != 8878
                if testStop && !self.nativeStopIssued {
                    self.nativeStopIssued = true
                    self.stopAll()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { self.probe() }
                    return
                }
                if testStop && ((value["enabled"] as? Int) != 0 || (value["active"] as? Int) != 0) {
                    if self.probeCount > 35 { print("FAIL: 原生停止全部未完成"); exit(1) }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { self.probe() }
                    return
                }
                print("PASS: 原生 WebKit 已加载控制台、连接后台并显示账号，外部直播间导航被阻止。", value)
                NSApp.terminate(nil)
            } else if self.probeCount < 15 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.probe() }
            } else {
                print("FAIL: 原生页面未就绪", error?.localizedDescription ?? String(describing: result))
                exit(1)
            }
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        fail("控制台暂时无法连接，请点击重新连接。\n" + error.localizedDescription)
    }

    func local(_ url: URL?) -> Bool {
        guard let url else { return false }
        return url.scheme == "http" && url.host == "127.0.0.1" && url.port == backendURL.port
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard local(navigationAction.request.url) else { decisionHandler(.cancel); return }
        decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let response = navigationResponse.response as? HTTPURLResponse
        let attachment = response?.value(forHTTPHeaderField: "Content-Disposition")?.lowercased().contains("attachment") == true
        decisionHandler(attachment || !navigationResponse.canShowMIMEType ? .download : .allow)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? { nil }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.title = "保存采集文件"
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    @objc func reload() { webView.reload() }
    @objc func retry() { connect() }
    @objc func openData() { if let dataFolder { NSWorkspace.shared.open(dataFolder) } }
    @objc func about() {
        NSApp.orderFrontStandardAboutPanel(options: [.applicationName: "直播采集台", .applicationVersion: "1.4.0",
            .credits: NSAttributedString(string: "抖音 / 快手 · 本地监控、录制与评论归档\nMac 独立窗口版")])
    }
    @objc func help() {
        let alert = NSAlert()
        alert.messageText = "直播采集台"
        alert.informativeText = "添加直播间后开启监控，开播后自动录制。\n\n关闭 App 窗口不会停止后台录制。需要停止时，请暂停账号或选择「工作台 → 停止全部监控」。\n\nApp 只显示本机控制台，不会自动打开或跳转直播间。录像与账号配置保存在本机，可通过「工作台 → 打开数据文件夹」查看。"
        alert.beginSheetModal(for: window)
    }
    @objc func stopAll() {
        webView.evaluateJavaScript("if(typeof stopAllMonitoring==='function'){stopAllMonitoring();}else{api('/api/monitoring/pause-all',{}).then(()=>refresh()).catch(e=>alert(e.message));} void 0;", completionHandler: nil)
    }
}
