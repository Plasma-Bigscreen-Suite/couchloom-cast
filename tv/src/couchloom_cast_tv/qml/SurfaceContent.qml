pragma ComponentBehavior: Bound
import QtQuick
import org.kde.bigscreen.ui as BigscreenUI

// What the decision surface shows: the receiver's `surface {kind, id}` names one decision
// (incoming cast T05, pairing request T17, movie match T08, playback recovery T20, mirror T12,
// AirPlay PIN)
// and the matching object in the snapshot says what to ask. A decision hides the surface at
// once; if the receiver refuses it the surface comes back. Nothing is decided by a timeout here:
// the receiver applies each request's default when it expires and clears the surface.
FocusScope {
    id: content
    objectName: "surfaceContent"

    readonly property var snap: cast.snapshot
    readonly property var info: snap.surface || null
    readonly property var subject: find(info)
    readonly property string kind: subject ? info.kind : ""
    readonly property string key: subject ? info.kind + ":" + info.id : ""
    property string answered: ""            // the key just decided (hidden until the receiver moves on)
    property string answerId: ""            // its command id, to bring it back if refused
    readonly property bool shown: kind !== "" && key !== answered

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
        if (s.kind === "mirror")
            return snap.mirror && snap.mirror.mirror_id === s.id && snap.mirror.state !== "ended" ? snap.mirror : null
        if (s.kind === "airplay_pin")
            return snap.airplay_pin && snap.airplay_pin.pin_id === s.id ? snap.airplay_pin : null
        return null
    }

    // Send the decision and hide the surface until the receiver clears it.
    function decide(command: string, args: var): void {
        const id = cast.send(command, args)
        if (id === "")
            return
        answered = key
        answerId = id
    }

    // A new decision replacing one on screen starts again at its default button.
    onKeyChanged: if (view.item && view.item.resetFocus) view.item.resetFocus()

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (id === content.answerId && !ok) {
                content.answered = ""
                content.answerId = ""
            }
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
                            recovery: recovery, mirror: mirror, airplay_pin: airplayPin })[content.kind] || null
        onLoaded: item.forceActiveFocus()
    }

    Component { id: incoming; IncomingCastView { request: content.subject; surface: content } }
    Component { id: pairing; PairingRequestView { request: content.subject; surface: content } }
    Component { id: match; MatchView { match: content.subject; surface: content } }
    Component { id: recovery; RecoveryView { recovery: content.subject; surface: content } }
    Component { id: mirror; MirrorView { mirror: content.subject; surface: content } }
    Component { id: airplayPin; AirPlayPinView { request: content.subject; surface: content } }
}
