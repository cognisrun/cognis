import XCTest
@testable import CompanionContract

final class SingleSignOnTests: XCTestCase {
    let generation = "8D6FEAFB-2AAC-4B41-AC82-42B2314563BB"
    let challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

    func testTheChallengeIsTheS256OfTheSecret() {
        // RFC 7636, appendix B.
        XCTAssertEqual(SingleSignOnRequest.challenge(of: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"), challenge)
        let made = SingleSignOnRequest.make(provider: "company")
        XCTAssertNotNil(made)
        if let made { XCTAssertEqual(made.request.challenge, SingleSignOnRequest.challenge(of: made.secret)) }
        XCTAssertNotEqual(SingleSignOnRequest.make(provider: "company")?.secret, made?.secret)
    }

    func testTheWebPageAsksOnlyForAProviderAndAChallenge() throws {
        func message(_ payload: [String: Any]) -> [String: Any] {
            ["version": 1, "generation": generation, "type": "sign-in", "payload": payload]
        }
        guard case .signIn(let request) = try BridgeMessage.decode(
            message(["provider": "company", "challenge": challenge]), generation: generation, trustedMainFrame: true)
        else { return XCTFail("Expected typed sign-in") }
        XCTAssertEqual(request.provider, "company")
        XCTAssertEqual(request.challenge, challenge)
        for payload: [String: Any] in [
            [:], ["provider": "company"], ["provider": "Company", "challenge": challenge],
            ["provider": "../admin", "challenge": challenge], ["provider": "company", "challenge": "short"],
            ["provider": "company", "challenge": challenge + "\n"],
            ["provider": "company", "challenge": challenge, "url": "https://evil.example.com"],
        ] {
            XCTAssertThrowsError(try BridgeMessage.decode(message(payload), generation: generation, trustedMainFrame: true), "\(payload)")
        }
        XCTAssertThrowsError(try BridgeMessage.decode(message(["provider": "company", "challenge": challenge]),
                                                       generation: generation, trustedMainFrame: false))
    }

    func testTheSessionOpensOnlyTheServersOwnStartAddress() throws {
        let request = try XCTUnwrap(SingleSignOnRequest(provider: "company", challenge: challenge))
        XCTAssertEqual(request.startURL(profile: try ServerProfile("https://cognis.example.com"))?.absoluteString,
                       "https://cognis.example.com/api/auth/sso/company/start?client=native&handoff=\(challenge)")
        XCTAssertEqual(request.startURL(profile: try ServerProfile("http://127.0.0.1:18761"))?.absoluteString,
                       "http://127.0.0.1:18761/api/auth/sso/company/start?client=native&handoff=\(challenge)")
    }

    func testOnlyTheServersAnswerEndsTheSessionWithAResult() {
        func outcome(_ text: String) -> SingleSignOnRequest.Outcome {
            SingleSignOnRequest.outcome(of: URL(string: text))
        }
        XCTAssertEqual(outcome("cognis-sso://done?result=abc-DEF_123"), .result("abc-DEF_123"))
        XCTAssertEqual(outcome("cognis-sso://done?error=cancelled"), .cancelled)
        XCTAssertEqual(outcome("cognis-sso://done?error=failed"), .failed)
        for text in ["cognis-sso://done", "cognis-sso://done?result=", "cognis-sso://other?result=abc",
                     "cognis://done?result=abc", "https://evil.example.com/done?result=abc",
                     "cognis-sso://done?result=abc&result=def", "cognis-sso://done?result=a%20b"] {
            XCTAssertEqual(outcome(text), .failed, text)
        }
        XCTAssertEqual(SingleSignOnRequest.outcome(of: nil), .failed)
    }
}
