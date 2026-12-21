import XCTest
import CoreGraphics
@testable import CompanionContract

final class PanelPolicyTests: XCTestCase {
    func testRecoveryOnADifferentWorkArea() {
        let panel = CGRect(x: -520, y: 30, width: 450, height: 640)
        let removedDisplay = CGRect(x: 0, y: 40, width: 800, height: 500)
        let restored = confinedFrame(panel, to: removedDisplay)
        XCTAssertTrue(removedDisplay.contains(restored))
        XCTAssertEqual(restored.height, 500)
    }

    func testOwnedInteractionsNeverDismiss() {
        XCTAssertTrue(shouldDismissPanel(outside: true, ownedInteraction: false))
        XCTAssertFalse(shouldDismissPanel(outside: false, ownedInteraction: false))
        XCTAssertFalse(shouldDismissPanel(outside: true, ownedInteraction: true))
        XCTAssertFalse(shouldDismissPanel(outside: false, ownedInteraction: true))
    }
}
