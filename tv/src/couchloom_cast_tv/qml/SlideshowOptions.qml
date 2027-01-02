pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T11 Slideshow options in KDE Bigscreen UI's ContextDrawer: photo duration, transition and
// image fit (ComboBoxDelegate), loop and live album (SwitchDelegate). A live album follows the
// album as items arrive, so it is offered only for a whole album and asks first. Each change goes
// to the receiver (photos.options); the switches and values show what the receiver reports.
BigscreenUI.ContextDrawer {
    id: drawer
    objectName: "slideshowOptions"
    property Item opener: null
    readonly property var photos: cast.snapshot.photos || {}
    readonly property var options: photos.options || {}
    readonly property bool wholeAlbum: !!(photos.album || {}).id

    function show(from: Item): void {
        opener = from
        open()
    }
    // The slideshow has ended, and nothing in here has a use any more.
    function leave(next: Item): void {
        opener = next
        liveConfirm.close()
        close()
    }
    function set(key: string, value: var): void {
        const change = {}
        change[key] = value
        cast.send("photos.options", { options: change })
    }
    function indexOf(model: var, value: var): int {
        for (let i = 0; i < model.length; i++)
            if (model[i].value === value)
                return i
        return 0
    }

    openFocusItem: durationRow
    background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
    onAboutToHide: if (opener) opener.forceActiveFocus()

    header: BigscreenUI.ContextDrawerHeader {
        title: i18n("Slideshow options")
        iconSource: "configure-symbolic"
    }

    content: ColumnLayout {
        spacing: 6
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
        onActiveFocusChanged: if (activeFocus) durationRow.forceActiveFocus()
        DrawerKeys { target: drawer }

        CastComboRow {
            id: durationRow
            objectName: "photoDuration"
            Layout.fillWidth: true
            iconName: "chronometer-symbolic"
            text: i18n("Photo duration")
            readonly property var choices: [5, 8, 12, 20, 30].map(s => ({ text: i18n("%1 seconds", s), value: s }))
            model: choices
            textRole: "text"
            valueRole: "value"
            currentIndex: drawer.indexOf(choices, drawer.options.duration || 8)
            onActivated: (index) => drawer.set("duration", choices[index].value)
        }
        CastComboRow {
            objectName: "transition"
            Layout.fillWidth: true
            iconName: "transform-crop-and-resize-symbolic"
            text: i18n("Transition")
            readonly property var choices: [
                { text: i18n("Crossfade"), value: "crossfade" },
                { text: i18n("Slide"), value: "slide" },
                { text: i18n("None"), value: "none" }
            ]
            model: choices
            textRole: "text"
            valueRole: "value"
            currentIndex: drawer.indexOf(choices, drawer.options.transition || "crossfade")
            onActivated: (index) => drawer.set("transition", choices[index].value)
        }
        CastSwitchRow {
            objectName: "loopAlbum"
            Layout.fillWidth: true
            iconName: "media-playlist-repeat-symbolic"
            text: i18n("Loop album")
            checked: !!drawer.options.loop
            onToggled: drawer.set("loop", checked)
        }
        CastComboRow {
            objectName: "imageFit"
            Layout.fillWidth: true
            iconName: "zoom-fit-best-symbolic"
            text: i18n("Image fit")
            readonly property var choices: [
                { text: i18n("Fit to screen"), value: "fit" },
                { text: i18n("Fill screen"), value: "fill" }
            ]
            model: choices
            textRole: "text"
            valueRole: "value"
            currentIndex: drawer.indexOf(choices, drawer.options.fit || "fit")
            onActivated: (index) => drawer.set("fit", choices[index].value)
        }
        CastSwitchRow {
            id: liveRow
            objectName: "liveAlbum"
            Layout.fillWidth: true
            iconName: "network-wireless-hotspot-symbolic"
            text: i18n("Live album")
            description: drawer.wholeAlbum ? i18n("Show new items as they arrive.")
                                           : i18n("Only a whole album can follow new items.")
            enabled: drawer.wholeAlbum
            checked: !!drawer.options.live
            onToggled: {
                if (checked) {
                    // the receiver's state stays the source of truth until confirmed
                    checked = Qt.binding(() => !!drawer.options.live)
                    liveConfirm.ask(liveRow)
                } else {
                    drawer.set("live", false)
                }
            }
        }
        InfoLine {
            Layout.topMargin: 40
            Layout.leftMargin: 12
            iconName: "view-visible-symbolic"
            iconColor: Theme.secondary
            color: Theme.secondary
            pixelSize: Theme.meta
            bold: false
            text: i18n("Display only · Originals stay in Immich")
        }
    }

    ConfirmDialog {
        id: liveConfirm
        objectName: "liveAlbumConfirm"
        title: i18n("Follow this album live?")
        message: i18n("New photos and videos added to “%1” in Immich will show on this TV as they arrive, "
                      + "until the slideshow ends.", (drawer.photos.album || {}).title || "")
        confirmText: i18n("Follow live")
        onConfirmed: drawer.set("live", true)
    }
}
