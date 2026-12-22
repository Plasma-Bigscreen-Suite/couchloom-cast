// The Cast to Couchloom Shortcut, as a person builds it by hand in the Shortcuts app.
// shortcuts/build/generate.mjs produces the same workflow as an unsigned property list and its
// tests check that both stay in step.

export const SHORTCUT_NAME = 'Cast to Couchloom';

export function shortcutActions() {
  return [
    { title: 'Shortcut details', detail: 'turn on Show in Share Sheet; receive URLs, Safari web pages and Text; if there is no input, Continue' },
    { title: 'Text', detail: 'type your TV address: {origin}' },
    { title: 'Replace Text', detail: 'find /+$ (Regular Expression on), replace with nothing, in Text' },
    { title: 'Set Variable', detail: 'name it Couchloom, set to Updated Text' },
    { title: 'Get URLs from Input', detail: 'from Shortcut Input' },
    { title: 'Count', detail: 'Items in URLs' },
    { title: 'If', detail: 'Count is 0' },
    { title: 'Text', detail: 'Couchloom/cast (insert the Couchloom variable, then type /cast)' },
    { title: 'Open URLs', detail: 'open that Text. Opens the sender page with an empty link and a Paste button' },
    { title: 'Stop This Shortcut', detail: '' },
    { title: 'End If', detail: '' },
    { title: 'If', detail: 'Count is greater than 1' },
    { title: 'Choose from List', detail: 'URLs, prompt “Which link?”' },
    { title: 'Set Variable', detail: 'name it Link, set to Chosen Item' },
    { title: 'Otherwise', detail: '' },
    { title: 'Get Item from List', detail: 'First Item from URLs' },
    { title: 'Set Variable', detail: 'Link, set to Item from List' },
    { title: 'End If', detail: '' },
    { title: 'URL Encode', detail: 'Encode Link. The whole link is kept, including a time such as ?t=734' },
    { title: 'Text', detail: 'Couchloom/cast#u= followed by URL Encoded Text' },
    { title: 'Open URLs', detail: 'open that Text in Safari. The preview opens; nothing plays until you tap Play now or Add to queue' },
  ];
}
