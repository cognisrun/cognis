import Foundation

/// Remote frames the bundled web app embeds in Rich documents: the server's custom view
/// shell (ui/src/lib/rich-custom/protocol.ts CUSTOM_FRAME_PATH) and the privacy-enhanced
/// video players (ui/src/lib/rich-video.ts videoEmbedUrl). Every other remote frame stays refused.
public enum RichFramePolicy {
    public static let customFramePath = "/api/v1/deliverables/custom-frame"
    static let videoPlayers: [(host: String, pathPrefix: String)] = [
        ("www.youtube-nocookie.com", "/embed/"),
        ("player.vimeo.com", "/video/"),
    ]

    /// `frame-src` sources for the host document's policy.
    public static func frameSources(profile: ServerProfile) -> String {
        ([profile.origin.absoluteString + customFramePath]
            + videoPlayers.map { "https://\($0.host)\($0.pathPrefix)" }).joined(separator: " ")
    }

    public static func allows(_ url: URL, profile: ServerProfile) -> Bool {
        // Encoded fields: a decoded field is nil for bytes that are not UTF-8, even when present.
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.percentEncodedUser == nil, parts.percentEncodedPassword == nil else { return false }
        if profile.contains(url) {
            return parts.percentEncodedPath == customFramePath
                && parts.percentEncodedQuery == nil && parts.percentEncodedFragment == nil
        }
        guard parts.scheme == "https", parts.port == nil, let host = parts.host else { return false }
        return videoPlayers.contains { host == $0.host && parts.percentEncodedPath.hasPrefix($0.pathPrefix) }
    }
}
