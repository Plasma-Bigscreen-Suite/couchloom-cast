pragma ComponentBehavior: Bound
import QtQuick
import org.kde.bigscreen.ui as BigscreenUI

// What the decision surface shows: the receiver's `surface {kind, id}` names one decision
// (incoming cast T05, pairing request T17, movie match T08, playback recovery T20, an AirPlay PIN)
// and the matching object in the snapshot says what to ask. A decision hides the surface at
// once; if the receiver refuses it the surface comes back. Nothing is decided by a timeout here:
// the receiver applies each request's default when it expires and clears the surface.
//
// Mirroring is a session, not a decision: from the `surface` event that names it until the
// snapshot's `mirror` goes, this surface stays up and keeps the remote's keys. A decision that
// comes in between is shown over it, and mirroring is back the moment that is decided.
//
// A person who goes to the home screen leaves the mirror, but the phone goes on: nothing is shown or
// heard (`resting`) until Couchloom Cast is in front again. A phone that could not tell its person so
// has no `background` in its `mirror`: its session ends, as does one that is not live yet.
//
// A surface can only be answered through the receiver. When the receiver is gone for `lostAfter`
// (not the blink of a reconnect), nothing here can be, so everything is hidden and the keys let go.
FocusScope {
    id: content
    objectName: "surfaceContent"

    readonly property var snap: cast.snapshot
    readonly property var info: snap.surface || null
    readonly property var decision: find(info)
    readonly property string decisionKey: decision ? info.kind + ":" + info.id : ""
    readonly property bool deciding: decisionKey !== "" && decisionKey !== answered

    readonly property var mirror: snap.mirror && snap.mirror.state !== "ended" ? snap.mirror : null
    readonly property string mirrorId: mirror ? mirror.mirror_id : ""
    property string mirrorRaised: ""        // the session the receiver raised the surface for
    property string mirrorStopped: ""       // the session stopped here (hidden until it is gone)
    property string stopId: ""              // that command's id, to bring it back if refused
    property string mirrorLeft: ""          // the session put into the background here
    property string mirrorWanted: ""        // the one asked back into the front here
    property string mirrorElsewhere: ""     // the one another window of this app brought back: it is there
    property string mirrorSeen: ""          // the one that is on the screen here, until somebody left it
    property string showId: ""              // the id of the command that said either
    property string raiseId: ""             // the id of the command that has to bring the player's window back
    readonly property bool background: !!mirror && mirror.background === true
    readonly property bool raised: mirrorId !== "" && mirrorId === mirrorRaised && mirrorId !== mirrorStopped
                                   && !receiverLost
    // This window's, on the screen or waiting, whoever sent it away (the person, or a cast that opened
    // over it); steady while it goes from one to the other: for an instant of neither, the mirror's window
    // would close and an app without another one quit.
    readonly property bool held: raised && mirrorId !== mirrorElsewhere
    readonly property bool resting: held && (background || mirrorId === mirrorLeft)
    readonly property bool mirroring: held && !resting
    property int lostAfter: 3000
    property bool receiverLost: false

    readonly property string kind: deciding ? info.kind : mirroring ? "mirror" : ""
    readonly property var subject: deciding ? decision : mirroring ? mirror : null
    readonly property string key: deciding ? decisionKey : mirroring ? "mirror:" + mirrorId : ""
    property string answered: ""            // the key just decided (hidden until the receiver moves on)
    property string answerId: ""            // its command id, to bring it back if refused
    readonly property bool shown: kind !== "" && !receiverLost
    property string asked: ""               // the decision that is or was on the screen last
    property bool opensSomething: false     // what was answered here to it

    // Whether the answer to the last decision, given here or by a phone, opens something on the TV: that gets
    // the keyboard, and not this app.
    function givesWay(): bool {
        const answer = snap.request_answer
        return opensSomething || (!!answer && answer.state === "opening"
                                  && asked === "incoming_cast:" + answer.request_id)
    }

    function find(s: var): var {
        if (!s || !s.kind)
            return null
        if (s.kind === "incoming_cast")
            return (snap.requests || []).find(r => r.request_id === s.id && (!r.status || r.status === "pending")) || null
        if (s.kind === "pairing_request")
            return ((snap.pairing || {}).requests || []).find(r => r.pairing_id === s.id) || null
        if (s.kind === "match")
            return snap.match && snap.match.command_id === s.id ? snap.match : null
        if (s.kind === "recovery")
            return snap.recovery && snap.recovery.recovery_id === s.id ? snap.recovery : null
        if (s.kind === "airplay_pin")
            return snap.airplay_pin && snap.airplay_pin.pin_id === s.id ? snap.airplay_pin : null
        return null
    }

    // Send the decision and hide the surface until the receiver clears it.
    function decide(command: string, args: var): void {
        const id = cast.send(command, args)
        if (id === "")
            return
        opensSomething = command === "match.choose" || args.decision === "play_now"
                         || (command === "recovery.choose" && args.choice !== "close")
        answered = decisionKey
        answerId = id
    }

    // End the mirroring session and let go of the screen and the keys at once, also when the phone
    // or the receiver no longer answers: a stop that did not arrive is sent again on reconnection.
    // `wentHome`: the person pressed Home, so the app from before must not come to the front.
    function stopMirror(wentHome: bool): void {
        if (!mirroring && !resting)
            return
        const id = mirrorId
        stopId = cast.send("mirror.stop", wentHome ? { mirror_id: id, restore_focus: false } : { mirror_id: id })
        mirrorStopped = id
        if (wentHome)
            mirrorSeen = ""
    }

    // The person went to the home screen.
    function leaveMirror(): void {
        if (!mirroring)
            return
        if (mirror.background !== false || mirror.state !== "live")
            return stopMirror(true)
        mirrorLeft = mirrorId
        showId = cast.send("mirror.show", { mirror_id: mirrorId, shown: false })
    }

    // The player's window may be minimized while the mirror is to be seen. `covered`: only if that happened
    // before this app's windows came over it, so many seconds ago.
    function raisePlayer(covered: var): void {
        if (!mirroring)
            return
        if (covered === undefined || covered === null)
            raiseId = cast.send("mirror.raise", { mirror_id: mirrorId })
        else
            cast.send("mirror.raise", { mirror_id: mirrorId, covered: covered })
    }

    // Couchloom Cast is in front again.
    function bringBack(): void {
        if (mirrorId === "" || mirrorId === mirrorWanted || !(background || resting))
            return
        mirrorWanted = mirrorId
        mirrorElsewhere = ""
        showId = cast.send("mirror.show", { mirror_id: mirrorId, shown: true })
    }

    onBackgroundChanged: {
        if (background || mirrorId === "")
            return
        if (mirrorWanted !== mirrorId)
            mirrorElsewhere = mirrorId
        mirrorLeft = mirrorWanted = ""
    }

    // The person opened the player's own window from the task list, with everything else minimized.
    readonly property int playerChosen: mirror ? mirror.chosen || 0 : 0
    property int chosenBefore: 0
    signal playerOpened()
    onMirroringChanged: {
        chosenBefore = playerChosen
        if (mirroring)
            mirrorSeen = mirrorId
    }
    onRestingChanged: if (resting) mirrorSeen = ""

    // The mirror ended while it was on the screen: what was there before it is wanted again.
    signal mirrorOver()
    onMirrorIdChanged: {
        const over = mirrorSeen !== "" && mirrorId === ""
        if (mirrorId !== mirrorSeen)
            mirrorSeen = ""
        if (over)
            mirrorOver()
    }

    // The receiver starts an app only when none is there. A mirror that waits then has lost the one that
    // had it, and this one has it now: else "Screen mirroring" would be missing in the task list.
    property bool alone: typeof surfaceOnly !== "undefined" && surfaceOnly
    function adopt(): void {
        if (!alone || !cast.ready)
            return
        alone = false
        if (background)
            mirrorRaised = mirrorId
    }
    onPlayerChosenChanged: {
        const again = mirroring && playerChosen > chosenBefore
        chosenBefore = playerChosen
        if (again)
            playerOpened()
    }

    function raise(): void {
        if (info && info.kind === "mirror")
            mirrorRaised = info.id
    }
    onInfoChanged: raise()
    Component.onCompleted: { raise(); adopt() }

    Timer {
        interval: content.lostAfter
        running: cast.ready && cast.connection !== "online"
        onTriggered: content.receiverLost = true
    }

    // A new decision replacing one on screen starts again at its default button.
    onKeyChanged: {
        if (key !== "") {
            opensSomething = false
            asked = deciding ? key : ""
        }
        if (view.item && view.item.resetFocus)
            view.item.resetFocus()
    }

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (id === content.answerId && !ok) {
                content.answered = ""
                content.answerId = ""
            }
            // refused, and not because the session is over already: it is still on the screen
            if (id === content.stopId && !ok && (error || {}).code !== "not_found")
                content.mirrorStopped = ""
            if (id === content.raiseId && !ok && (error || {}).code !== "not_found")
                content.stopMirror(true)            // its window stays away: it is over, as with Home
            if (id === content.showId && !ok) {
                content.mirrorWanted = ""
                if (content.resting && !content.background) {     // it cannot wait: end it, as Home did
                    content.stopMirror(true)
                    content.mirrorLeft = ""
                }
            }
        }
        function onSnapshotChanged() { content.adopt() }
        function onConnectionChanged() {
            if (cast.connection !== "online")
                return
            content.receiverLost = false
            if (content.mirrorId !== "" && content.mirrorId === content.mirrorStopped)
                content.stopId = cast.send("mirror.stop", { mirror_id: content.mirrorId })
            else if (content.resting && !content.background)
                content.showId = cast.send("mirror.show", { mirror_id: content.mirrorId, shown: false })
        }
    }

    // In fixture mode only: a stand-in for the app the surface is raised over (the picture
    // that is playing), so screenshots show the composition. On a TV the window is transparent.
    ArtImage {
        id: standIn
        objectName: "standInBackdrop"
        anchors.fill: parent
        visible: cast.fixtureMode && content.shown && content.kind !== "match" && content.kind !== "mirror"
        radius: 0
        color: "#0C1118"
        placeholderIcon: ""
        ref: visible ? (content.snap._backdrop || ((content.snap.now_playing || {}).media || {}).artwork || null) : null
    }

    Loader {
        id: view
        objectName: "surfaceView"
        anchors.fill: parent
        focus: true
        active: content.shown
        sourceComponent: ({ incoming_cast: incoming, pairing_request: pairing, match: match,
                            recovery: recovery, mirror: mirrorSession, airplay_pin: airplayPin })[content.kind] || null
        onLoaded: item.forceActiveFocus()
    }

    // The view is there an instant before its subject is known.
    Component { id: incoming; IncomingCastView { request: content.subject || ({}); surface: content } }
    Component { id: pairing; PairingRequestView { request: content.subject || ({}); surface: content } }
    Component { id: match; MatchView { match: content.subject || ({}); surface: content } }
    Component { id: recovery; RecoveryView { recovery: content.subject || ({}); surface: content } }
    Component { id: airplayPin; AirPlayPinView { request: content.subject || ({}); surface: content } }
    Component { id: mirrorSession; MirrorView { mirror: content.mirror || ({}); surface: content } }
}
