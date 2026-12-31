import XCTest
import WebKit
import AppKit
import CompanionContract
@testable import CognisCompanion

/// The web page's sign-in with an identity provider runs in a system web authentication session;
/// the host hands the page only what that session ended with.
@MainActor
final class SingleSignOnBridgeTests: XCTestCase {
    private var cleanup: [() -> Void] = []
    private let challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

    override func tearDown() async throws {
        cleanup.reversed().forEach { $0() }
        cleanup = []
    }

    private func openHost() async throws -> BundleWebView {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("cognis-sso-\(UUID())")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        cleanup.append { try? FileManager.default.removeItem(at: root) }
        try "<html><head></head><body><!-- __sveltekit_test.app.start( --></body></html>"
            .write(to: root.appendingPathComponent("index.html"), atomically: true, encoding: .utf8)
        let profile = try ServerProfile("http://127.0.0.1:18796", storageNamespace: "cz.fpy.cognis.tests.sso-\(UUID())")
        let host = try BundleWebView(profile: profile, root: root)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 600, height: 400),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host.web
        window.orderFront(nil)
        cleanup.append { host.invalidate(); window.orderOut(nil) }
        host.start(path: "/login")
        for _ in 0..<100 {
            let ready = try? await host.web.evaluateJavaScript(
                "document.readyState === 'complete' && !!document.querySelector('meta[http-equiv]')")
            if ready as? Bool == true { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        _ = try await host.web.evaluateJavaScript(
            "window.__answers = []; window.__cognisNativeReceive = (command) => window.__answers.push(command); true")
        return host
    }

    private func post(_ host: BundleWebView, _ payload: [String: Any]) async throws {
        let body: [String: Any] = ["version": 1, "generation": host.generation, "type": "sign-in", "payload": payload]
        _ = try await host.web.callAsyncJavaScript(
            "webkit.messageHandlers.cognis.postMessage(body); return true;",
            arguments: ["body": body], in: nil, contentWorld: .page)
    }

    private func answers(_ host: BundleWebView, count: Int) async throws -> [[String: Any]] {
        for _ in 0..<100 {
            let value = try await host.web.evaluateJavaScript("JSON.stringify(window.__answers)") as? String ?? "[]"
            let list = try JSONSerialization.jsonObject(with: Data(value.utf8)) as? [[String: Any]] ?? []
            if list.count >= count { return list }
            try await Task.sleep(for: .milliseconds(50))
        }
        return []
    }

    func testThePageGetsWhatTheSessionEndedWith() async throws {
        let host = try await openHost()
        var asked: [SingleSignOnRequest] = []
        var origins: [String] = []
        let release = AsyncStream<Void>.makeStream()
        host.signInRunner = { request, profile, _ in
            asked.append(request)
            origins.append(profile.origin.absoluteString)
            for await _ in release.stream { break }
            return .result("sealed-result")
        }

        try await post(host, ["provider": "company", "challenge": challenge])
        // A second request while the first runs, and one the contract refuses, start nothing.
        try await post(host, ["provider": "github", "challenge": challenge])
        try await post(host, ["provider": "company", "challenge": "short"])
        try await Task.sleep(for: .milliseconds(200))
        release.continuation.yield()

        let received = try await answers(host, count: 1)
        XCTAssertEqual(received.count, 1)
        let answer = try XCTUnwrap(received.first)
        XCTAssertEqual(answer["type"] as? String, "sign-in-result")
        XCTAssertEqual(answer["provider"] as? String, "company")
        XCTAssertEqual(answer["result"] as? String, "sealed-result")
        XCTAssertEqual(asked.map(\.provider), ["company"])
        XCTAssertEqual(origins, ["http://127.0.0.1:18796"])
    }

    func testACancelledSessionTellsThePage() async throws {
        let host = try await openHost()
        host.signInRunner = { _, _, _ in .cancelled }

        try await post(host, ["provider": "company", "challenge": challenge])

        let received = try await answers(host, count: 1)
        let answer = try XCTUnwrap(received.first)
        XCTAssertEqual(answer["error"] as? String, "cancelled")
        XCTAssertNil(answer["result"])
    }
}
