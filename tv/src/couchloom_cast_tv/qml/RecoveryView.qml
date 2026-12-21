pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T20 Playback recovery: a cast couldn't play. The receiver's problem says what went wrong and
// which ways forward exist (find it in Stremio TV, mirror the phone, choose another player, try
// again); the first is the default. Close or Back leaves what was playing as it was.
FocusScope {
    id: view
    objectName: "recoveryView"
    readonly property string screenId: "T20"
    property var recovery: ({})
    property Item surface
    readonly property var problem: recovery.problem || {}
    readonly property var media: recovery.media || {}
    readonly property var choices: (problem.alternatives || ["close"]).filter(a => labels[a] !== undefined)
    readonly property var labels: ({
        find_in_stremio: [i18n("Find in Stremio"), "system-search-symbolic"],
        mirror: [i18n("How to mirror"), "monitor-symbolic"],
        choose_player: [i18n("Choose a player"), "applications-multimedia-symbolic"],
        retry: [i18n("Try again"), "view-refresh-symbolic"],
        close: [i18n("Close"), ""]
    })

    function resetFocus(): void {
        for (let i = 0; i < buttons.children.length; i++) {
            const c = buttons.children[i]
            if (c.objectName.startsWith("choice_")) {
                c.forceActiveFocus()
                return
            }
        }
    }
    function choose(choice: string): void {
        surface.decide("recovery.choose", { recovery_id: recovery.recovery_id, choice: choice })
    }

    BigscreenUI.BackHandler.enabled: true
    BigscreenUI.BackHandler.onActivated: view.choose("close")

    DecisionPanel {
        id: card
        x: 62
        y: parent.height - 58 - height
        width: Math.min(715, parent.width - 124)
        height: column.implicitHeight + 62
    }

    ColumnLayout {
        id: column
        x: card.x + 32
        y: card.y + 31
        width: card.width - 64
        spacing: 0
        InfoLine {
            iconName: view.media.type === "webpage" ? "remove-link-symbolic" : "dialog-warning-symbolic"
            iconColor: Theme.warning
            color: Theme.warning
            pixelSize: 17
            text: view.media.source || (view.media.title || "")
        }
        BigscreenUI.Label {
            objectName: "recoveryTitle"
            Layout.fillWidth: true
            Layout.topMargin: 22
            text: view.problem.message || i18n("This couldn’t play")
            color: Theme.text
            font.pixelSize: 32
            font.weight: Font.Bold
            font.letterSpacing: -0.5
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.rightMargin: 120
            Layout.topMargin: 16
            text: view.problem.detail || ""
            visible: text !== ""
            color: Theme.secondary
            font.pixelSize: 21
            lineHeight: 1.15
            wrapMode: Text.Wrap
        }
        RowLayout {
            id: buttons
            Layout.topMargin: 26
            spacing: 22
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            Repeater {
                model: view.choices
                delegate: CastButton {
                    required property string modelData
                    required property int index
                    objectName: "choice_" + modelData
                    primary: index === 0 && modelData !== "close"
                    flat: modelData === "close"
                    iconName: view.labels[modelData][1]
                    text: view.labels[modelData][0]
                    onClicked: view.choose(modelData)
                }
            }
        }
    }
    Component.onCompleted: Qt.callLater(resetFocus)
}
