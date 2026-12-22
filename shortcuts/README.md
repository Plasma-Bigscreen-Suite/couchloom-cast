# Couchloom Cast Shortcuts for iPhone

The web app cannot appear in the iPhone share sheet. An Apple Shortcut can. These Shortcuts
take a link from any app and open the Couchloom Cast page on your TV's address, with the link
in the URL fragment (`/cast#u=…`). The fragment never reaches a server. The page removes it
from the address bar before it makes any request. The page then shows a preview. **Nothing
plays until you tap Play now or Add to queue.**

The Shortcuts hold only your TV's address. They never store a password, a pairing code, a
cookie or a token. Safari keeps the sign-in.

| Shortcut | What it does | Share sheet |
|---|---|---|
| **Cast to Couchloom** | Opens the preview for the shared link | Yes |
| Add to Couchloom queue (optional) | Same, with the Add to queue choice preselected (`&a=queue`) | Yes |
| Open Couchloom remote (optional) | Opens `/remote` on your TV's address | No (Home Screen, widget, Siri) |

## Status

- `dist/*.unsigned.shortcut` are **UNSIGNED**. iPhone cannot import an unsigned Shortcut, so
  these files **cannot be installed** until the owner signs them on an Apple device (see
  [Sign and release](#sign-and-release)).
- No iCloud link exists yet. The web app shows **Add Shortcut** only when the receiver reports
  a real link in `info.shortcut_url` (requested in `protocol/CHANGES.md`). Until then, iPhone
  setup (P03) shows the hand-build guide (`/setup/iphone/shortcut`). That guide lists the same
  steps as below.

## Build it by hand (works today)

Open **Shortcuts** › **+**. Name the Shortcut **Cast to Couchloom**. Then:

1. Tap **ⓘ** (Details). Turn on **Show in Share Sheet**. Under **Receive**, choose **URLs**,
   **Safari web pages** and **Text** only. Under **If there's no input**, choose **Continue**.
2. **Text**: type your TV address, for example `https://cast.home.example`.
3. **Replace Text**: find `/+$`, replace with nothing, in *Text*. Under *Show More*, turn on
   **Regular Expression**. This removes any trailing slash.
4. **Set Variable**: name it `Couchloom`. Set it to *Updated Text*.
5. **Get URLs from Input**: from *Shortcut Input*.
6. **Count**: *Items* in *URLs*.
7. **If**: *Count* *is* `0`.
8. **Text**: insert the *Couchloom* variable, then type `/cast`.
9. **Open URLs**: *Text*. This opens the sender page with an empty link field and a Paste
   button.
10. **Stop This Shortcut**.
11. **End If**.
12. **If**: *Count* *is greater than* `1`.
13. **Choose from List**: *URLs*. Prompt: `Which link?`
14. **Set Variable**: name it `Link`. Set it to *Chosen Item*.
15. **Otherwise**.
16. **Get Item from List**: *First Item* from *URLs*.
17. **Set Variable**: `Link`. Set it to *Item from List*.
18. **End If**.
19. **URL Encode**: *Encode* *Link*. The whole link is kept, including a time such as
    `?t=734`. The receiver reads that time and shows it as the start time.
20. **Text**: insert *Couchloom*, type `/cast#u=`, then insert *URL Encoded Text*.
21. **Open URLs**: *Text*.

Use **Open URLs**, not **Show Web Page**. Show Web Page opens an in-Shortcut browser with its
own storage, so the TV's sign-in is not there and you would have to pair again every time.

This list is the same one the web app shows (`web/src/js/core/shortcut-steps.js`).
`shortcuts/tests/unit/generate.test.mjs` checks that the generator and that list stay in step.

### Add to Couchloom queue (optional)

Duplicate **Cast to Couchloom** and rename the copy **Add to Couchloom queue**. In step 20,
type `&a=queue` after *URL Encoded Text*. The preview opens with Add to queue as the main
action. You still confirm.

### Open Couchloom remote (optional)

New Shortcut **Open Couchloom remote**. Leave it out of the share sheet.

1. **Text**: your TV address.
2. **Replace Text**: find `/+$`, replace with nothing, Regular Expression on.
3. **Text**: insert *Updated Text*, then type `/remote`.
4. **Open URLs**: *Text*.

Add it to the Home Screen, a widget or the Action button. If you added Couchloom Cast to the
Home Screen as a web app, that app keeps its own sign-in, separate from Safari. This Shortcut
opens Safari. Choose one place to pair, or pair both.

## Import question

Each generated file asks one question when it is added:

> **Your Couchloom Cast address (for example https://cast.home.example)**

The answer fills action 1, the first **Text** action (`ActionIndex 0`, `ParameterKey
WFTextActionText`). The sample address is the default. It is only a placeholder.

## Generate the unsigned files

```sh
node shortcuts/build/generate.mjs           # writes shortcuts/dist/*.unsigned.shortcut
node --test shortcuts/tests/unit/*.test.mjs        # structure tests
node --test shortcuts/tests/component/*.test.mjs   # the command line (+ plutil -lint on macOS)
```

The generator is deterministic. The same source always gives the same bytes, and action UUIDs
come from fixed seeds. It writes XML property lists. Each file carries an `UNSIGNED` comment.

What the tests check:
- Action order matches the hand-build guide.
- If/Otherwise/End If groups are balanced.
- Every variable and action output is defined before use.
- Text-token ranges land on placeholder characters.
- The hand-off text is `<address>/cast#u=<encoded>` (plus `&a=queue` for the queue Shortcut).
- Open URLs is used, never Show Web Page.
- There is no iCloud link and no host other than the sample.
- `plutil -lint` accepts each file, and the file round-trips through JSON unchanged.

Device-only checks (not covered by tests): the comparison codes (`WFCondition` 4 = *is*,
2 = *is greater than*) and how each action looks in the editor. Open the signed file on an
iPhone, check that every step reads like the guide above, and fix the generator if one does
not.

## Sign and release

See Apple's *Shortcuts User Guide* (the "Share shortcuts" topic) and `shortcuts help sign` on a Mac.
Only the owner does these steps, with their own Apple Account. Nothing in this repository signs
anything.

**Option A (recommended): build on iPhone and share an iCloud link.**

1. Build **Cast to Couchloom** by hand on an iPhone (steps above). You can also AirDrop a
   signed file from a Mac (option B).
2. Before sharing, add the import question. Open the Shortcut › **ⓘ** › **Setup**, add the
   first Text action's value, and set the question text shown above. Then clear your own
   address from step 2 so the shared copy holds no address.
3. Tap **Share** › **Copy iCloud Link**. The link looks like
   `https://www.icloud.com/shortcuts/<32 hex characters>`.
4. Set it on the receiver as `shortcut_url` (the receiver's owner setting; it is reported as
   `info.shortcut_url`). The web app accepts only that exact form. Any other value keeps
   **Add Shortcut** hidden and shows the hand-build guide instead.
5. On another iPhone, open the TV's page › iPhone setup › **Add Shortcut**. Check that it asks
   the address question and that casting a YouTube link with `?t=` opens the preview with the
   start time.

**Option B: sign the generated file on a Mac.** The owner runs this while signed in to their
own Apple Account:

```sh
node shortcuts/build/generate.mjs
shortcuts sign --mode anyone \
  --input  shortcuts/dist/Cast-to-Couchloom.unsigned.shortcut \
  --output "Cast to Couchloom.shortcut"
```

`--mode people-who-know-me` limits import to the owner's contacts. Open the signed file on the
Mac or iPhone, check each step, then share an iCloud link as in option A, steps 3 to 5.
Do not commit signed files. They carry the signer's identity.

**Release checklist**
- [ ] The signed Shortcut opens and every step matches the guide.
- [ ] The import question appears, and the shared copy contains no real address.
- [ ] The iCloud link is set on the receiver, and P03 shows **Add Shortcut**.
- [ ] Casting from YouTube, Safari and Notes (text with a link) opens the preview. Text with
      two links asks *Which link?*
- [ ] Running the Shortcut with no input opens the empty sender page.
