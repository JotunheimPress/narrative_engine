/**
 * Headless tests for the Quests panel in static/js/app.js.
 *
 * Written after shipping a bug no other test could catch: `loadQuestsPanel`
 * was gated on the same `busy` flag that the operations calling it had set, so
 * a *successful* world generation left the panel showing "Furnishing the
 * world…" forever. The request returned 200; the UI simply never refreshed.
 *
 * Rather than stand up a browser, this slices the panel section out of app.js
 * and runs it against a small fake DOM. That is enough to exercise the part
 * that was wrong: busy-state bookkeeping and what ends up rendered.
 *
 *     node rhapsode/tests/js/quests_panel_test.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const APP = process.env.APP_JS ||
  path.join(__dirname, '..', '..', '..', 'static', 'js', 'app.js');
const MARKER = '// NARRATIVE ENGINE — QUESTS PANEL';

// ---------------------------------------------------------------- fake DOM
function makeEl(id) {
  const classes = new Set();
  // In a real element these two are views of the same content: writing either
  // one replaces whatever the other held. Keeping them independent let a stale
  // textContent linger behind fresh innerHTML and masked what the user sees.
  let content = '';
  const el = {
    id,
    get textContent() { return content; },
    set textContent(v) { content = String(v); },
    get innerHTML() { return content; },
    set innerHTML(v) { content = String(v); },
    disabled: false,
    children: [],
    classList: {
      add: c => classes.add(c),
      remove: c => classes.delete(c),
      contains: c => classes.has(c),
      toggle: (c, on) => (on === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c))
                                           : (on ? classes.add(c) : classes.delete(c))),
    },
    appendChild(child) { this.children.push(child); },
    querySelectorAll: () => [],
    addEventListener() {},
  };
  return el;
}

function buildSandbox({ world, givers, arc, postImpl }) {
  const els = {};
  const el = id => (els[id] = els[id] || makeEl(id));
  ['world-summary', 'questgiver-list', 'arc-view', 'quests-empty', 'quests-body',
   'arc-title', 'arc-skeleton', 'arc-current'].forEach(el);

  const buttons = [makeEl('btn-generate-world'), makeEl('btn-refresh-quests')];
  const calls = [];

  const sandbox = {
    console,
    state: {
      sessionId: 'sess-1',
      session: { id: 'sess-1', scenario: { name: 'S' } },
    },
    $: sel => el(sel.replace('#', '')),
    $$: sel => (sel.includes('button') ? buttons : []),
    escHtml: s => String(s).replace(/[&<>"]/g, c =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])),
    api: {
      get: async p => {
        calls.push(`GET ${p}`);
        if (p.endsWith('/world')) return world;
        if (p.endsWith('/quest-givers')) return givers;
        if (p.includes('/arcs/')) return arc;
        return {};
      },
      post: async (p, b) => { calls.push(`POST ${p}`); return postImpl(p, b); },
      del: async p => { calls.push(`DELETE ${p}`); return { ok: true }; },
      getSession: async () => sandbox.state.session,
    },
    loadRelationships: async () => { calls.push('loadRelationships'); },
    alert: m => calls.push(`alert: ${m}`),
    confirm: () => true,
    prompt: () => 'because',
    document: {
      querySelector: () => makeEl('nav'),
      createElement: tag => makeEl(tag),
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);

  const source = fs.readFileSync(APP, 'utf8');
  const idx = source.indexOf(MARKER);
  if (idx === -1) throw new Error(`marker not found in ${APP}`);
  vm.runInContext(source.slice(idx), sandbox);

  return { sandbox, els, buttons, calls, summary: () => els['world-summary'] };
}

const WORLD = {
  catalog_id: 'scenario.x', authored: true, gaps: [],
  locations: [{ id: 'loc.a', name: 'A' }, { id: 'loc.b', name: 'B' }],
  npcs: [{ id: 'npc.m', name: 'Mira' }], creatures: [{ id: 'cre.x', name: 'x' }],
  items: [{ id: 'item.y', name: 'y' }], factions: [],
};
const GIVERS = [{ character_id: 'c1', npc_id: 'npc.m', name: 'Mira', ready: true,
                  missing: [], arc_id: null, arc_status: null }];

// ------------------------------------------------------------------- tests
let failures = 0;
function test(name, fn) {
  return Promise.resolve()
    .then(fn)
    .then(() => console.log(`  ok   ${name}`))
    .catch(e => { failures++; console.log(`  FAIL ${name}\n       ${e.message}`); });
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

(async () => {
  console.log('quests panel');

  await test('a successful furnish replaces the progress label', async () => {
    const h = buildSandbox({
      world: WORLD, givers: GIVERS, arc: null,
      postImpl: async () => ({ ok: true, counts: {}, gaps: [], warnings: [] }),
    });
    h.sandbox.state.quests.world = { ...WORLD, authored: false, gaps: ['x'] };
    await h.sandbox.generateWorld();
    const shown = h.summary().innerHTML;
    assert(!shown.includes('Furnishing'),
      `panel still shows the progress label: ${shown.slice(0, 80)}`);
    assert(shown.includes('places'), `panel did not render the world: ${shown.slice(0, 80)}`);
  });

  await test('buttons are re-enabled after a successful furnish', async () => {
    const h = buildSandbox({
      world: WORLD, givers: GIVERS, arc: null,
      postImpl: async () => ({ ok: true, counts: {}, gaps: [], warnings: [] }),
    });
    await h.sandbox.generateWorld();
    assert(h.buttons.every(b => !b.disabled), 'buttons left disabled');
    assert(h.sandbox.state.quests.busy === 0, `busy left at ${h.sandbox.state.quests.busy}`);
  });

  await test('a failed furnish shows the error and re-enables', async () => {
    const h = buildSandbox({
      world: WORLD, givers: GIVERS, arc: null,
      postImpl: async () => { throw new Error('kobold is down'); },
    });
    await h.sandbox.generateWorld();
    assert(h.summary().innerHTML.includes('kobold is down'),
      `error not shown: ${h.summary().innerHTML}`);
    assert(h.buttons.every(b => !b.disabled), 'buttons left disabled after failure');
  });

  await test('nested busy operations do not re-enable early', async () => {
    const h = buildSandbox({ world: WORLD, givers: GIVERS, arc: null, postImpl: async () => ({}) });
    h.sandbox._questsBusy(true, 'outer');
    h.sandbox._questsBusy(true, 'inner');
    h.sandbox._questsBusy(false);
    assert(h.buttons.every(b => b.disabled),
      'inner completion re-enabled the buttons while the outer op was still running');
    h.sandbox._questsBusy(false);
    assert(h.buttons.every(b => !b.disabled), 'buttons never re-enabled');
  });

  await test('loadQuestsPanel refreshes even while an operation is busy', async () => {
    const h = buildSandbox({ world: WORLD, givers: GIVERS, arc: null, postImpl: async () => ({}) });
    h.sandbox._questsBusy(true, 'working');
    await h.sandbox.loadQuestsPanel();
    assert(h.calls.some(c => c.endsWith('/world')),
      'loadQuestsPanel no-opped while busy — this is the shipped bug');
    h.sandbox._questsBusy(false);
  });

  await test('recording an outcome refreshes the relationship strip', async () => {
    const arc = {
      arc_id: 'a1', name: 'Mira', status: 'active', current_beat: 1, arc_length: 8,
      skeleton: [{ beat: 1, name: 'You', intent: 'i' }], ledger: [], quests: {},
    };
    const h = buildSandbox({
      world: WORLD, givers: GIVERS, arc,
      postImpl: async () => ({ advanced: true, current_beat: 2,
                               relationship_deltas: { trust: 2 } }),
    });
    h.sandbox.state.quests.arc = arc;
    await h.sandbox.recordOutcome('q1', 'completed');
    assert(h.calls.includes('loadRelationships'),
      'a relationship delta did not refresh the strip');
  });

  console.log(failures ? `\n${failures} failing` : '\nall passing');
  process.exit(failures ? 1 : 0);
})();
