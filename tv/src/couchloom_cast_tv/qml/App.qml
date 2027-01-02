pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Templates as T
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// The Couchloom Cast window: KDE Bigscreen UI's ApplicationWindow with the compact Sidebar rail
// (Home, Queue, Photos, Phones, Settings) and its page stack for full-screen views. The window
// holds no state: everything comes from `cast` (the receiver's snapshot).
BigscreenUI.ApplicationWindow {
    id: root
    objectName: "appWindow"
    title: "Couchloom Cast"
    width: 1280
    height: 720
    minimumWidth: 640
    minimumHeight: 360
    // Started by the receiver for a decision (--surface), only the surface window opens.
    readonly property bool startedForSurface: typeof surfaceOnly !== "undefined" && surfaceOnly
    readonly property bool windowedHere: typeof windowed !== "undefined" && windowed
    visibility: startedForSurface ? Window.Hidden : windowedHere ? Window.Windowed : Window.FullScreen
    color: Theme.canvas
    LayoutMirroring.enabled: Qt.application.layoutDirection === Qt.RightToLeft
    LayoutMirroring.childrenInherit: true

    property QtObject surfaceWindow: null
    readonly property var snap: cast.snapshot
    readonly property var settings: snap.settings || {}
    property bool welcomeShown: false
    property string lastAutoItem: ""

    onActiveFocusItemChanged: if (typeof debugFocus !== "undefined" && debugFocus)
        console.log("focus ->", activeFocusItem, activeFocusItem ? activeFocusItem.objectName : "")

    // -- navigation -----------------------------------------------------------------------

    readonly property list<T.Action> sections: [
        Kirigami.Action { text: i18n("Home"); icon.name: "go-home-symbolic"; onTriggered: root.showPage(homePage) },
        Kirigami.Action { text: i18n("Queue"); icon.source: Theme.icon("queue"); onTriggered: root.showPage(queuePage) },
        Kirigami.Action { text: i18n("Photos"); icon.source: Theme.icon("photos"); onTriggered: root.showPage(photosPage) },
        Kirigami.Action { text: i18n("Phones"); icon.name: "smartphone-symbolic"; onTriggered: root.showPage(devicesPage) },
        Kirigami.Action { separator: true },
        Kirigami.Action { text: i18n("Settings"); icon.source: Theme.icon("settings"); onTriggered: root.showPage(settingsPage) }
    ]

    readonly property list<Item> pages: [
        HomePage { id: homePage },
        QueuePage { id: queuePage },
        PhotosPage { id: photosPage },
        DevicesPage { id: devicesPage },
        SettingsPage { id: settingsPage }
    ]

    initialPage: homePage
    sidebar: BigscreenUI.Sidebar {
        id: rail
        objectName: "rail"
        // The library's rail is 84 units wide (its width comes from Kirigami's units and is not
        // settable); the 96-unit band is drawn by SectionBackground, and the rail sits centred
        // in it while collapsed. Its selected entry is a raised tile: the library tints the
        // tile with the highlight colour, so while the rail is collapsed the highlight is set
        // to the tone that tints it to the raised surface, and the current icon to mint. With
        // the rail open (it has focus) the theme's own colours return for the focus frame.
        x: expanded ? 0 : (Theme.railWidth - collapsedWidth) / 2
        Kirigami.Theme.highlightColor: rail.activeFocus || !Theme.palette ? Theme.mint : "#344554"
        Kirigami.Theme.textColor: rail.activeFocus || !Theme.palette ? Theme.text : Theme.mint
        title: "Couchloom Cast"
        iconName: Qt.resolvedUrl("../data/couchloom-cast-mark.svg")
        actions: root.sections
    }

    // Open a section by index (0 home ... 5 settings) and mark it in the rail.
    function section(index: int): void {
        const targets = [homePage, queuePage, photosPage, devicesPage, null, settingsPage]
        if (!targets[index])
            return
        rail.currentIndex = index
        root.showPage(targets[index])
        targets[index].forceActiveFocus()
    }

    // Leave any full-screen view and open a Settings category (0 connections ... 3 preferences,
    // 4 browser access).
    function openSettings(category: int): void {
        while (pageStack.depth > 1)
            pageStack.pop(null, T.StackView.Immediate)
        section(5)
        settingsPage.choose(category)
    }

    // Settings, Browser access: how iPhones and guests reach this TV. Any screen that needs it links
    // here by this name (guest access; the AirPlay guide's line about links from an iPhone).
    function openBrowserAccess(): void { openSettings(settingsPage.browserAccess) }

    readonly property var screens: ({
        welcome: welcomeComponent, pair: pairComponent, guest: guestComponent, player: playerComponent,
        slideshow: slideshowComponent, couchside: couchsideComponent, airplay: airplayComponent,
        history: historyComponent, browserProxy: browserProxyComponent, browserTest: browserTestComponent,
        browserPhone: browserPhoneComponent
    })

    // Push a full-screen view; Back (the StackView's handler) pops exactly one.
    function open(name: string, properties: var): Item {
        const component = screens[name]
        if (!component)
            return null
        const top = pageStack.currentItem
        if (top && top.screenName === name)
            return top
        const page = pageStack.push(component, properties || {})
        return page
    }

    // Phones: a phone's permissions in Settings.
    function showDevice(deviceId: string): void {
        while (pageStack.depth > 1)
            pageStack.pop(null, T.StackView.Immediate)
        section(5)
        settingsPage.showDevice(deviceId)
    }

    function closeTop(): void {
        if (pageStack.depth > 1)
            pageStack.pop()
    }

    Component { id: welcomeComponent; WelcomePage {} }
    Component { id: pairComponent; PairPage {} }
    Component { id: guestComponent; GuestPage {} }
    Component { id: playerComponent; PlayerPage {} }
    Component { id: slideshowComponent; SlideshowPage {} }
    Component { id: couchsideComponent; CouchsidePage {} }
    Component { id: airplayComponent; AirPlayPage {} }
    Component { id: historyComponent; HistoryPage {} }
    Component { id: browserProxyComponent; BrowserProxyPage {} }
    Component { id: browserTestComponent; BrowserTestPage {} }
    Component { id: browserPhoneComponent; BrowserPhonePage {} }

    // -- what the receiver asks for ---------------------------------------------------------

    Connections {
        target: cast
        function onSnapshotChanged() { root.followSnapshot() }
        function onNotice(text, icon) { toast.show(text, icon) }
        function onCommandFinished(id, command, ok, result, error) {
            // art.get has placeholders; a refused update.request opens its own question (T16)
            if (!ok && command !== "art.get" && !(command === "update.request" && error && error.code === "conflict"))
                toast.show((error && error.message) ? error.message : i18n("That didn’t work. Try again."),
                           "dialog-warning-symbolic")
            else if (ok && command === "recovery.choose")
                root.followRecovery(result || {})
        }
    }

    // A window can't raise itself, but one that opens anew is in front.
    function openInFront(): void {
        // Right under a question that is open it can be seen already, and the question keeps the keyboard.
        if (inFront || (questionUp && surfaceWindow.appWasActive && onScreen))
            return
        root.hide()
        root.bringUp()
    }

    // Show the app window (it is hidden when the app was started only for a decision).
    function bringUp(): void {
        if (windowedHere)
            root.showNormal()
        else
            root.showFullScreen()
        root.requestActivate()
    }

    // T20: the receiver retries by itself; the other ways forward are the TV app's to take.
    function followRecovery(result: var): void {
        if (result.choice === "find_in_stremio") {
            if (!cast.launchApp("stremio"))
                return
            toast.show(i18n("Search for %1 in Stremio TV.", (result.media || {}).title || ""), "system-search-symbolic")
        } else if (result.choice === "mirror") {
            toast.show(i18n("On the phone, open Couchloom Cast and choose Mirror screen."), "monitor-symbolic")
        } else if (result.choice === "choose_player") {
            root.bringUp()
            openSettings(1)
        }
    }

    function followSnapshot(): void {
        if (!cast.ready)
            return
        if (!welcomeShown) {
            welcomeShown = true
            if (typeof startScreen !== "undefined" && startScreen !== "") {
                Qt.callLater(root.showScreen, startScreen)
                return
            }
            if (!settings["setup.done"])
                open("welcome")
        }
        // Our own views follow what is playing on them: the direct player and photos.
        const np = snap.now_playing
        if (np && np.item_id !== lastAutoItem && !cast.fixtureMode) {
            lastAutoItem = np.item_id
            const player = (np.player || {}).id
            if (player === "direct")
                open("player")
            else if (player === "immich_viewer") {
                open("slideshow")
                // Nothing but this window shows them: it opens in front of whatever is there.
                if (photosHere && (followed || !visible))
                    openInFront()
            }
        }
        followed = true
    }

    // Fixture mode only: open the screen a screenshot or test asks for (T01 ... T20, T21 Phones,
    // T22 Cast history, T23 ... T26 Browser access). Decision surfaces (T05, T08, T12, T17, T20) come from the fixture's
    // `surface` and need nothing here.
    function showScreen(id: string): void {
        const views = { T01: "welcome", T03: "pair", T04: "guest", T06: "player", T10: "slideshow",
                        T11: "slideshow", T18: "couchside", T19: "airplay", T22: "history",
                        T24: "browserProxy", T25: "browserTest", T26: "browserPhone" }
        const sectionOf = { T02: 0, T07: 1, T09: 2, T13: 5, T14: 5, T15: 5, T16: 5, T21: 3, T23: 5 }
        if (sectionOf[id] !== undefined) {
            section(sectionOf[id])
            if (sectionOf[id] === 5)
                settingsPage.choose({ T13: 0, T14: 1, T15: 2, T16: 3, T23: settingsPage.browserAccess }[id])
        } else if (views[id]) {
            const page = open(views[id])
            if (id === "T11" && page)
                Qt.callLater(page.openOptions)
        }
    }

    // -- in the background --------------------------------------------------------------------

    // On the home screen, and behind another app, nothing here moves or counts (`cast.awake`), and the
    // receiver knows. A mirror that was left comes back with this window, but not over photos that were
    // cast after it.
    readonly property bool inFront: visible && windowWatch.focusWindow === root
    property bool followed: false       // the first snapshot was looked at
    // What this window shows is the photos, and a mirror that waits was sent away for them.
    readonly property bool photosHere: photosCast && !snap.now_playing.background
    readonly property bool photosCast: {
        const np = snap.now_playing
        return !!np && (np.player || {}).id === "immich_viewer"
               && ["opening", "ready", "playing", "paused"].indexOf(np.status) >= 0
    }
    // They are wanted again after a mirror that was over them (`under_mirror`: not what was left before).
    // Choosing the mirror in the task list minimized this window, and they rest until it is back.
    Connections {
        target: root.surfaceWindow ? root.surfaceWindow.content : null
        function onMirrorOver() {
            if (root.photosCast && root.snap.now_playing.under_mirror === true && !root.onScreen)
                root.openInFront()
        }
    }
    readonly property bool wantsMirror: inFront && !photosHere
    property bool onScreen: false
    readonly property bool surfaceUp: !!surfaceWindow && surfaceWindow.visible
    readonly property bool questionUp: surfaceUp && surfaceWindow.content.deciding
    onQuestionUpChanged: if (questionUp) cast.questionShown()
    readonly property bool seen: onScreen || surfaceUp
    readonly property bool awake: seen && !!windowWatch.focusWindow     // Qt may leave the focus with a hidden window
    readonly property string windowState: [awake, seen, inFront, onScreen, questionUp].join()
    onWindowStateChanged: settled.restart()
    Component.onCompleted: windowWatch.watch(root)
    Connections {
        target: windowWatch
        function onExposedChanged(window, exposed) {
            if (window === root)
                root.onScreen = exposed
        }
    }
    Timer {
        // Between two of our own windows the keyboard is nobody's for a moment.
        id: settled
        interval: 250
        onTriggered: {
            cast.windowState(root.awake, root.seen, root.inFront, root.onScreen, root.questionUp)
            if (root.wantsMirror && root.surfaceWindow)
                root.surfaceWindow.content.bringBack()
        }
    }

    // -- layers over everything -----------------------------------------------------------

    // That layer has the keys at the start, and they go to nobody by themselves. Not while a question is on
    // the screen: this window may have the keyboard for a moment before it, and OK would open something.
    readonly property bool begins: cast.ready && !(surfaceWindow && surfaceWindow.content.shown)
    property bool begun: false
    onBeginsChanged: Qt.callLater(root.giveKeys)
    function giveKeys(): void {
        if (!begins || begun)
            return
        begun = true
        pageStack.currentItem.forceActiveFocus()
    }

    // Loading and offline: a way forward instead of a blank screen.
    ConnectionLayer {
        id: connectionLayer
        anchors.fill: parent
        z: 50
    }

    BigscreenUI.Toast {
        id: toast
        objectName: "toast"
        z: 60
        anchors.bottomMargin: 40
        timeout: 4000
        Kirigami.Theme.alternateBackgroundColor: Theme.raised
        Kirigami.Theme.highlightColor: Theme.mint
        Kirigami.Theme.textColor: Theme.text
    }

    // This window may be the one behind the phone's picture: then it is black.
    Rectangle {
        objectName: "mirrorBlack"
        anchors.fill: parent
        z: 70
        visible: !!root.surfaceWindow && root.surfaceWindow.content.mirroring
        color: "black"
    }

    function notify(text: string, icon: string): void { toast.show(text, icon || "") }
}
