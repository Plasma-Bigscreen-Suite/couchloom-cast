pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T08 Movie matches: a link named a film that matches more than one title. The candidates are
// KDE Bigscreen UI MediaCards; focus starts on the most recent one, OK opens its details in the
// player (match.choose), Cancel or Back gives up (match.cancel).
FocusScope {
    id: view
    objectName: "matchView"
    readonly property string screenId: "T08"
    property var match: ({})
    property Item surface
    readonly property var candidates: match.candidates || []
    readonly property string playerName: (match.player || {}).name || i18n("the player")

    // the newest candidate: most people casting a title mean the recent one
    readonly property int preferred: {
        let best = 0
        for (let i = 1; i < candidates.length; i++)
            if ((candidates[i].year || 0) > (candidates[best].year || 0))
                best = i
        return best
    }

    function resetFocus(): void {
        if (candidates.length > 0) {
            cards.currentIndex = preferred
            cards.forceActiveFocus()
        } else {
            cancelButton.forceActiveFocus()
        }
    }
    function cancel(): void { surface.decide("match.cancel", { command_id: match.command_id }) }

    Component.onCompleted: resetFocus()
    BigscreenUI.BackHandler.enabled: true
    BigscreenUI.BackHandler.onActivated: view.cancel()

    SetupBackground { anchors.fill: parent }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 77
        y: 240
        width: 470
        spacing: 0
        Eyebrow { text: view.playerName }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 26
            text: view.match.kind === "series" ? i18n("Which show?") : i18n("Which movie?")
            color: Theme.text
            font.pixelSize: Theme.title
            font.weight: Font.Bold
            font.letterSpacing: -1
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 28
            text: (view.match.reason ? view.match.reason + " " : "")
                  + i18n("Pick one to open its details in %1.", view.playerName)
            color: Theme.secondary
            font.pixelSize: 21
            lineHeight: 1.2
            wrapMode: Text.Wrap
        }
        CastButton {
            id: cancelButton
            objectName: "cancelButton"
            Layout.topMargin: 64
            iconName: "window-close-symbolic"
            text: i18n("Cancel")
            KeyNavigation.right: cards
            onClicked: view.cancel()
        }
    }

    BigscreenUI.ListView {
        id: cards
        objectName: "matchCards"
        x: 600
        y: 147
        width: parent.width - x - 20
        height: 560
        clip: false
        orientation: ListView.Horizontal
        spacing: 40
        leftMargin: 32
        rightMargin: 32
        topMargin: 0
        interactive: false
        model: view.candidates
        KeyNavigation.left: cancelButton
        delegate: BigscreenUI.MediaCard {
            id: card
            required property var modelData
            required property int index
            objectName: "matchCard" + index
            artworkWidth: 264
            artworkHeight: 396
            source: cast.artRevision >= 0 ? cast.art((modelData.media || {}).artwork) : ""
            placeholderIconName: "video-x-generic-symbolic"
            text: (modelData.media || {}).title || ""
            subtitle: [modelData.year, modelData.genre].filter(x => !!x).join(" · ")
            Accessible.name: i18n("%1, %2. Open in %3", text, subtitle, view.playerName)
            onClicked: view.surface.decide("match.choose", { command_id: view.match.command_id,
                                                              candidate: modelData.index })
        }
    }
}
