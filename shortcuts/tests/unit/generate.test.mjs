// Structure tests for the unsigned Shortcut generator: pure functions, no process or file.
// Run: node --test shortcuts/tests/unit/*.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildWorkflow, toPlist, SHORTCUTS, FLOW, SAMPLE_ORIGIN, UNSIGNED_NOTE } from '../../build/generate.mjs';
import { shortcutActions, SHORTCUT_NAME } from '../../../web/src/js/core/shortcut-steps.js';

const ids = (wf) => wf.WFWorkflowActions.map((a) => a.WFWorkflowActionIdentifier.replace('is.workflow.actions.', ''));

/** Every attachment ref anywhere under a value. */
function refs(v, out = []) {
  if (Array.isArray(v)) v.forEach((x) => refs(x, out));
  else if (v && typeof v === 'object') {
    if (v.Type === 'ActionOutput' || v.Type === 'Variable' || v.Type === 'ExtensionInput') out.push(v);
    Object.values(v).forEach((x) => refs(x, out));
  }
  return out;
}

test('cast Shortcut: action order matches the written guide', () => {
  const wf = buildWorkflow('cast');
  assert.equal(wf.WFWorkflowName, SHORTCUT_NAME);
  const human = shortcutActions().slice(1).map((s) => s.title);
  const map = {
    gettext: 'Text', 'text.replace': 'Replace Text', setvariable: 'Set Variable', 'detect.link': 'Get URLs from Input',
    count: 'Count', openurl: 'Open URLs', exit: 'Stop This Shortcut', choosefromlist: 'Choose from List',
    getitemfromlist: 'Get Item from List', urlencode: 'URL Encode',
  };
  const machine = wf.WFWorkflowActions.map((a) => {
    const id = a.WFWorkflowActionIdentifier.replace('is.workflow.actions.', '');
    if (id === 'conditional') return ['If', 'Otherwise', 'End If'][a.WFWorkflowActionParameters.WFControlFlowMode];
    return map[id];
  });
  assert.deepEqual(machine, human);
});

test('share sheet input, import question and types', () => {
  for (const kind of ['cast', 'queue']) {
    const wf = buildWorkflow(kind);
    assert.deepEqual(wf.WFWorkflowTypes, ['ActionExtension']);
    assert.deepEqual(wf.WFWorkflowInputContentItemClasses, ['WFURLContentItem', 'WFSafariWebPageContentItem', 'WFStringContentItem']);
    assert.equal(wf.WFWorkflowNoInputBehavior, undefined, 'no input continues');
  }
  for (const kind of Object.keys(SHORTCUTS)) {
    const wf = buildWorkflow(kind);
    const [q] = wf.WFWorkflowImportQuestions;
    const target = wf.WFWorkflowActions[q.ActionIndex];
    assert.equal(target.WFWorkflowActionIdentifier, 'is.workflow.actions.gettext');
    assert.ok(q.ParameterKey in target.WFWorkflowActionParameters);
    assert.equal(q.DefaultValue, SAMPLE_ORIGIN);
  }
});

test('conditionals are balanced and each group has one start and one end', () => {
  for (const kind of Object.keys(SHORTCUTS)) {
    const stack = [];
    const groups = new Map();
    for (const a of buildWorkflow(kind).WFWorkflowActions) {
      if (!a.WFWorkflowActionIdentifier.endsWith('.conditional')) continue;
      const p = a.WFWorkflowActionParameters;
      const g = groups.get(p.GroupingIdentifier) || [];
      g.push(p.WFControlFlowMode); groups.set(p.GroupingIdentifier, g);
      if (p.WFControlFlowMode === FLOW.START) stack.push(p.GroupingIdentifier);
      else if (p.WFControlFlowMode === FLOW.END) assert.equal(stack.pop(), p.GroupingIdentifier);
      else assert.equal(stack[stack.length - 1], p.GroupingIdentifier);
    }
    assert.equal(stack.length, 0);
    for (const modes of groups.values()) {
      assert.equal(modes[0], FLOW.START);
      assert.equal(modes[modes.length - 1], FLOW.END);
    }
  }
});

