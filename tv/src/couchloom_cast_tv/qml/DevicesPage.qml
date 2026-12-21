pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// Phones: the phones trusted by this TV, whether they are around, and the ways in: pair a phone,
// guest access, and AirPlay for an iPhone without the app. OK on a phone opens its permissions.
BigscreenUI.Page {
    id: page
    objectName: "devicesPage"
    readonly property string screenId: "T21"
    readonly property var devices: cast.snapshot.devices || []
    readonly property real inset: 148 - leftPadding

    background: SectionBackground {}

    TopBar { x: page.inset; y: 37; width: page.availableWidth - page.inset - 64 }

    BigscreenUI.Label {
        x: page.inset
        y: 112
        text: i18n("Phones")
        color: Theme.text
        font.pixelSize: Theme.title
        font.weight: Font.Bold
        font.letterSpacing: -1
        Accessible.role: Accessible.Heading
    }

    RowLayout {
        id: actions
        x: page.inset
        y: 196
        spacing: 22
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
        KeyNavigation.down: phoneList.visible ? phoneList : null
        CastButton {
            objectName: "pairPhone"
            focus: true
            primary: true
            iconName: "list-add-symbolic"
            text: i18n("Pair a phone")
            KeyNavigation.down: phoneList.visible ? phoneList : null
            onClicked: page.Window.window.open("pair")
        }
        CastButton {
            objectName: "guestAccess"
            iconName: Theme.icon("people")
            text: i18n("Guest access")
            KeyNavigation.down: phoneList.visible ? phoneList : null
            onClicked: page.Window.window.open("guest")
        }
        CastButton {
            objectName: "airplayGuideButton"
            iconName: "tv-symbolic"
            text: i18n("iPhone with AirPlay")
            KeyNavigation.down: phoneList.visible ? phoneList : null
            onClicked: page.Window.window.open("airplay")
        }
    }

    BigscreenUI.ListView {
        id: phoneList
        objectName: "phoneList"
        x: page.inset - 8
        y: 280
        width: Math.min(820, page.availableWidth - page.inset - 56)
        height: page.height - y - 30
        visible: page.devices.length > 0
        leftMargin: 8
        rightMargin: 8
        topMargin: 8
        spacing: 4
        model: page.devices
        KeyNavigation.up: actions
        delegate: CastRow {
            id: row
            required property var modelData
            width: ListView.view.width - 16
            height: 76
            objectName: "phone_" + modelData.device_id
            iconName: modelData.platform === "android" ? "smartphone-symbolic" : "internet-services-symbolic"
            text: modelData.device_name || modelData.name || ""
            description: modelData.online ? i18n("%1 · Here now", modelData.name || "")
                                          : i18n("%1 · Last seen %2", modelData.name || "", cast.timeOf(modelData.last_seen))
            value: i18n("Permissions")
            onClicked: page.Window.window.showDevice(modelData.device_id)
        }
    }

    BigscreenUI.PlaceholderMessage {
        objectName: "noPhones"
        x: page.inset
        y: 320
        width: Math.min(640, page.availableWidth - page.inset - 64)
        visible: page.devices.length === 0
        iconName: "smartphone-symbolic"
        text: i18n("No phones yet")
        explanation: i18n("Pair a phone with its code, or let guests in with a browser link.")
    }
}
