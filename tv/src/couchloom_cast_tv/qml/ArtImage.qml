import QtQuick
import org.kde.kirigami as Kirigami

// Artwork from the receiver (or a fixture picture), with rounded corners. While it loads, or
// when there is none, a quiet raised tile with an icon stands in.
Kirigami.ShadowedImage {
    id: art
    property var ref: null
    property string placeholderIcon: "image-x-generic-symbolic"
    source: cast.artRevision >= 0 ? cast.art(ref) : ""
    radius: Theme.cardRadius
    color: Theme.raised
    fillMode: Image.PreserveAspectCrop
    asynchronous: true
    sourceSize.width: Math.max(64, width * 2)
    sourceSize.height: Math.max(64, height * 2)
    Accessible.ignored: true
    Kirigami.Icon {
        anchors.centerIn: parent
        visible: art.status !== Image.Ready
        width: Math.min(48, Math.min(parent.width, parent.height) * 0.4)
        height: width
        source: art.placeholderIcon
        color: Theme.secondary
        isMask: true
        opacity: 0.6
    }
}
