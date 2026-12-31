import XCTest
import CompanionContract
import RecordingCore
@testable import CognisCompanion

/// Scripted controller responses for the native sign-in and key exchange.
private final class ScriptedTransport: RecordingTransport, @unchecked Sendable {
    var responses: [String: (Int, [String: Any])] = [:]
    var received: [(path: String, headers: [String: String], body: [String: Any])] = []

    func send(_ method: String, url: URL, headers: [String: String], body: Data?) async throws -> HTTPResult {
        let object = body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        received.append((url.path, headers, object))
        let (status, response) = responses[url.path] ?? (404, [:])
        return HTTPResult(status: status, body: try JSONSerialization.data(withJSONObject: response))
    }
}

private final class Credentials: UploaderCredentialStore, @unchecked Sendable {
    var saved: [RecordingScope: UploaderCredential] = [:]
    func credential(for scope: RecordingScope) throws -> UploaderCredential? { saved[scope] }
    func save(_ credential: UploaderCredential, for scope: RecordingScope) throws { saved[scope] = credential }
    func remove(for scope: RecordingScope) throws { saved[scope] = nil }
}

@MainActor
final class UploaderSignInTests: XCTestCase {
    private let scope = RecordingScope(serverOrigin: "https://cognis.example", account: "filip@example.com")
    private let device = "6F1C2D3E-0000-4000-8000-00000000A001"

    func testPasswordAndCodeExchangeTheNativeSessionForADeviceKey() async throws {
        let transport = ScriptedTransport()
        transport.responses["/api/auth/login"] = (200, ["status": "mfa_required", "challenge_token": "challenge-123456789012345"])
        transport.responses["/api/auth/mfa/verify"] = (200, [
            "status": "authenticated", "user": ["email": "Filip@example.com"], "token": "access-jwt",
            "refresh_token": "refresh-abcdefghijklmnop", "expires_in": 900,
        ])
        transport.responses["/api/v1/recordings/uploader-credentials"] = (201, ["key_id": "key1", "name": "x", "api_key": "cognis_secret"])
        let credentials = Credentials()
        let flow = UploaderSignIn(scope: scope, transport: transport, credentials: credentials, deviceID: device)

        let step = try await flow.login(password: "hunter2")
        XCTAssertEqual(step, .code(challenge: "challenge-123456789012345"))
        let verified = try await flow.verify(code: "123456", challenge: "challenge-123456789012345")
        XCTAssertEqual(verified, .done)

        XCTAssertEqual(transport.received[0].body["mode"] as? String, "native")
        XCTAssertEqual(transport.received[0].body["email"] as? String, "filip@example.com")
        let exchange = transport.received[2]
        XCTAssertEqual(exchange.headers["Authorization"], "Bearer access-jwt")
        XCTAssertEqual(exchange.body["refresh_token"] as? String, "refresh-abcdefghijklmnop")
        XCTAssertEqual(exchange.body["device_id"] as? String, device)
        XCTAssertEqual(credentials.saved[scope], UploaderCredential(keyID: "key1", apiKey: "cognis_secret"))
    }

    func testSingleSignOnExchangesTheResultWithItsSecretForADeviceKey() async throws {
        let transport = ScriptedTransport()
        transport.responses["/api/auth/methods"] = (200, ["sso": [
            ["id": "company", "name": "Company ID", "type": "oidc"],
            ["id": "Bad ID", "name": "Dropped", "type": "oidc"],
        ]])
        transport.responses["/api/auth/sso/finish"] = (200, [
            "status": "authenticated", "user": ["email": "filip@example.com"], "token": "access-jwt",
            "refresh_token": "refresh-abcdefghijklmnop", "expires_in": 900,
        ])
        transport.responses["/api/v1/recordings/uploader-credentials"] = (201, ["key_id": "key2", "name": "x", "api_key": "cognis_sso"])
        let credentials = Credentials()
        var asked: (SingleSignOnRequest, ServerProfile)?
        let flow = UploaderSignIn(scope: scope, transport: transport, credentials: credentials, deviceID: device) { request, profile in
            asked = (request, profile)
            return .result("sealed-result")
        }

        let providers = await flow.providers()
        XCTAssertEqual(providers, [SignInProvider(id: "company", name: "Company ID")])
        let step = try await flow.signIn(provider: "company")

        XCTAssertEqual(step, .done)
        let (request, profile) = try XCTUnwrap(asked)
        XCTAssertEqual(request.provider, "company")
        XCTAssertEqual(profile.origin.absoluteString, "https://cognis.example")
        let finish = try XCTUnwrap(transport.received.first { $0.path == "/api/auth/sso/finish" })
        XCTAssertEqual(finish.body["result"] as? String, "sealed-result")
        XCTAssertEqual(finish.body["mode"] as? String, "native")
        // Only the secret whose challenge started the session opens the result.
        let secret = try XCTUnwrap(finish.body["secret"] as? String)
        XCTAssertEqual(SingleSignOnRequest.challenge(of: secret), request.challenge)
        XCTAssertEqual(credentials.saved[scope], UploaderCredential(keyID: "key2", apiKey: "cognis_sso"))
    }

    func testACancelledSingleSignOnSendsNothing() async throws {
        let transport = ScriptedTransport()
        let flow = UploaderSignIn(scope: scope, transport: transport, credentials: Credentials(), deviceID: device) { _, _ in .cancelled }
        do {
            _ = try await flow.signIn(provider: "company")
            XCTFail("expected the cancellation")
        } catch {
            XCTAssertEqual("\(error)", "You cancelled the sign-in.")
        }
        XCTAssertTrue(transport.received.isEmpty)
    }

    func testAnotherAccountIsRefusedBeforeAnyKeyIsMinted() async throws {
        let transport = ScriptedTransport()
        transport.responses["/api/auth/login"] = (200, [
            "status": "authenticated", "user": ["email": "eva@example.com"], "token": "t", "refresh_token": "r", "expires_in": 900,
        ])
        let credentials = Credentials()
        let flow = UploaderSignIn(scope: scope, transport: transport, credentials: credentials, deviceID: device)
        do {
            _ = try await flow.login(password: "x")
            XCTFail("expected a refusal")
        } catch {}
        XCTAssertEqual(transport.received.map(\.path), ["/api/auth/login"])
        XCTAssertTrue(credentials.saved.isEmpty)
    }
}
