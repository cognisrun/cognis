import Foundation
import CryptoKit

public enum HostError: Error { case invalidServer, invalidMessage, incompatibleProtocol }

public struct ServerProfile: Equatable, Sendable {
    public let origin: URL
    public let storageIdentifier: UUID
    public var isAcceptanceServer: Bool { origin.absoluteString == "http://127.0.0.1:18763" }

    public init(_ input: String, storageNamespace: String = "cz.fpy.cognis.companion") throws {
        guard let parts = URLComponents(string: input.trimmingCharacters(in: .whitespacesAndNewlines)),
              let scheme = parts.scheme?.lowercased(), let host = parts.host?.lowercased(),
              !host.isEmpty, parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/",
              parts.port == nil || (1...65535).contains(parts.port!),
              scheme == "https" || (scheme == "http" && ["localhost", "127.0.0.1", "[::1]", "::1"].contains(host))
        else { throw HostError.invalidServer }
        var normalized = parts
        normalized.scheme = scheme
        normalized.host = host
        normalized.path = ""
        if (scheme == "https" && normalized.port == 443) || (scheme == "http" && normalized.port == 80) {
            normalized.port = nil
        }
        guard let url = normalized.url else { throw HostError.invalidServer }
        origin = url
        // Isolate cookies even across different server ports.
        // Preserve the standard app's existing profile mapping. Preview and
        // acceptance also separate storage by immutable native package identity.
        let seed = storageNamespace == "cz.fpy.cognis.companion"
            ? url.absoluteString : storageNamespace + "\0" + url.absoluteString
        let d = Array(SHA256.hash(data: Data(seed.utf8)))
        storageIdentifier = UUID(uuid: (
            d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7],
            d[8], d[9], d[10], d[11], d[12], d[13], d[14], d[15]
        ))
    }

    public func contains(_ url: URL) -> Bool {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.user == nil, components.password == nil else { return false }
        components.path = ""; components.query = nil; components.fragment = nil
        guard let candidate = try? ServerProfile(components.string ?? "") else { return false }
        return candidate.origin == origin
    }
}

public struct TrayAgent: Codable, Equatable, Sendable {
    public let agentId: String
    public let name: String
    public var isValid: Bool {
        validIdentifier(agentId) && !name.isEmpty && name.count <= 80
            && !name.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
    }
}

public struct Snapshot: Codable, Sendable {
    public let epoch: Int
    public let authenticated: Bool
    public let connection: String
    public let agents: [TrayAgent]
    /// Queued panel links wait until agent discovery is authoritative.
    public let agentsReady: Bool
    public var isValid: Bool {
        epoch >= 1 && epoch <= 1_000_000
        && ["idle", "connecting", "connected", "reconnecting", "stalled"].contains(connection)
        && agents.allSatisfy(\.isValid)
        && Set(agents.map(\.agentId)).count == agents.count
        && (authenticated || (agents.isEmpty && !agentsReady))
    }
}

