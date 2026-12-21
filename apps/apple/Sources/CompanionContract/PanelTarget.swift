import Foundation

/// The compact panel shows one agent's direct chat.
public enum PanelTarget {
    public enum Presentation: Equatable, Sendable {
        case pending, unavailable
        case open(agent: String)
    }
    public static func presentation(requested: String?, lastAgent: String?, snapshot: Snapshot) -> Presentation {
        guard snapshot.authenticated, snapshot.agentsReady else { return .pending }
        guard let agent = requested ?? resolve(lastAgent: lastAgent, agents: snapshot.agents) else { return .unavailable }
        return .open(agent: agent)
    }
    /// Device-local history is only a preference, never proof of current access.
    public static func resolve(lastAgent: String?, agents: [TrayAgent]) -> String? {
        if let lastAgent, validIdentifier(lastAgent), agents.contains(where: { $0.agentId == lastAgent }) {
            return lastAgent
        }
        return agents.first?.agentId
    }

    public static func shouldDismiss(visible: Bool, currentAgent: String?, targetAgent: String,
                                     ownedInteraction: Bool) -> Bool {
        visible && currentAgent == targetAgent && !ownedInteraction
    }

    public static func historyKey(profile: ServerProfile) -> String {
        "CognisPanel-\(profile.storageIdentifier.uuidString)-lastAgent"
    }
}
