pragma Singleton
import QtQuick
import org.kde.kirigami as Kirigami

// Couchloom Cast's design tokens. Sizes are in units of the 1280 x 720 logical plane the
// screens are composed on (the app scales the window so the screen is that tall). Colours
// are the supplied palette, unless an accessible system theme is in use: then they come from
// the system's colour scheme, which takes priority over the sample colours.
QtObject {
    id: theme

    readonly property bool palette: typeof appColors === "undefined" || appColors
    readonly property bool reducedMotion: (typeof reducedMotionSetting !== "undefined" && reducedMotionSetting)
                                          || Kirigami.Units.longDuration <= 1

    // colour
    readonly property color canvas: palette ? "#0C1118" : Kirigami.Theme.backgroundColor
    readonly property color rail: palette ? "#0A0F15" : Kirigami.Theme.backgroundColor
    readonly property color raised: palette ? "#1C2630" : Kirigami.Theme.alternateBackgroundColor
    readonly property color raisedHigh: palette ? "#26323D" : Kirigami.Theme.alternateBackgroundColor
    readonly property color panel: palette ? Qt.rgba(0.075, 0.105, 0.135, 0.92) : Kirigami.Theme.backgroundColor
    readonly property color line: palette ? Qt.rgba(1, 1, 1, 0.08) : Kirigami.Theme.disabledTextColor
    readonly property color text: palette ? "#F5F8FA" : Kirigami.Theme.textColor
    readonly property color secondary: palette ? "#B4C1CD" : Kirigami.Theme.disabledTextColor
    readonly property color mint: palette ? "#8AF0D3" : Kirigami.Theme.highlightColor
    // text and icons on mint (not "onMint": QML reads on* names as signal handlers)
    readonly property color mintInk: palette ? "#092920" : Kirigami.Theme.highlightedTextColor
    readonly property color selected: palette ? Qt.rgba(0.54, 0.94, 0.83, 0.12) : Kirigami.Theme.alternateBackgroundColor
    readonly property color lavender: palette ? "#BAB5FF" : Kirigami.Theme.linkColor
    readonly property color warning: palette ? "#FFCD99" : Kirigami.Theme.neutralTextColor
    readonly property color danger: palette ? "#FF9696" : Kirigami.Theme.negativeTextColor
    readonly property color scrim: Qt.rgba(0.047, 0.067, 0.094, 0.92)
    function alpha(c, a) { return Qt.rgba(c.r, c.g, c.b, a) }
    // The app's own symbolic icons (data/icons) where Breeze has no close match; they are
    // recoloured like theme icons.
    function icon(name: string): string {
        return Qt.resolvedUrl("../data/icons/couchloom-" + name + "-symbolic.svg").toString()
    }
    readonly property color glow: palette ? "#103B3E" : "transparent"   // the canvas's top-right light

    // type (logical units; the system font)
    readonly property int display: 64       // T01, T02 room title, T18 song
    readonly property int title: 48         // screen titles
    readonly property int heading: 28       // secondary headings
    readonly property int section: 24       // rail titles, panel titles
    readonly property int action: 20        // buttons, rows
    readonly property int body: 19
    readonly property int meta: 16
    readonly property int small: 15         // descriptions use small + 1 = 16 (metadata 16–19)

    // shape
    readonly property int buttonHeight: 56
    readonly property int buttonRadius: 13
    readonly property int roundButton: 56
    readonly property int cardRadius: 10
    readonly property int panelRadius: 18
    readonly property int focusWidth: 3
    readonly property int focusGap: 3

    // layout
    readonly property int railWidth: 96
    readonly property int marginWithRail: 50   // content starts near x = 146 with the rail
    readonly property int margin: 64           // and x = 64 without
    readonly property int top: 36

    // motion: short, and none when reduced
    readonly property int quick: reducedMotion ? 0 : 160
    readonly property int panelMs: reducedMotion ? 0 : 200
}
