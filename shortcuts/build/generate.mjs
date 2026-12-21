#!/usr/bin/env node
// Deterministic generator for the Couchloom Cast Shortcuts, as UNSIGNED workflow property lists.
//
// Output: shortcuts/dist/<name>.unsigned.shortcut (XML property list).
// An unsigned file cannot be imported on iPhone. It becomes installable only after the owner
// signs it on an Apple device or Mac with their own Apple Account (see shortcuts/README.md).
// This script never signs anything and never produces or guesses an iCloud link.
//
// Usage:
//   node shortcuts/build/generate.mjs                 write all three to shortcuts/dist/
//   node shortcuts/build/generate.mjs --stdout cast   print one to stdout
//
// The address is never baked in: action 1 is a Text action whose value Shortcuts asks for when
// the Shortcut is added (WFWorkflowImportQuestions). The default shown is the sample address.

import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const SAMPLE_ORIGIN = 'https://cast.home.example';
export const IMPORT_QUESTION = 'Your Couchloom Cast address (for example https://cast.home.example)';
export const UNSIGNED_NOTE = 'UNSIGNED: not installable until the owner signs it on an Apple device. See shortcuts/README.md.';
const OBJ = '￼'; // Shortcuts' attachment placeholder inside a text token string

export const SHORTCUTS = {
  cast: { name: 'Cast to Couchloom', file: 'Cast-to-Couchloom', share: true, action: null },
  queue: { name: 'Add to Couchloom queue', file: 'Add-to-Couchloom-queue', share: true, action: 'queue' },
  remote: { name: 'Open Couchloom remote', file: 'Open-Couchloom-remote', share: false },
};

// Comparison operators used by is.workflow.actions.conditional (WFCondition).
export const CONDITION = { EQUALS: 4, GREATER_THAN: 2 };
// WFControlFlowMode values.
export const FLOW = { START: 0, OTHERWISE: 1, END: 2 };

/** Stable upper-case UUID from a seed, so the same input always yields the same file. */
export function stableUuid(seed) {
  const h = createHash('sha256').update(seed).digest('hex');
  const v = `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-${((parseInt(h[16], 16) & 3) | 8).toString(16)}${h.slice(17, 20)}-${h.slice(20, 32)}`;
  return v.toUpperCase();
}

// ---------------------------------------------------------------- value builders

const outputRef = (uuid, name) => ({ OutputName: name, OutputUUID: uuid, Type: 'ActionOutput' });
const variableRef = (name) => ({ Type: 'Variable', VariableName: name });
const extensionInput = () => ({ Type: 'ExtensionInput' });

/** A single attachment as a parameter value (WFTextTokenAttachment). */
const attachment = (ref) => ({ Value: ref, WFSerializationType: 'WFTextTokenAttachment' });

/** Text with inline attachments: parts are strings or refs. */
function tokenString(...parts) {
  let s = '';
  const attachmentsByRange = {};
  for (const p of parts) {
    if (typeof p === 'string') s += p;
    else { attachmentsByRange[`{${[...s].length}, 1}`] = p; s += OBJ; }
  }
  return { Value: { attachmentsByRange, string: s }, WFSerializationType: 'WFTextTokenString' };
}

function action(id, params) { return { WFWorkflowActionIdentifier: `is.workflow.actions.${id}`, WFWorkflowActionParameters: params }; }

// ---------------------------------------------------------------- workflows

/**
 * The share-sheet workflow. Matches web/src/js/core/shortcut-steps.js step for step (that list
 * has one extra first step, the Shortcut's details, which live outside the action list).
 */
function castActions(kind, action_) {
  const u = (n) => stableUuid(`${kind}:${n}`);
  const G1 = u('group-none');
  const G2 = u('group-many');
  const suffix = action_ === 'queue' ? '&a=queue' : '';
  return [
    action('gettext', { UUID: u('address'), WFTextActionText: SAMPLE_ORIGIN }),
    action('text.replace', { UUID: u('trimmed'), WFInput: attachment(outputRef(u('address'), 'Text')), WFReplaceTextFind: '/+$', WFReplaceTextReplace: '', WFReplaceTextRegularExpression: true, WFReplaceTextCaseSensitive: false }),
    action('setvariable', { WFVariableName: 'Couchloom', WFInput: attachment(outputRef(u('trimmed'), 'Updated Text')) }),
    action('detect.link', { UUID: u('urls'), WFInput: attachment(extensionInput()) }),
    action('count', { UUID: u('count'), WFCountType: 'Items', Input: attachment(outputRef(u('urls'), 'URLs')) }),
    action('conditional', { GroupingIdentifier: G1, WFControlFlowMode: FLOW.START, WFCondition: CONDITION.EQUALS, WFNumberValue: '0', WFInput: { Type: 'Variable', Variable: attachment(outputRef(u('count'), 'Count')) } }),
    action('gettext', { UUID: u('empty-page'), WFTextActionText: tokenString(variableRef('Couchloom'), '/cast') }),
    action('openurl', { WFInput: attachment(outputRef(u('empty-page'), 'Text')) }),
    action('exit', {}),
    action('conditional', { GroupingIdentifier: G1, WFControlFlowMode: FLOW.END, UUID: u('end-none') }),
    action('conditional', { GroupingIdentifier: G2, WFControlFlowMode: FLOW.START, WFCondition: CONDITION.GREATER_THAN, WFNumberValue: '1', WFInput: { Type: 'Variable', Variable: attachment(outputRef(u('count'), 'Count')) } }),
    action('choosefromlist', { UUID: u('chosen'), WFInput: attachment(outputRef(u('urls'), 'URLs')), WFChooseFromListActionPrompt: 'Which link?' }),
    action('setvariable', { WFVariableName: 'Link', WFInput: attachment(outputRef(u('chosen'), 'Chosen Item')) }),
    action('conditional', { GroupingIdentifier: G2, WFControlFlowMode: FLOW.OTHERWISE }),
    action('getitemfromlist', { UUID: u('first'), WFItemSpecifier: 'First Item', WFInput: attachment(outputRef(u('urls'), 'URLs')) }),
    action('setvariable', { WFVariableName: 'Link', WFInput: attachment(outputRef(u('first'), 'Item from List')) }),
    action('conditional', { GroupingIdentifier: G2, WFControlFlowMode: FLOW.END, UUID: u('end-many') }),
    action('urlencode', { UUID: u('encoded'), WFEncodeMode: 'Encode', WFInput: attachment(variableRef('Link')) }),
    action('gettext', { UUID: u('handoff'), WFTextActionText: tokenString(variableRef('Couchloom'), '/cast#u=', outputRef(u('encoded'), 'URL Encoded Text'), suffix) }),
    action('openurl', { WFInput: attachment(outputRef(u('handoff'), 'Text')) }),
  ];
}

