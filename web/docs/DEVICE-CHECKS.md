# Checks that need a real iPhone

The automated suite runs in WebKit on a Mac (playwright-core 1.57, WebKit 26). It cannot cover
iOS system behaviour. Run these on an iPhone (latest iOS, and the oldest one you support), on
the same Wi-Fi as the TV, against a deployment that passes `check-deploy.mjs`. Use a household
with no real secrets in it, or the receiver's `--fixture household` mode.

Record the iOS version, the device, and pass or fail with a note for each check.

## Safari

1. **Pairing from the TV's QR.** Scan T03 with the Camera app, then tap the banner. The page
   opens, the address bar shows `/pair` with **no** `#…`, and "Check your TV" shows the same
   code as the TV. Approve on the TV. Home loads.
2. **Pairing from the code.** Use `/connect` › Enter code. The 8-character code is accepted
   with or without the dash.
3. **Cookie.** On a Mac, open Safari › Develop › (iPhone) › the page › Storage › Cookies.
   `__Host-couchloom` is Secure, HttpOnly, SameSite=Strict, with no Domain. `document.cookie`
   in the console does not show it.
4. **Reconnect.** Lock the phone for 2 minutes, then unlock. The connection banner shows
   "Reconnecting" briefly, then live. Now playing is current, not stale.
5. **Offline send.** Turn on Airplane Mode, tap Play now, turn Airplane Mode off, then tap Try
   again. You are asked before anything is resent, and nothing plays twice.

## Shortcut (needs a signed Shortcut; see shortcuts/README.md)

6. **Import.** Add Shortcut asks "Your Couchloom Cast address". Every action reads like the
   written guide.
7. **YouTube app › Share › Cast to Couchloom.** Safari opens the preview, the address bar has
   no `#u=`, and the start time matches the shared position ("from the link").
8. **Notes › text with two links › Share.** "Which link?" appears, and the chosen one is
   previewed.
9. **Run with no input** (from the Shortcuts app). The empty sender page opens.
10. **Add to Couchloom queue.** The preview opens with Add to queue as the main action.
11. **Not paired in Safari.** The Shortcut opens the pairing page. After you approve, the
    preview continues with the same link.

## Home Screen web app

12. **Add to Home Screen** from Safari's Share menu. The icon is the opaque Couchloom mark,
    with no white corners. The name is "Couchloom Cast".
13. **Separate storage.** Open the Home Screen app. It asks to pair again ("This Home Screen
    app keeps its own sign-in"), and pairing works.
14. **Safe areas.** Portrait and landscape on a notched or Dynamic Island phone. Nothing sits
    under the status bar or home indicator, and the tab bar clears the home indicator.
15. **Offline shell.** In Airplane Mode, open the Home Screen app. The shell loads and says
    the TV is unreachable. No old photos, queue or artwork appear.
16. **Media keys.** Lock-screen controls are not expected for the web app. Confirm nothing
    misleading appears.

## Accessibility (iOS features the suite cannot run)

17. **VoiceOver.** Swipe through Home, Remote, Queue, Preview and the Guest page. Every control
    has a name. The D-pad reads Up/Down/Left/Right/OK. Queue reorder works without dragging,
    from each item's Options (Move up/down). Toasts and status changes are spoken.
18. **Larger Text** at the largest accessibility size (Settings › Accessibility › Display &
    Text Size). Text scales, nothing is cut off sideways, and buttons stay at least 48 pt.
19. **Bold Text, Increase Contrast, Reduce Transparency, Reduce Motion.** Each is respected:
    no slide or shimmer with Reduce Motion, and stronger borders with Increase Contrast.
20. **Voice Control.** "Tap Play now" and "Tap Add to queue" work, because visible labels
    match accessible names.
21. **Switch Control.** You can reach the tab bar and the D-pad.

## Guests

22. **Guest QR from T04** on a phone that has never paired. Name, link, Preview, then Ask to
    play now. The TV shows the request. Decline it, and the phone shows "Declined" within a
    second or two.
23. **Guest expiry.** Shorten the guest time on the TV and wait. The guest page says access
    ended, and nothing more can be sent.

## Files and photos

24. **Upload from Photos** (a 1 GB video). The progress is smooth. Lock the phone mid-upload:
    the upload pauses or fails with a clear retry, and the TV's partial file is removed on
    cancel.
25. **Immich picker** on a slow network. Thumbnails load lazily, and selection still works.

## Mirroring

26. **Control Center › Screen Mirroring** shows the TV's AirPlay name. P19's steps match
    the current iOS wording.
