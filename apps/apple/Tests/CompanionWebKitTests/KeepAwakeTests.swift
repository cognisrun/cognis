import XCTest
import WebKit
import AppKit
import IOKit.pwr_mgt
import CompanionContract
@testable import CognisCompanion

/// WKWebView refuses the Screen Wake Lock API, so a custom view's `cognis.keepAwake` reaches
/// the bundled host, which keeps the display awake for the current document only.
@MainActor
final class KeepAwakeTests: XCTestCase {
    private var cleanup: [() -> Void] = []

    override func tearDown() async throws {
        cleanup.reversed().forEach { $0() }
        cleanup = []
    }

    /// Whether this process holds a display-sleep assertion, as `pmset -g assertions` reports it.
    private func displayKeptAwake() -> Bool {
        var unmanaged: Unmanaged<CFDictionary>?
        guard IOPMCopyAssertionsByProcess(&unmanaged) == kIOReturnSuccess,
              let byProcess = unmanaged?.takeRetainedValue() as? [NSNumber: [[String: Any]]] else { return false }
        let own = byProcess[NSNumber(value: ProcessInfo.processInfo.processIdentifier)] ?? []
        return own.contains {
            $0[kIOPMAssertionTypeKey as String] as? String == kIOPMAssertionTypePreventUserIdleDisplaySleep as String
        }
    }

    private func openHost() async throws -> (BundleWebView, NSWindow) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("cognis-keep-awake-\(UUID())")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        cleanup.append { try? FileManager.default.removeItem(at: root) }
        try "<html><head></head><body><!-- __sveltekit_test.app.start( --></body></html>"
            .write(to: root.appendingPathComponent("index.html"), atomically: true, encoding: .utf8)
        let profile = try ServerProfile("http://127.0.0.1:18795", storageNamespace: "cz.fpy.cognis.tests.keep-awake-\(UUID())")
        let host = try BundleWebView(profile: profile, root: root)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 600, height: 400),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host.web
        window.orderFront(nil)
        cleanup.append { host.invalidate(); window.orderOut(nil) }
        try await load(host)
        // As the app publishes it (CompanionApp.publishVisibility).
        host.setDocumentVisible(true)
        return (host, window)
    }

    /// Start a fresh bundled document and wait until it, not the previous one, has loaded.
    private func load(_ host: BundleWebView) async throws {
        _ = try? await host.web.evaluateJavaScript("window.__previousDocument = true")
        host.start(path: "/login")
        for _ in 0..<100 {
            let ready = try? await host.web.evaluateJavaScript(
                "document.readyState === 'complete' && !window.__previousDocument && !!document.querySelector('meta[http-equiv]')")
            if ready as? Bool == true { return }
            try await Task.sleep(for: .milliseconds(50))
        }
        struct HostDidNotLoad: Error {}
        throw HostDidNotLoad()
    }

    private func post(_ host: BundleWebView, on: Bool, fromChildFrame: Bool = false) async throws {
        let body: [String: Any] = ["version": 1, "generation": host.generation, "type": "keep-awake", "payload": ["on": on]]
        // A same-origin child frame the host admits (an HTML preview blob); it can reach the handler.
        let script = fromChildFrame ? """
            const frame = document.createElement('iframe');
            const loaded = new Promise((resolve, reject) => {
              frame.onload = resolve;
              setTimeout(() => reject(new Error('The child frame did not load')), 5000);
            });
            frame.src = URL.createObjectURL(new Blob(['<p>child</p>'], { type: 'text/html' }));
            document.body.append(frame);
            await loaded;
            frame.contentWindow.webkit.messageHandlers.cognis.postMessage(body);
            return true;
            """ : "webkit.messageHandlers.cognis.postMessage(body); return true;"
        _ = try await host.web.callAsyncJavaScript(script, arguments: ["body": body], in: nil, contentWorld: .page)
        try await Task.sleep(for: .milliseconds(200))
    }

    func testTheDocumentKeepsTheDisplayAwakeUntilItStopsOrIsTornDown() async throws {
        XCTAssertFalse(displayKeptAwake())
        let (host, _) = try await openHost()
        try await post(host, on: true)
        XCTAssertTrue(displayKeptAwake())
        try await post(host, on: true)
        try await post(host, on: false)
        XCTAssertFalse(displayKeptAwake())

        try await post(host, on: true)
        XCTAssertTrue(displayKeptAwake())
        // A new document starts without the previous one's assertion.
        try await load(host)
        XCTAssertFalse(displayKeptAwake())

        try await post(host, on: true)
        XCTAssertTrue(displayKeptAwake())
        host.invalidate()
        XCTAssertFalse(displayKeptAwake())
    }

    func testOnlyTheMainFrameCanKeepTheDisplayAwake() async throws {
        let (host, _) = try await openHost()
        try await post(host, on: true, fromChildFrame: true)
        XCTAssertFalse(displayKeptAwake())
        try await post(host, on: true)
        XCTAssertTrue(displayKeptAwake())
    }

    func testAHiddenWindowLetsTheDisplaySleepWithoutTheDocumentsHelp() async throws {
        let (host, window) = try await openHost()
        try await post(host, on: true)
        XCTAssertTrue(displayKeptAwake())
        // The document is not asked: its web process may be stalled while the window closes.
        window.orderOut(nil)
        host.setDocumentVisible(false)
        XCTAssertFalse(displayKeptAwake())
        window.orderFront(nil)
        host.setDocumentVisible(true)
        XCTAssertTrue(displayKeptAwake())
        try await post(host, on: false)
        XCTAssertFalse(displayKeptAwake())
        host.setDocumentVisible(false)
        try await post(host, on: true)
        XCTAssertFalse(displayKeptAwake())
    }
}
