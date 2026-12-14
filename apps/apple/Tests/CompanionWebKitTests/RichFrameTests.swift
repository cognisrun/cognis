import XCTest
import WebKit
import AppKit
import CompanionContract
@testable import CognisCompanion

/// Rich documents embed the server's custom view shell and video players. The bundled
/// host must load exactly those frames and keep refusing every other remote frame.
@MainActor
final class RichFrameTests: XCTestCase {
    private static let server = #"""
import http.server, importlib.util, sys
spec = importlib.util.spec_from_file_location("custom_frame", sys.argv[1] + "/cognis/rendering/custom_frame.py")
frame = importlib.util.module_from_spec(spec); spec.loader.exec_module(frame)
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/api/v1/deliverables/custom-frame":
            self.send_response(404); self.end_headers(); return
        body = frame.CUSTOM_FRAME_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", frame.CUSTOM_FRAME_CSP)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
print(httpd.server_address[1], flush=True)
httpd.serve_forever()
"""#
    // ui/src/lib/components/rich/blocks/VideoBlock.svelte
    private static let playerSandbox = "allow-scripts allow-same-origin allow-presentation allow-popups allow-popups-to-escape-sandbox"

    private var cleanup: [() -> Void] = []

    override func tearDown() async throws {
        cleanup.reversed().forEach { $0() }
        cleanup = []
    }

    /// The bundled host as the app runs it, on a profile whose server serves the checkout's own shell.
    private func openHost() async throws -> BundleWebView {
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = ["-c", Self.server, repo.path]
        process.standardOutput = output
        try process.run()
        cleanup.append { process.terminate() }
        let line = String(decoding: output.fileHandleForReading.availableData, as: UTF8.self)
        let port = try XCTUnwrap(Int(line.trimmingCharacters(in: .whitespacesAndNewlines)))

        let root = FileManager.default.temporaryDirectory.appendingPathComponent("cognis-rich-frame-\(UUID())")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        cleanup.append { try? FileManager.default.removeItem(at: root) }
        try "<html><head></head><body><!-- __sveltekit_test.app.start( --></body></html>"
            .write(to: root.appendingPathComponent("index.html"), atomically: true, encoding: .utf8)
        let profile = try ServerProfile("http://127.0.0.1:\(port)",
                                        storageNamespace: "cz.fpy.cognis.tests.rich-frame-\(UUID())")
        let host = try BundleWebView(profile: profile, root: root)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 900, height: 700),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host.web; window.orderFront(nil)
        cleanup.append { host.invalidate(); window.orderOut(nil) }
        host.start(path: "/login")
        for _ in 0..<100 {
            let ready = try? await host.web.evaluateJavaScript(
                "document.readyState === 'complete' && !!document.querySelector('meta[http-equiv]')")
            if ready as? Bool == true { return host }
            try await Task.sleep(for: .milliseconds(50))
        }
        struct HostDidNotLoad: Error {}
        XCTFail("The bundled host page did not load")
        throw HostDidNotLoad()
    }

    private func run(_ host: BundleWebView, _ body: String) async throws -> [String: Any] {
        let value = try await host.web.callAsyncJavaScript(body, arguments: [:], in: nil, contentWorld: .page)
        let report = try JSONSerialization.jsonObject(with: Data(try XCTUnwrap(value as? String).utf8))
        print("RICH_FRAME \(report)")
        return try XCTUnwrap(report as? [String: Any])
    }

    func testCustomViewRendersAndOnlyRichFramesPassThePolicy() async throws {
        let host = try await openHost()
        // The viewer's side of the custom view protocol (ui/src/lib/rich-custom): answer
        // the shell's `ready` with `init`; the view's runtime then reports its height.
        let report = try await run(host, """
            const CHANNEL = 'cognis-custom/1';
            const blocked = [];
            document.addEventListener('securitypolicyviolation', event => {
              if (event.effectiveDirective === 'frame-src') blocked.push(event.blockedURI);
            });
            const frame = (src, sandbox) => {
              const element = document.createElement('iframe');
              element.setAttribute('sandbox', sandbox);
              element.src = src;
              document.body.append(element);
            };
            const view = document.createElement('iframe');
            view.setAttribute('sandbox', 'allow-scripts');
            const height = new Promise(resolve => {
              const timer = setTimeout(() => resolve(null), 10000);
              addEventListener('message', event => {
                const message = event.data;
                if (event.source !== view.contentWindow || !message || message.channel !== CHANNEL) return;
                if (message.type === 'ready') view.contentWindow.postMessage({
                  channel: CHANNEL, type: 'init', instance: 'native-test',
                  state: { data: null, params: {}, status: 'fresh', error: null, can_act: false },
                  theme: { mode: 'light', tokens: {} }, actions: {}, assets: [], libraries: [],
                  source: '<div style="height:77px">View</div>',
                }, '*');
                if (message.type === 'resize') { clearTimeout(timer); resolve(message.height); }
              });
            });
            view.src = '/api/v1/deliverables/custom-frame';
            document.body.append(view);
            frame('https://www.youtube-nocookie.com/embed/aqz-KE-bpKQ?rel=0', '\(Self.playerSandbox)');
            frame('https://player.vimeo.com/video/76979871?dnt=1', '\(Self.playerSandbox)');
            // Controls: any other remote frame stays refused.
            frame('https://frames.example.invalid/page', 'allow-scripts');
            frame('/api/v1/deliverables/custom-frame-other', 'allow-scripts');
            const measured = await height;
            await new Promise(resolve => setTimeout(resolve, 300));
            return JSON.stringify({ height: measured, blocked });
            """)
        XCTAssertGreaterThanOrEqual(report["height"] as? Int ?? 0, 77, "The custom view rendered inside the shell")
        let blocked = report["blocked"] as? [String] ?? []
        XCTAssertFalse(blocked.contains { $0.contains("youtube-nocookie.com") || $0.contains("player.vimeo.com") })
        XCTAssertTrue(blocked.contains { $0.contains("frames.example.invalid") })
        XCTAssertTrue(blocked.contains { $0.contains("custom-frame-other") })
    }

    /// The view runs untrusted code: a frame it creates must not load, whatever the frame's
    /// document. In this WebKit its own script (listed in its policy) runs, an inline handler does not.
    func testACustomViewCannotLoadAFrameOfItsOwn() async throws {
        let host = try await openHost()
        var rejected = 0
        host.onNativeAction = { if case .childNavigationRejected = $0 { rejected += 1 } }
        let report = try await run(host, """
            const CHANNEL = 'cognis-custom/1';
            const view = document.createElement('iframe');
            view.setAttribute('sandbox', 'allow-scripts');
            const heights = [];
            const resized = new Promise(resolve => {
              const timer = setTimeout(resolve, 10000);
              addEventListener('message', event => {
                const message = event.data;
                if (event.source !== view.contentWindow || !message || message.channel !== CHANNEL) return;
                if (message.type === 'ready') view.contentWindow.postMessage({
                  channel: CHANNEL, type: 'init', instance: 'native-test',
                  state: { data: null, params: {}, status: 'fresh', error: null, can_act: false },
                  theme: { mode: 'light', tokens: {} }, actions: {}, assets: [], libraries: [],
                  source: '<iframe srcdoc="<p>nested</p>"></iframe><img src="data:," onerror="cognis.resize(300)">'
                    + '<script>cognis.resize(91); const made = document.createElement("iframe");'
                    + ' made.srcdoc = "<p>created</p>"; document.body.append(made);</scr' + 'ipt>',
                }, '*');
                if (message.type === 'resize') { heights.push(message.height); clearTimeout(timer); resolve(); }
              });
            });
            view.src = '/api/v1/deliverables/custom-frame';
            document.body.append(view);
            await resized;
            await new Promise(resolve => setTimeout(resolve, 800));
            return JSON.stringify({ heights });
            """)
        XCTAssertEqual(report["heights"] as? [Int], [91], "The view's script ran and its inline handler did not")
        // Both frames the view made, from its markup and from its script, were refused natively.
        XCTAssertGreaterThanOrEqual(rejected, 2, "The view's own frames were refused")
    }

    /// Live providers: run with COGNIS_LIVE_PROVIDER_TESTS=1 when network access is expected.
    func testVideoPlayersPlay() async throws {
        guard ProcessInfo.processInfo.environment["COGNIS_LIVE_PROVIDER_TESTS"] == "1" else {
            throw XCTSkip("Set COGNIS_LIVE_PROVIDER_TESTS=1 to load YouTube and Vimeo players.")
        }
        let host = try await openHost()
        var rejected = 0
        host.onNativeAction = { if case .childNavigationRejected = $0 { rejected += 1 } }
        // Each player is driven through its own postMessage API. YouTube must report playback.
        // Vimeo must load and answer; its playback fails with PlaybackError in any WKWebView
        // inside an XCTest process (also without this host), so that is checked in the app.
        let report = try await run(host, """
            const player = src => {
              const element = document.createElement('iframe');
              element.setAttribute('sandbox', '\(Self.playerSandbox)');
              element.setAttribute('allow', 'autoplay; encrypted-media; fullscreen');
              element.width = 480; element.height = 270;
              element.src = src;
              document.body.append(element);
              return element;
            };
            const youtube = player('https://www.youtube-nocookie.com/embed/aqz-KE-bpKQ?rel=0&enablejsapi=1&mute=1&origin='
              + encodeURIComponent(location.origin));
            const vimeo = player('https://player.vimeo.com/video/76979871?dnt=1&muted=1');
            const result = { youtube: false, vimeo: false };
            const done = new Promise(resolve => {
              setTimeout(resolve, 30000);
              addEventListener('message', event => {
                let data = event.data;
                if (typeof data === 'string') { try { data = JSON.parse(data); } catch { return; } }
                if (!data) return;
                if (event.source === youtube.contentWindow && (data.info?.playerState === 1 || (data.event === 'onStateChange' && data.info === 1))) result.youtube = true;
                if (event.source === vimeo.contentWindow && data.event === 'ready') result.vimeo = true;
                if (result.youtube && result.vimeo) resolve();
              });
            });
            const poke = setInterval(() => {
              youtube.contentWindow.postMessage(JSON.stringify({ event: 'listening', id: 1, channel: 'widget' }), '*');
              youtube.contentWindow.postMessage(JSON.stringify({ event: 'command', func: 'playVideo', args: [], id: 1, channel: 'widget' }), '*');
              vimeo.contentWindow.postMessage(JSON.stringify({ method: 'ping' }), 'https://player.vimeo.com');
            }, 1000);
            await done;
            clearInterval(poke);
            return JSON.stringify(result);
            """)
        XCTAssertEqual(report["youtube"] as? Bool, true, "YouTube reported playback")
        XCTAssertEqual(report["vimeo"] as? Bool, true, "The Vimeo player loaded")
        XCTAssertEqual(rejected, 0, "No player navigation was refused")
    }
}
