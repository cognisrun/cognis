import Foundation
import CryptoKit
import Security

/// Sign-in with an identity provider of the server (docs/specs/07-security-identity.md).
///
/// The app's web view cannot follow the provider's redirects, and providers such as Google refuse
/// embedded web views. A system web authentication session opens the server's start address; the
/// server's callback ends it at `cognis-sso://done` with a sealed result, which only the secret
/// whose S256 challenge started the attempt opens again.
public struct SingleSignOnRequest: Equatable, Sendable {
    public static let callbackScheme = "cognis-sso"

    public let provider: String
    /// Base64url SHA-256 of the secret that the requester keeps.
    public let challenge: String

    public init?(provider: String, challenge: String) {
        guard Self.isProviderID(provider),
              challenge.range(of: #"^[A-Za-z0-9_-]{43}\z"#, options: .regularExpression) != nil
        else { return nil }
        self.provider = provider
        self.challenge = challenge
    }

    /// The ID of a configured provider, as it appears in the server's addresses.
    public static func isProviderID(_ value: String) -> Bool {
        value.range(of: #"^[a-z0-9][a-z0-9-]{0,31}\z"#, options: .regularExpression) != nil
    }

    /// A fresh secret and the request that carries its challenge; native code keeps the secret.
    public static func make(provider: String) -> (request: SingleSignOnRequest, secret: String)? {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else { return nil }
        let secret = base64url(Data(bytes))
        guard let request = SingleSignOnRequest(provider: provider, challenge: challenge(of: secret)) else { return nil }
        return (request, secret)
    }

    public static func challenge(of secret: String) -> String {
        base64url(Data(SHA256.hash(data: Data(secret.utf8))))
    }

    /// The server's start address for this request; always the profile's own origin.
    public func startURL(profile: ServerProfile) -> URL? {
        var components = URLComponents(url: profile.origin, resolvingAgainstBaseURL: false)
        components?.path = "/api/auth/sso/\(provider)/start"
        components?.queryItems = [
            URLQueryItem(name: "client", value: "native"),
            URLQueryItem(name: "handoff", value: challenge),
        ]
        guard let url = components?.url, profile.contains(url) else { return nil }
        return url
    }

    public enum Outcome: Equatable, Sendable {
        case result(String)
        case cancelled
        case failed
    }

    /// Read where the session ended. Anything but the server's own answer is a failure.
    public static func outcome(of callback: URL?) -> Outcome {
        guard let callback, callback.scheme == callbackScheme, callback.host == "done",
              let items = URLComponents(url: callback, resolvingAgainstBaseURL: false)?.queryItems,
              items.count == 1, let item = items.first, let value = item.value
        else { return .failed }
        switch item.name {
        case "result" where !value.isEmpty && value.utf8.count <= 8192
            && value.range(of: #"^[A-Za-z0-9_-]+\z"#, options: .regularExpression) != nil:
            return .result(value)
        case "error" where value == "cancelled":
            return .cancelled
        default:
            return .failed
        }
    }

    private static func base64url(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}
