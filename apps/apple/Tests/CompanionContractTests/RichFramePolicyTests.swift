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
}