test('every action output reference points to an earlier action with that UUID', () => {
  for (const kind of Object.keys(SHORTCUTS)) {
    const seen = new Set();
    const vars = new Set();
    for (const a of buildWorkflow(kind).WFWorkflowActions) {
      const p = a.WFWorkflowActionParameters;
      for (const r of refs(p)) {
        if (r.Type === 'ActionOutput') assert.ok(seen.has(r.OutputUUID), `${kind}: ${r.OutputName} used before it exists`);
        if (r.Type === 'Variable' && r.VariableName) assert.ok(vars.has(r.VariableName), `${kind}: variable ${r.VariableName} used before it is set`);
      }
      if (p.UUID) seen.add(p.UUID);
      if (a.WFWorkflowActionIdentifier.endsWith('.setvariable')) vars.add(p.WFVariableName);
    }
  }
});

test('text token ranges point at placeholder characters', () => {
  for (const kind of Object.keys(SHORTCUTS)) {
    for (const a of buildWorkflow(kind).WFWorkflowActions) {
      const t = a.WFWorkflowActionParameters.WFTextActionText;
      if (!t || typeof t === 'string') continue;
      const chars = [...t.Value.string];
      for (const k of Object.keys(t.Value.attachmentsByRange)) {
        const [, start, len] = /^\{(\d+), (\d+)\}$/.exec(k).map(Number);
        assert.equal(len, 1);
        assert.equal(chars[start], '￼', `${kind}: ${k} in ${JSON.stringify(t.Value.string)}`);
      }
    }
  }
});

test('the hand-off text is <address>/cast#u=<encoded link>, with &a=queue only for the queue Shortcut', () => {
  const last = (kind) => buildWorkflow(kind).WFWorkflowActions.at(-2).WFWorkflowActionParameters.WFTextActionText.Value.string;
  assert.equal(last('cast'), '￼/cast#u=￼');
  assert.equal(last('queue'), '￼/cast#u=￼&a=queue');
  assert.deepEqual(ids(buildWorkflow('remote')), ['gettext', 'text.replace', 'gettext', 'openurl']);
  assert.equal(buildWorkflow('remote').WFWorkflowActions[2].WFWorkflowActionParameters.WFTextActionText.Value.string, '￼/remote');
});

test('Open URLs is used, never Show Web Page (which would keep its own cookies)', () => {
  for (const kind of Object.keys(SHORTCUTS)) {
    const list = ids(buildWorkflow(kind));
    assert.ok(list.includes('openurl'));
    assert.ok(!list.includes('showwebpage'));
  }
});

test('output is deterministic, labelled unsigned and holds no real address', () => {
  for (const kind of Object.keys(SHORTCUTS)) {
    const a = toPlist(buildWorkflow(kind));
    assert.equal(a, toPlist(buildWorkflow(kind)));
    assert.ok(a.includes(UNSIGNED_NOTE));
    assert.ok(!/icloud\.com/i.test(a));
    const hosts = [...a.matchAll(/https?:\/\/([A-Za-z0-9.-]+)/g)].map((m) => m[1]).filter((hst) => hst !== 'www.apple.com');
    assert.ok(hosts.every((hst) => hst === 'cast.home.example'), hosts.join(','));
  }
});

test('the property list writer covers every value type and refuses others', () => {
  const xml = toPlist({ b: false, e: [], d: {}, n: 1.5, i: 2, s: 'a<b&c>', t: true, l: ['x'] });
  assert.match(xml, /<key>b<\/key>\n\t<false\/>/);
  assert.match(xml, /<key>e<\/key>\n\t<array\/>/);
  assert.match(xml, /<key>d<\/key>\n\t<dict\/>/);
  assert.match(xml, /<real>1\.5<\/real>/);
  assert.match(xml, /<integer>2<\/integer>/);
  assert.match(xml, /<string>a&lt;b&amp;c&gt;<\/string>/);
  assert.match(xml, /<array>\n\t\t<string>x<\/string>\n\t<\/array>/);
  assert.throws(() => toPlist({ x: null }), /Unsupported value: null/);
  assert.throws(() => toPlist({ x: undefined }), /Unsupported value/);
  assert.throws(() => buildWorkflow('airplay'), /Unknown Shortcut: airplay/);
});
