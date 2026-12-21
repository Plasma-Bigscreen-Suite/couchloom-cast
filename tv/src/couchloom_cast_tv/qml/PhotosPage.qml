pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T09 Immich gallery: the album (or selection) a phone sent, in its original order, in KDE
// Bigscreen UI's MediaGrid. Focus starts on the item the phone asked for; videos show their
// length; OK opens that item in the slideshow. The TV only displays: nothing is written to
// Immich, and the footer says so in the options.
BigscreenUI.Page {
    id: page
    objectName: "photosPage"
    readonly property string screenId: "T09"
    readonly property var photos: cast.snapshot.photos || null
    readonly property var items: photos ? photos.items || [] : []
    readonly property var album: photos ? photos.album || {} : {}
    readonly property real inset: 148 - leftPadding
    readonly property var focused: grid.currentIndex >= 0 && grid.currentIndex < items.length ? items[grid.currentIndex] : null

    background: SectionBackground {}

    onActiveFocusChanged: if (activeFocus && items.length === 0 && emptyMessage.visible) emptyMessage.forceActiveFocus()

    TopBar { x: page.inset; y: 37; width: page.availableWidth - page.inset - 64 }

    ColumnLayout {
        x: page.inset
        y: 108
        width: 560
        spacing: 2
        visible: page.items.length > 0
        InfoLine {
            iconName: "folder-pictures-symbolic"
            pixelSize: 18
            text: page.album.count ? i18n("Immich · %1 items", page.album.count)
                                   : i18n("Immich · %1 items", page.items.length)
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: page.album.title || i18n("Shared photos")
            color: Theme.text
            font.pixelSize: Theme.title
            font.weight: Font.Bold
            font.letterSpacing: -1
            elide: Text.ElideRight
            Accessible.role: Accessible.Heading
        }
    }

    RowLayout {
        anchors.right: parent.right
        anchors.rightMargin: 82
        y: 138
        spacing: 18
        visible: page.items.length > 0
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
        KeyNavigation.down: grid
        CastButton {
            id: slideshowButton
            objectName: "slideshowButton"
            iconName: "media-playback-start-symbolic"
            text: i18n("Slideshow")
            KeyNavigation.down: grid
            onClicked: {
                cast.send("photos.goto", { index: Math.max(0, grid.currentIndex) })
                cast.send("photos.play", {})
                page.Window.window.open("slideshow")
            }
        }
        CastButton {
            id: optionsButton
            objectName: "optionsButton"
            iconName: "configure-symbolic"
            text: i18n("Options")
            KeyNavigation.down: grid
            onClicked: options.show(optionsButton)
        }
    }

    BigscreenUI.MediaGrid {
        id: grid
        objectName: "photoGrid"
        x: page.inset - 12
        y: 222
        width: 5 * 214 + 24
        height: page.height - y - 46
        leftMargin: 12
        rightMargin: 12
        topMargin: 12
        bottomMargin: 12
        minimumCardWidth: 197
        columnSpacing: 17
        rowSpacing: 19
        artworkAspectRatio: 1
        labelHeight: 0
        focus: true
        model: page.items
        currentIndex: page.photos ? Math.min(page.photos.index || 0, page.items.length - 1) : 0
        KeyNavigation.up: slideshowButton
        delegate: BigscreenUI.MediaCard {
            id: card
            required property var modelData
            required property int index
            objectName: "photo" + index
            artworkWidth: grid.cardWidth
            artworkHeight: grid.artworkHeight
            source: cast.artRevision >= 0 ? cast.art(modelData.thumb) : ""
            placeholderIconName: modelData.kind === "video" ? "video-x-generic-symbolic" : "image-x-generic-symbolic"
            Accessible.name: (modelData.kind === "video" ? i18n("Video, %1", cast.durationText(modelData.duration))
                                                         : i18n("Photo"))
                             + (modelData.location ? ", " + modelData.location : "")
                             + ", " + i18n("%1 of %2", index + 1, page.items.length)
            onClicked: {
                cast.send("photos.goto", { index: index })
                page.Window.window.open("slideshow")
            }

            Rectangle {
                visible: card.modelData.kind === "video"
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.margins: 11
                width: videoRow.implicitWidth + 22
                height: 30
                radius: 9
                color: Qt.rgba(0.047, 0.067, 0.094, 0.82)
                RowLayout {
                    id: videoRow
                    anchors.centerIn: parent
                    spacing: 8
                    Kirigami.Icon {
                        source: "media-playback-start-symbolic"
                        implicitWidth: 14; implicitHeight: 14
                        color: Theme.text; isMask: true
                    }
                    BigscreenUI.Label {
                        text: cast.durationText(card.modelData.duration)
                        color: Theme.text
                        font.pixelSize: 15
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }
            }
        }
    }

    InfoLine {
        objectName: "photoWhere"
        x: page.inset + 2
        y: page.height - 46
        visible: !!page.focused
        iconName: "mark-location-symbolic"
        iconColor: Theme.secondary
        color: Theme.secondary
        pixelSize: Theme.body
        bold: false
        text: page.focused ? [page.focused.location, i18n("%1 of %2", grid.currentIndex + 1, page.items.length)]
                             .filter(x => !!x).join("  ·  ") : ""
    }

    BigscreenUI.PlaceholderMessage {
        id: emptyMessage
        objectName: "photosEmpty"
        anchors.centerIn: parent
        width: Math.min(640, page.availableWidth - 80)
        visible: page.items.length === 0
        iconName: "folder-pictures-symbolic"
        text: i18n("No photos on screen")
        explanation: i18n("Share an album or a few photos from Immich on a phone with Couchloom Cast. "
                          + "They show here; nothing is copied to the TV or changed in Immich.")
        helpfulAction: Kirigami.Action {
            text: i18n("Pair a phone")
            icon.name: "smartphone-symbolic"
            onTriggered: page.Window.window.open("pair")
        }
    }

    SlideshowOptions { id: options }
}
