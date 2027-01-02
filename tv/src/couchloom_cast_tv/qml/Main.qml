pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Window

// What `couchloom-cast` loads. It creates two windows: the app (App.qml, KDE Bigscreen UI) and
// the decision surface (raised by the receiver over other apps). This file uses Qt Quick only,
// so that when App.qml cannot be loaded (KDE Bigscreen UI or Kirigami missing, or built for
// another Qt) the TV says what is missing and how to fix it instead of showing nothing.
QtObject {
    id: entry
    property url appSource: Qt.resolvedUrl("App.qml")
    property QtObject window: null
    property QtObject surfaceWindow: null
    property bool failed: false
    property string missing: ""
    property string reason: ""

    Component.onCompleted: {
        const c = Qt.createComponent(appSource)
        if (c.status === Component.Ready)
            window = c.createObject(entry)
        if (window) {
            surfaceWindow = createSurface()
            if (surfaceWindow)
                window.surfaceWindow = surfaceWindow
            return
        }
        const text = c.status === Component.Error ? c.errorString().trim() : "App.qml could not be created"
        reason = text.split("\n")[0]
        missing = text.indexOf("org.kde.kirigami") >= 0 ? "Kirigami (org.kde.kirigami)"
                                                         : "KDE Bigscreen UI (org.kde.bigscreen.ui)"
        console.error("Couchloom Cast cannot open its window: " + missing + " is missing or does not fit"
                      + " this Qt (" + reason + ")")
        failed = true
        window = message.createObject(entry)
    }

    // The layer-shell surface on Wayland (it can take focus over a full-screen app); a plain
    // window elsewhere and in tests.
    function createSurface() {
        const names = Qt.platform.pluginName === "wayland" ? ["SurfaceWindowLayer.qml", "SurfaceWindow.qml"]
                                                            : ["SurfaceWindow.qml"]
        for (const name of names) {
            const c = Qt.createComponent(Qt.resolvedUrl(name))
            if (c.status === Component.Ready) {
                const w = c.createObject(entry, { appWindow: window })
                if (w)
                    return w
            }
            console.warn("Decision surface: " + name + " not usable: " + c.errorString().split("\n")[0])
        }
        return null
    }

    // Started by the receiver only for a decision (--surface): once nothing is left to decide and
    // the app window was not opened meanwhile, quit, so no hidden app keeps running on the TV. Not at once:
    // the next mirror may take the place of this one, and the receiver starts no app while this one is there.
    readonly property bool surfaceMode: typeof surfaceOnly !== "undefined" && surfaceOnly && !failed
    property bool surfaceSeen: false
    // A mirror in the background (`held`) is not over: it waits here, and comes back from here.
    readonly property bool surfaceShown: !!surfaceWindow && (surfaceWindow.content.shown || surfaceWindow.content.held)
    onSurfaceShownChanged: if (surfaceShown) surfaceSeen = true
    property int leaveAfter: 3000
    readonly property Timer leaving: Timer {
        interval: entry.leaveAfter
        running: entry.surfaceMode && entry.surfaceSeen && !entry.surfaceShown
        onTriggered: if (entry.window && !entry.window.visible) Qt.quit()
    }
    readonly property Timer surfaceGrace: Timer {
        // Nothing to show (already decided elsewhere, or the receiver never answered).
        interval: 20000
        running: entry.surfaceMode && !entry.surfaceSeen
        onTriggered: if (entry.window && !entry.window.visible) Qt.quit()
    }

    readonly property Component message: Component {
        Window {
            objectName: "missingPart"
            title: "Couchloom Cast"
            visibility: Window.FullScreen
            color: "#0C1118"
            Item {
                anchors.fill: parent
                focus: true
                Keys.onPressed: (event) => {
                    if ([Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select, Qt.Key_Escape, Qt.Key_Back].indexOf(event.key) >= 0) {
                        event.accepted = true
                        Qt.quit()
                    }
                }
            }
            Column {
                anchors.centerIn: parent
                width: parent.width * 0.7
                spacing: parent.height * 0.03
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: "Couchloom Cast can’t open"
                    color: "#F5F8FA"
                    font.pixelSize: parent.parent.height * 0.06
                    font.weight: Font.Bold
                }
                Text {
                    objectName: "missingWhat"
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: entry.missing + " is missing or doesn’t fit this version of Qt. Casting keeps"
                          + " working in the background; this screen needs the library to show it."
                    color: "#B4C1CD"
                    font.pixelSize: parent.parent.height * 0.03
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: "Reinstall Couchloom Cast or install KDE Bigscreen UI 0.1 for this Qt. OK or Back closes."
                    color: "#8AF0D3"
                    font.pixelSize: parent.parent.height * 0.028
                }
            }
        }
    }
}
