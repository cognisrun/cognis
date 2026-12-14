import XCTest
import CompanionContract

final class RichFramePolicyTests: XCTestCase {
    func testOnlyTheCustomViewShellAndVideoPlayers() throws {
        let profile = try ServerProfile("https://cognis.test:8443")
        for value in [
            "https://cognis.test:8443/api/v1/deliverables/custom-frame",
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0&start=42",
            "https://player.vimeo.com/video/76979871?dnt=1#t=5s",
        ] {
            XCTAssertTrue(RichFramePolicy.allows(URL(string: value)!, profile: profile), value)
        }
        for value in [
            "https://cognis.test:8443/api/v1/deliverables/custom-frame?x=1",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame?%FF",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame#%FF",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame?",
            "https://%FF@cognis.test:8443/api/v1/deliverables/custom-frame",
            "https://%FF@www.youtube-nocookie.com/embed/x",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame/x",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame%2F",
            "https://cognis.test:8443/api/v1/artifacts/art_x/view",
            "https://cognis.test/api/v1/deliverables/custom-frame",
            "https://evil.test/api/v1/deliverables/custom-frame",
            "https://user@cognis.test:8443/api/v1/deliverables/custom-frame",
            "http://www.youtube-nocookie.com/embed/x", "https://www.youtube-nocookie.com:444/embed/x",
            "https://www.youtube-nocookie.com/watch?v=x", "https://www.youtube.com/embed/x",
            "https://player.vimeo.com.evil.test/video/1", "https://vimeo.com/video/1",
            "https://user@player.vimeo.com/video/1", "about:srcdoc", "data:text/html,x",
        ] {
            XCTAssertFalse(RichFramePolicy.allows(URL(string: value)!, profile: profile), value)
        }
        XCTAssertEqual(
            RichFramePolicy.frameSources(profile: profile),
            "https://cognis.test:8443/api/v1/deliverables/custom-frame "
                + "https://www.youtube-nocookie.com/embed/ https://player.vimeo.com/video/")
    }

    func testOnlyTheShellAndPlayersCreateLocalChildFrames() throws {
        let profile = try ServerProfile("https://cognis.test:8443")
        let shell = URL(string: "https://cognis.test:8443/api/v1/deliverables/custom-frame")!
        let srcdoc = URL(string: "about:srcdoc")!, blank = URL(string: "about:blank")!
        for source in [
            shell.absoluteString,
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0&enablejsapi=1",
            "https://player.vimeo.com/video/76979871?dnt=1",
        ] {
            for target in [srcdoc, blank] {
                XCTAssertTrue(RichFramePolicy.allowsLocalChildFrame(target, source: URL(string: source), profile: profile),
                              "\(source) -> \(target)")
            }
        }
        // The custom view document is the shell's srcdoc child; neither it nor any frame below it,
        // nor the app itself or another remote frame, creates one.
        for source in [
            "about:srcdoc", "about:blank", "https://cognis.test:8443/", "https://cognis.test:8443/chat/conv_1",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame?x=1",
            "https://cognis.test:8443/api/v1/deliverables/custom-frame/x", "https://frames.example.invalid/page",
            "https://evil.test/api/v1/deliverables/custom-frame", "blob:https://cognis.test:8443/7f0e", "data:text/html,x",
        ] {
            for target in [srcdoc, blank] {
                XCTAssertFalse(RichFramePolicy.allowsLocalChildFrame(target, source: URL(string: source), profile: profile),
                               "\(source) -> \(target)")
            }
        }
        XCTAssertFalse(RichFramePolicy.allowsLocalChildFrame(srcdoc, source: nil, profile: profile))
        // Only the two local documents; a remote frame needs `allows` from the app itself.
        for target in [
            "about:blank#x", "about:srcdoc?x", "about:blank/", "javascript:alert(1)", "data:text/html,x",
            "blob:https://cognis.test:8443/7f0e", shell.absoluteString, "https://player.vimeo.com/video/1",
        ] {
            XCTAssertFalse(RichFramePolicy.allowsLocalChildFrame(URL(string: target)!, source: shell, profile: profile), target)
        }
    }

    func testAServerOnAPlayerOriginLoadsWhatItsFrameSourcesAllow() throws {
        for (origin, player) in [
            ("https://player.vimeo.com", "https://player.vimeo.com/video/76979871?dnt=1"),
            ("https://www.youtube-nocookie.com", "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0"),
        ] {
            let profile = try ServerProfile(origin)
            let sources = RichFramePolicy.frameSources(profile: profile).split(separator: " ")
            XCTAssertTrue(sources.contains { player.hasPrefix($0) }, player)
            XCTAssertTrue(RichFramePolicy.allows(URL(string: player)!, profile: profile), player)
            XCTAssertTrue(RichFramePolicy.allows(URL(string: origin + RichFramePolicy.customFramePath)!, profile: profile))
            XCTAssertTrue(RichFramePolicy.allowsLocalChildFrame(URL(string: "about:blank")!, source: URL(string: player),
                                                                profile: profile))
            for refused in [origin + "/", origin + "/api/v1/artifacts/art_x/view", origin + "/video", origin + "/embed"] {
                XCTAssertFalse(sources.contains { refused.hasPrefix($0) }, refused)
                XCTAssertFalse(RichFramePolicy.allows(URL(string: refused)!, profile: profile), refused)
            }
        }
    }
}
