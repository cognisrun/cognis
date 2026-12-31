import AppKit
import AuthenticationServices
import CompanionContract

/// Runs one sign-in with an identity provider in a system web authentication session.
///
/// The session shares the person's browser sign-ins (no ephemeral session), so somebody already
/// signed in at the provider is not asked again. Only this session receives the `cognis-sso`
/// callback; the scheme is not registered with Launch Services.
@MainActor
final class SingleSignOnSession: NSObject, ASWebAuthenticationPresentationContextProviding {
    private let anchor: NSWindow?
    private var session: ASWebAuthenticationSession?

    private init(anchor: NSWindow?) { self.anchor = anchor }

    static func run(_ request: SingleSignOnRequest, profile: ServerProfile,
                    anchor: NSWindow?) async -> SingleSignOnRequest.Outcome {
        guard let url = request.startURL(profile: profile) else { return .failed }
        let runner = SingleSignOnSession(anchor: anchor)
        return await withCheckedContinuation { continuation in
            let session = ASWebAuthenticationSession(
                url: url, callback: .customScheme(SingleSignOnRequest.callbackScheme)
            ) { callback, error in
                let outcome: SingleSignOnRequest.Outcome
                if let error = error as? ASWebAuthenticationSessionError, error.code == .canceledLogin {
                    outcome = .cancelled
                } else {
                    outcome = SingleSignOnRequest.outcome(of: callback)
                }
                Task { @MainActor in
                    runner.session = nil
                    continuation.resume(returning: outcome)
                }
            }
            session.presentationContextProvider = runner
            session.prefersEphemeralWebBrowserSession = false
            runner.session = session
            if !session.start() {
                runner.session = nil
                continuation.resume(returning: .failed)
            }
        }
    }

    nonisolated func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        MainActor.assumeIsolated { anchor ?? NSApp.keyWindow ?? NSWindow() }
    }
}
