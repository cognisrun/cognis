import Foundation
import CoreGraphics

/// Pure geometry and dismissal policy shared by the native windows and regression tests.
public func confinedFrame(_ frame: CGRect, to visible: CGRect) -> CGRect {
    let width = min(frame.width, visible.width), height = min(frame.height, visible.height)
    return CGRect(x: min(max(frame.minX, visible.minX), visible.maxX - width),
                  y: min(max(frame.minY, visible.minY), visible.maxY - height),
                  width: width, height: height)
}

public func shouldDismissPanel(outside: Bool, ownedInteraction: Bool) -> Bool {
    outside && !ownedInteraction
}
