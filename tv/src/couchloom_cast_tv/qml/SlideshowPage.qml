pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T10 Slideshow: the photo on screen (fitted or filled, as the options say) with a compact
// control bar: album and position, previous, play/pause (focused), next and Options (T11).
// While it plays the bar hides after a few seconds without a key, and while it is paused the bar
// stays; any key brings it back without acting, and Left/Right then move through the album. The receiver keeps the index and the clock.
BigscreenUI.Page {
    id: page
    objectName: "slideshowPage"
    readonly property string screenName: "slideshow"
    readonly property string screenId: "T10"
    readonly property var photos: cast.snapshot.photos || {}
    readonly property var items: photos.items || []
    readonly property int index: Math.max(0, Math.min(photos.index || 0, items.length - 1))
    readonly property var item: items.length > 0 ? items[index] : null
    readonly property var options: photos.options || {}
    readonly property bool playing: !!photos.playing
    property bool barShown: true

    padding: 0
    background: Rectangle { color: "#05080C" }

    function openOptions(): void { options.show(playButton) }
    function showBar(): void {
        barShown = true
        keepBar()
    }
    // The bar is in use, so its time starts again. Only a clock that runs: restart() would start one while paused.
    function keepBar(): void { if (hideTimer.running) hideTimer.restart() }
    readonly property Item focusItem: Window.activeFocusItem
    onFocusItemChanged: keepBar()

    // Two layers so a new photo can crossfade over the last one (no motion when reduced). The one at the back
    // takes the next picture when it has faded out, and comes to the front when the picture is there. Until
    // then the last photo stays: a slow one comes late, and one that cannot be had is passed over, as the
    // receiver goes on to the one after it at its time.
    property bool flip: false
    readonly property var wanted: item ? (item.image || item.thumb || null) : null
    readonly property ArtImage front: flip ? photoB : photoA
    readonly property ArtImage back: flip ? photoA : photoB
    property bool begun: false
    onWantedChanged: Qt.callLater(page.follow)     // the album and the place in it change one after the other
    function follow(): void {
        if (!begun || front.ref === wanted)
            return
        if (back.ref !== wanted) {
            if (back.opacity > 0)
                return
            back.ref = wanted
        }
        if (wanted === null || back.status === Image.Ready)
            flip = !flip
    }
    Component.onCompleted: {
        photoA.ref = wanted
        begun = true
        if (ended)
            empty.focus = true
    }

    // Without a photo only Back is there, so it has the keys. With photos again it is as at the start.
    readonly property bool ended: !item
    onEndedChanged: {
        if (!begun)
            return
        if (ended) {
            options.leave(empty)
            empty.focus = true
        } else {
            playButton.focus = true
            showBar()
        }
    }

    ArtImage {
        id: photoA
        objectName: "slidePhoto"
        anchors.fill: parent
        radius: 0
        color: "transparent"
        placeholderIcon: page.item ? "image-x-generic-symbolic" : ""     // the end has a picture of its own
        onStatusChanged: Qt.callLater(page.follow)
        onOpacityChanged: if (opacity === 0) Qt.callLater(page.follow)
        fillMode: page.options.fit === "fill" ? Image.PreserveAspectCrop : Image.PreserveAspectFit
        opacity: page.flip ? 0 : 1
        Behavior on opacity { enabled: page.options.transition === "crossfade"; NumberAnimation { duration: Theme.reducedMotion ? 0 : 600 } }
    }
    ArtImage {
        id: photoB
        anchors.fill: parent
        radius: 0
        color: "transparent"
        objectName: "slidePhotoOver"
        placeholderIcon: ""
        onStatusChanged: Qt.callLater(page.follow)
        onOpacityChanged: if (opacity === 0) Qt.callLater(page.follow)
        fillMode: photoA.fillMode
        opacity: page.flip ? 1 : 0
        Behavior on opacity { enabled: page.options.transition === "crossfade"; NumberAnimation { duration: Theme.reducedMotion ? 0 : 600 } }
    }

    BigscreenUI.PlaceholderMessage {
        id: empty
        objectName: "slideshowEmpty"
        anchors.centerIn: parent
        width: parent.width * 0.5
        visible: page.ended
        iconName: "folder-pictures-symbolic"
        text: i18n("The slideshow has ended")
        explanation: i18n("Share photos from Immich on a phone to show them here.")
        helpfulAction: Kirigami.Action {
            text: i18n("Back")
            icon.name: "go-previous-symbolic"
            onTriggered: page.Window.window.closeTop()
        }
    }

    Timer {
        id: hideTimer
        interval: 6000
        running: page.barShown && page.playing && !options.opened && page.activeFocus
        onTriggered: {
            page.barShown = false
            wake.forceActiveFocus()
        }
    }

    // While the bar is hidden: a key shows it; Left/Right move through the album.
    Item {
        id: wake
        objectName: "slideshowWake"
        Keys.onPressed: (event) => {
            if (event.key === Qt.Key_Escape || event.key === Qt.Key_Back) {
                event.accepted = false
                return
            }
            if (event.key === Qt.Key_Left)
                cast.send(LayoutMirroring.enabled ? "photos.next" : "photos.previous", {})
            else if (event.key === Qt.Key_Right)
                cast.send(LayoutMirroring.enabled ? "photos.previous" : "photos.next", {})
            page.showBar()
            playButton.forceActiveFocus()
            event.accepted = true
        }
    }

    Rectangle {
        id: bar
        objectName: "slideshowBar"
        visible: !page.ended
        // a key that moves nothing, such as Left on the first button, is a use of the bar too
        Keys.onPressed: (event) => { event.accepted = false; page.keepBar() }
        opacity: page.barShown ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.quick } }
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 42
        width: Math.min(820, parent.width - 80)
        height: 98
        radius: 22
        color: Theme.palette ? Qt.rgba(0.11, 0.15, 0.19, 0.9) : Theme.raised
        border.width: 1
        border.color: Theme.alpha(Theme.text, 0.1)

        ColumnLayout {
            anchors.left: parent.left
            anchors.leftMargin: 31
            anchors.verticalCenter: parent.verticalCenter
            width: 240
            spacing: 4
            BigscreenUI.Label {
                Layout.fillWidth: true
                text: (page.photos.album || {}).title || i18n("Photos")
                color: Theme.text
                font.pixelSize: 21
                font.weight: Font.Bold
                elide: Text.ElideRight
            }
            BigscreenUI.Label {
                Layout.fillWidth: true
                text: [i18n("%1 of %2", page.index + 1, page.items.length),
                       page.item && page.item.kind === "video" ? i18n("Video %1", cast.durationText(page.item.duration)) : "",
                       page.options.live ? i18n("Live") : "",
                       "Immich"].filter(x => !!x).join("  ·  ")
                color: Theme.secondary
                font.pixelSize: 17
                elide: Text.ElideRight
            }
        }

        RowLayout {
            id: transport
            anchors.centerIn: parent
            anchors.horizontalCenterOffset: 0
            spacing: 34
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastRoundButton {
                objectName: "previousPhoto"
                iconName: LayoutMirroring.enabled ? "go-next-symbolic" : "go-previous-symbolic"
                flat: true
                enabled: page.index > 0 || !!page.options.loop
                onEnabledChanged: if (!enabled && focus) playButton.forceActiveFocus()     // the end of the album
                Accessible.name: i18n("Previous photo")
                onClicked: { cast.send("photos.previous", {}); page.showBar() }
            }
            CastRoundButton {
                id: playButton
                objectName: "playPausePhotos"
                focus: true
                primary: true
                size: 64
                iconName: page.playing ? "media-playback-pause-symbolic" : "media-playback-start-symbolic"
                Accessible.name: page.playing ? i18n("Pause slideshow") : i18n("Play slideshow")
                onClicked: { cast.send(page.playing ? "photos.pause" : "photos.play", {}); page.showBar() }
            }
            CastRoundButton {
                id: nextButton
                objectName: "nextPhoto"
                iconName: LayoutMirroring.enabled ? "go-previous-symbolic" : "go-next-symbolic"
                flat: true
                enabled: page.index < page.items.length - 1 || !!page.options.loop
                onEnabledChanged: if (!enabled && focus) playButton.forceActiveFocus()     // the end of the album
                Accessible.name: i18n("Next photo")
                onClicked: { cast.send("photos.next", {}); page.showBar() }
                // each of these sets the other way too, so Play has to be named before Options
                KeyNavigation.left: playButton
                KeyNavigation.right: optionsButton
            }
        }

        Rectangle {
            anchors.right: optionsButton.left
            anchors.rightMargin: 28
            anchors.verticalCenter: parent.verticalCenter
            width: 1
            height: 46
            color: Theme.alpha(Theme.text, 0.14)
        }

        CastButton {
            id: optionsButton
            objectName: "slideshowOptionsButton"
            anchors.right: parent.right
            anchors.rightMargin: 28
            anchors.verticalCenter: parent.verticalCenter
            flat: true
            iconName: "configure-symbolic"
            text: i18n("Options")
            KeyNavigation.left: nextButton
            onClicked: page.openOptions()
        }
    }

    SlideshowOptions {
        id: options
        onClosed: if (page.ended) empty.focus = true     // it gave the keys back to where it had them from
    }
}
