import QtQuick
import org.kde.bigscreen.ui as BigscreenUI

// The quiet background of setup screens: KDE Bigscreen UI's AmbientBackground in the canvas
// colour with a faint teal light.
BigscreenUI.AmbientBackground {
    color: Theme.canvas
    tint: Theme.palette ? "#2C8C9A" : Theme.mint
    intensity: 0.22
}
