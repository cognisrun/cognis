import XCTest
@testable import CompanionContract

final class PanelTargetTests: XCTestCase {
    func testExplicitAndHistoryLaunchWaitForAgentDiscovery() throws {
        func snapshot(ready: Bool) throws -> Snapshot {
            let data = Data("""
                {"epoch":1,"authenticated":true,"connection":"connected",
                 "agents":[{"agentId":"agent_a","name":"A"}],"agentsReady":\(ready)}
                """.utf8)
            let payload = try JSONSerialization.jsonObject(with: data)
            let message: [String: Any] = ["version": 1, "generation": "test-generation",
                "type": "snapshot", "payload": payload]
            guard case .snapshot(let snapshot) = try BridgeMessage.decode(message,
                generation: "test-generation", trustedMainFrame: true) else {
                throw HostError.invalidMessage
            }
            return snapshot
        }
        let loading = try snapshot(ready: false)
        for requested in [nil, "agent_a"] {
            XCTAssertEqual(PanelTarget.presentation(requested: requested, lastAgent: "agent_a", snapshot: loading), .pending)
        }
        let ready = try snapshot(ready: true)
        XCTAssertEqual(PanelTarget.presentation(requested: "agent_a", lastAgent: nil, snapshot: ready), .open(agent: "agent_a"))
        XCTAssertEqual(PanelTarget.presentation(requested: nil, lastAgent: nil, snapshot: ready), .open(agent: "agent_a"))
    }
    func testHistoryThenCatalogueWithRemovedAgentFallback() throws {
        let agents = try JSONDecoder().decode([TrayAgent].self, from: Data("""
            [{"agentId":"agent_b","name":"B"},{"agentId":"agent_c","name":"C"}]
            """.utf8))
        XCTAssertEqual(PanelTarget.resolve(lastAgent: "agent_c", agents: agents), "agent_c")
        XCTAssertEqual(PanelTarget.resolve(lastAgent: "agent_deleted", agents: agents), "agent_b")
        XCTAssertEqual(PanelTarget.resolve(lastAgent: nil, agents: agents), "agent_b")
        XCTAssertNil(PanelTarget.resolve(lastAgent: "agent_deleted", agents: []))
    }
    func testProfileHistoryIsDeviceLocalAndSurvivesNewDefaultsInstance() throws {
        let suite = "cz.fpy.cognis.tests.history.\(UUID())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let first = try ServerProfile("https://first.test"), second = try ServerProfile("https://second.test")
        defaults.set("agent_b", forKey: PanelTarget.historyKey(profile: first))
        XCTAssertEqual(UserDefaults(suiteName: suite)!.string(forKey: PanelTarget.historyKey(profile: first)), "agent_b")
        XCTAssertNil(defaults.string(forKey: PanelTarget.historyKey(profile: second)))
    }
    func testToggleProtectsOwnedInteractions() {
        XCTAssertTrue(PanelTarget.shouldDismiss(visible: true, currentAgent: "a", targetAgent: "a", ownedInteraction: false))
        for (visible, current, owned) in [(false, "a", false), (true, "b", false), (true, "a", true)] {
            XCTAssertFalse(PanelTarget.shouldDismiss(visible: visible, currentAgent: current, targetAgent: "a",
                ownedInteraction: owned))
        }
    }
    func testShortcutDefaultValidationPersistenceAndDisable() throws {
        let suite = "cz.fpy.cognis.tests.shortcut.\(UUID())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        XCTAssertEqual(HotKeyPreference.load(from: defaults), HotKeyPreference(keyCode: 8, modifiers: 6400))
        XCTAssertFalse(HotKeyPreference(keyCode: 8, modifiers: 0).isValid)
        XCTAssertFalse(HotKeyPreference(keyCode: 53, modifiers: 256).isValid)
        let changed = HotKeyPreference(keyCode: 49, modifiers: HotKeyPreference.control)
        XCTAssertTrue(changed.isValid)
        try HotKeyPreference.save(changed, to: defaults)
        XCTAssertEqual(HotKeyPreference.load(from: defaults), changed)
        try HotKeyPreference.save(nil, to: defaults)
        XCTAssertNil(HotKeyPreference.load(from: defaults))
    }
}