public enum BridgeMessage: Sendable {
    case openReference(String)
    case saveDiagnostic(DiagnosticExport)
    case openMain(String)
    case openWindow(String)
    case openResourceWindow(StandaloneTarget)
    case panelState(String?, String?)
    case notificationSettings(String)
    case appearance(String, String)
    /// The colour an open app band paints at the document's top edge, or the app colour again, for the title bar.
    case topChrome(String)
    case snapshot(Snapshot)
    case route(String)
    case dismiss
    case notificationScope(String, String?)
    case notification(NativeNotificationIntent)
    case notificationReview
    /// Keep the display awake for this document (a custom view's `cognis.keepAwake`), or stop.
    case keepAwake(Bool)
    /// Sign in with an identity provider in a system web authentication session.
    case signIn(SingleSignOnRequest)
    public static func decode(_ body: Any, generation: String, trustedMainFrame: Bool) throws -> BridgeMessage {
        guard trustedMainFrame, JSONSerialization.isValidJSONObject(body),
              let value = body as? [String: Any],
              Set(value.keys) == ["version", "generation", "type", "payload"],
              let version = value["version"] as? Int else { throw HostError.invalidMessage }
        guard version == 1 else { throw HostError.incompatibleProtocol }
        guard value["generation"] as? String == generation,
              let type = value["type"] as? String,
              let payload = value["payload"] as? [String: Any],
              try JSONSerialization.data(withJSONObject: body).count <= (
                type == "save-diagnostic" ? DiagnosticExport.maximumEnvelopeBytes
                  : type == "snapshot" ? 524_288 : 32_768)
        else { throw HostError.invalidMessage }
        switch type {
        case "open-reference":
            guard Set(payload.keys) == ["path"], let path = payload["path"] as? String, validRoute(path)
            else { throw HostError.invalidMessage }
            return .openReference(path)
        case "save-diagnostic": return .saveDiagnostic(try DiagnosticExport.decode(payload))
        case "notification-settings":
            guard Set(payload.keys) == ["action"], let action = payload["action"] as? String,
                  ["status", "show"].contains(action) else { throw HostError.invalidMessage }
            return .notificationSettings(action)
        case "panel-state":
            guard Set(payload.keys) == ["agentId", "conversationId"],
                  payload["agentId"] is NSNull || (payload["agentId"] as? String).map(validIdentifier) == true,
                  payload["conversationId"] is NSNull || (payload["conversationId"] as? String).map(validIdentifier) == true
            else { throw HostError.invalidMessage }
            return .panelState(payload["agentId"] as? String, payload["conversationId"] as? String)
        case "notification-scope":
            guard Set(payload.keys) == ["scope", "account"],
                  let scope = payload["scope"] as? String, UUID(uuidString: scope) != nil,
                  payload["account"] is NSNull || payload["account"] is String else { throw HostError.invalidMessage }
            let account = payload["account"] as? String
            guard account == nil || (account!.utf8.count <= 254 && account!.contains("@")) else { throw HostError.invalidMessage }
            return .notificationScope(scope, account)
        case "notification":
            guard Set(payload.keys) == ["scope", "id", "kind", "target", "presentation"],
                  let scope = payload["scope"] as? String, UUID(uuidString: scope) != nil,
                  let id = payload["id"] as? String, id.utf8.count <= 400,
                  id.range(of: #"^(terminal|notification):[A-Za-z0-9_:.\-+]+$"#, options: .regularExpression) != nil,
                  let kind = payload["kind"] as? String, let target = payload["target"] as? String
            else { throw HostError.invalidMessage }
            let destination = NotificationTarget(kind: kind, target: target)
            guard destination.isValid, let presentation = payload["presentation"] as? [String: Any],
                  Set(presentation.keys) == ["title", "subtitle", "body", "sender", "approval"]
            else { throw HostError.invalidMessage }
            if let sender = presentation["sender"] as? [String: Any] {
                guard Set(sender.keys) == ["id", "name", "png"], kind == "chat", id.hasPrefix("terminal:")
                else { throw HostError.invalidMessage }
            } else if !(presentation["sender"] is NSNull) { throw HostError.invalidMessage }
            if let approval = presentation["approval"] as? [String: Any] {
                guard Set(approval.keys) == ["actionId", "revision", "submissionId"], id.hasPrefix("notification:")
                else { throw HostError.invalidMessage }
            } else if !(presentation["approval"] is NSNull) { throw HostError.invalidMessage }
            let content = try JSONDecoder().decode(NotificationPresentation.self, from: JSONSerialization.data(withJSONObject: presentation))
            guard content.isValid else { throw HostError.invalidMessage }
            return .notification(NativeNotificationIntent(scope: scope, id: id, target: destination, presentation: content))
        case "notification-review":
            guard payload.isEmpty else { throw HostError.invalidMessage }
            return .notificationReview
        case "appearance":
            guard Set(payload.keys) == ["theme", "background"],
                  let theme = payload["theme"] as? String, ["dark", "light"].contains(theme),
                  let background = payload["background"] as? String,
                  background.range(of: #"^#[0-9a-fA-F]{6}$"#, options: .regularExpression) != nil
            else { throw HostError.invalidMessage }
            return .appearance(theme, background)
        case "top-chrome":
            guard Set(payload.keys) == ["background"], let background = payload["background"] as? String,
                  background.range(of: #"^#[0-9a-fA-F]{6}\z"#, options: .regularExpression) != nil
            else { throw HostError.invalidMessage }
            return .topChrome(background)
        case "snapshot":
            guard Set(payload.keys) == ["epoch", "authenticated", "connection", "agents", "agentsReady"]
            else { throw HostError.invalidMessage }
            let snapshot = try JSONDecoder().decode(Snapshot.self, from: JSONSerialization.data(withJSONObject: payload))
            guard let agents = payload["agents"] as? [[String: Any]],
                  agents.allSatisfy({ Set($0.keys) == ["agentId", "name"] }) else { throw HostError.invalidMessage }
            guard snapshot.isValid else { throw HostError.invalidMessage }
            return .snapshot(snapshot)
        case "open-main":
            guard Set(payload.keys) == ["path"], let path = payload["path"] as? String,
                  path.range(of: #"^/chat/[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
            else { throw HostError.invalidMessage }
            return .openMain(path)
        case "open-window":
            guard Set(payload.keys) == ["conversationId"],
                  let id = payload["conversationId"] as? String, validIdentifier(id)
            else { throw HostError.invalidMessage }
            return .openWindow(id)
        case "open-resource-window":
            guard Set(payload.keys) == ["kind", "id"],
                  let rawKind = payload["kind"] as? String,
                  let kind = StandaloneTarget.Kind(rawValue: rawKind), kind != .conversation,
                  let id = payload["id"] as? String, validIdentifier(id)
            else { throw HostError.invalidMessage }
            return .openResourceWindow(StandaloneTarget(kind: kind, id: id))
        case "route":
            guard Set(payload.keys) == ["path"], let path = payload["path"] as? String,
                  validRoute(path) else { throw HostError.invalidMessage }
            return .route(path)
        case "dismiss":
            guard payload.isEmpty else { throw HostError.invalidMessage }
            return .dismiss
        case "keep-awake":
            // A JSON boolean only: Foundation also bridges the numbers 0 and 1 to Bool.
            guard Set(payload.keys) == ["on"], let on = payload["on"] as? NSNumber,
                  CFGetTypeID(on) == CFBooleanGetTypeID() else { throw HostError.invalidMessage }
            return .keepAwake(on.boolValue)
        case "sign-in":
            guard Set(payload.keys) == ["provider", "challenge"],
                  let provider = payload["provider"] as? String, let challenge = payload["challenge"] as? String,
                  let request = SingleSignOnRequest(provider: provider, challenge: challenge)
            else { throw HostError.invalidMessage }
            return .signIn(request)
        default: throw HostError.invalidMessage
        }
    }
}

public func validIdentifier(_ value: String) -> Bool {
    !value.isEmpty && value.utf8.count <= 160
    && value.range(of: "^[a-zA-Z0-9_-]+$", options: .regularExpression) != nil
}
public func validRoute(_ value: String) -> Bool {
    value.utf8.count <= 512
    && value.range(of: "^/(?:$|[a-zA-Z0-9/_%-]+(?:\\?[a-zA-Z0-9_=&%-]*)?)$", options: .regularExpression) != nil
    && !value.hasPrefix("//") && !value.lowercased().contains("%2f") && !value.lowercased().contains("%5c")
}
public func bundledAsset(_ url: URL, root: URL) -> URL? {
    guard url.scheme == "cognisbundle", url.host == "app", url.user == nil, url.password == nil,
          url.port == nil, url.query == nil, url.fragment == nil,
          !url.path.contains("\\"), !url.path.contains("\0") else { return nil }
    let base = root.resolvingSymlinksInPath().standardizedFileURL
    let file = base.appendingPathComponent(url.path).resolvingSymlinksInPath().standardizedFileURL
    guard file.path.hasPrefix(base.path + "/"), !url.path.split(separator: "/").contains("..") else { return nil }
    return file
}
