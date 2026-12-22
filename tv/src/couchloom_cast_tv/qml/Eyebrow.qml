import QtQuick
import org.kde.bigscreen.ui as BigscreenUI

// The small mint line above a title ("CONNECT A DEVICE").
BigscreenUI.Label {
    property bool caps: true
    color: Theme.mint
    font.pixelSize: caps ? 13 : Theme.meta
    font.weight: Font.Bold
    font.capitalization: caps ? Font.AllUppercase : Font.MixedCase
    font.letterSpacing: caps ? 1.6 : 0
}