function remoteActions() {
  const u = (n) => stableUuid(`remote:${n}`);
  return [
    action('gettext', { UUID: u('address'), WFTextActionText: SAMPLE_ORIGIN }),
    action('text.replace', { UUID: u('trimmed'), WFInput: attachment(outputRef(u('address'), 'Text')), WFReplaceTextFind: '/+$', WFReplaceTextReplace: '', WFReplaceTextRegularExpression: true, WFReplaceTextCaseSensitive: false }),
    action('gettext', { UUID: u('page'), WFTextActionText: tokenString(outputRef(u('trimmed'), 'Updated Text'), '/remote') }),
    action('openurl', { WFInput: attachment(outputRef(u('page'), 'Text')) }),
  ];
}

export function buildWorkflow(kind) {
  const def = SHORTCUTS[kind];
  if (!def) throw new Error(`Unknown Shortcut: ${kind}`);
  const actions = def.share ? castActions(kind, def.action) : remoteActions();
  return {
    WFWorkflowActions: actions,
    WFWorkflowClientVersion: '2302.0.4',
    WFWorkflowHasOutputFallback: false,
    WFWorkflowHasShortcutInputVariables: !!def.share,
    WFWorkflowIcon: { WFWorkflowIconGlyphNumber: 61440, WFWorkflowIconStartColor: 431817727 },
    WFWorkflowImportQuestions: [{ ActionIndex: 0, Category: 'Parameter', DefaultValue: SAMPLE_ORIGIN, ParameterKey: 'WFTextActionText', Text: IMPORT_QUESTION }],
    WFWorkflowInputContentItemClasses: def.share ? ['WFURLContentItem', 'WFSafariWebPageContentItem', 'WFStringContentItem'] : [],
    WFWorkflowMinimumClientVersion: 900,
    WFWorkflowMinimumClientVersionString: '900',
    WFWorkflowName: def.name,
    // No WFWorkflowNoInputBehavior: with no input the Shortcut continues, finds no link and
    // opens the empty sender page (actions 6-9).
    WFWorkflowOutputContentItemClasses: [],
    WFWorkflowTypes: def.share ? ['ActionExtension'] : [],
  };
}

// ---------------------------------------------------------------- property list writer

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

function plistValue(v, ind) {
  const pad = '\t'.repeat(ind);
  if (v === true) return `${pad}<true/>`;
  if (v === false) return `${pad}<false/>`;
  if (typeof v === 'number') return Number.isInteger(v) ? `${pad}<integer>${v}</integer>` : `${pad}<real>${v}</real>`;
  if (typeof v === 'string') return `${pad}<string>${esc(v)}</string>`;
  if (Array.isArray(v)) return v.length ? `${pad}<array>\n${v.map((x) => plistValue(x, ind + 1)).join('\n')}\n${pad}</array>` : `${pad}<array/>`;
  if (v && typeof v === 'object') {
    const keys = Object.keys(v).sort();
    if (!keys.length) return `${pad}<dict/>`;
    return `${pad}<dict>\n${keys.map((k) => `${pad}\t<key>${esc(k)}</key>\n${plistValue(v[k], ind + 1)}`).join('\n')}\n${pad}</dict>`;
  }
  throw new Error(`Unsupported value: ${v}`);
}

export function toPlist(obj) {
  return `<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<!-- ${UNSIGNED_NOTE} -->\n<plist version="1.0">\n${plistValue(obj, 0)}\n</plist>\n`;
}

// ---------------------------------------------------------------- CLI

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const args = process.argv.slice(2);
  if (args[0] === '--stdout') {
    process.stdout.write(toPlist(buildWorkflow(args[1] || 'cast')));
  } else {
    const out = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'dist');
    mkdirSync(out, { recursive: true });
    for (const [kind, def] of Object.entries(SHORTCUTS)) {
      const file = path.join(out, `${def.file}.unsigned.shortcut`);
      writeFileSync(file, toPlist(buildWorkflow(kind)));
      console.log(`wrote ${path.relative(process.cwd(), file)} (UNSIGNED)`);
    }
  }
}
