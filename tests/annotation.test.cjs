'use strict';

// Synthetic Figma Plugin API evidence only. This harness does not establish
// execution in a real Figma host or native document persistence.
const test = require('node:test');
const assert = require('node:assert/strict');
const { createFigmaRuntime } = require('../plugin/runtime.js');
const { createSyntheticFigma } = require('./support/synthetic_figma.cjs');

const INSTANCE = 'synthetic-plugin-instance';
const NOW = 1800000000000;

function createHarness(options) {
  const h = createSyntheticFigma(options);
  h.runtime = createFigmaRuntime(h.api, { instanceId: h.instanceId, now: h.now });
  return h;
}

function params(extra = {}, marker = null) {
  return {
    expected_plugin_instance: INSTANCE,
    page_id: '0:1',
    document_marker: marker,
    deadline_ms: NOW + 10000,
    ...extra,
  };
}

function assertError(result, code) {
  assert.equal(result.ok, false);
  assert.equal(result.error, code);
}

async function initialized() {
  const h = createHarness();
  await h.runtime.initialize();
  return h;
}

test('synthetic: annotation.set stores Markdown and creates a marker once', async () => {
  const h = await initialized();
  const result = await h.runtime.dispatch('annotation.set', params({
    operation_id: 'op1', node_id: h.frame.id, key: 'review', markdown: '**Fix padding**',
  }));
  assert.equal(result.ok, true);
  assert.equal(result.document.marker, INSTANCE);
  assert.deepEqual(result.data.receipt, {
    schema_version: 1, operation_id: 'op1', stage: 'complete', mutation_attempted: true,
    completed_steps: 2, applied_node_ids: [h.frame.id], failed_node_ids: [], skipped_node_ids: [],
  });
  assert.deepEqual(result.data.annotations, [{ node_id: h.frame.id, key: 'review', created: true }]);
  assert.equal(result.data.applied_count, 1);
  assert.equal(h.marker(), INSTANCE);
  assert.equal(h.writes.filter(write => write[0] === 'setPluginData').length, 1);
});

test('synthetic: annotation.read returns stored Markdown and updates on repeated key', async () => {
  const h = await initialized();
  await h.runtime.dispatch('annotation.set', params({
    operation_id: 'op1', node_id: h.frame.id, key: 'review', markdown: 'first',
  }));
  const updated = await h.runtime.dispatch('annotation.set', params({
    operation_id: 'op2', node_id: h.frame.id, key: 'review', markdown: 'second',
  }, INSTANCE));
  assert.equal(updated.data.annotations[0].created, false);
  const read = await h.runtime.dispatch('annotation.read', params({ node_ids: [h.frame.id] }, INSTANCE));
  assert.deepEqual(read.data, {
    annotations: [{
      node_id: h.frame.id,
      annotations: [{ key: 'review', markdown: 'second', created_at: null, updated_at: null }],
    }],
    count: 1,
  });
});

test('synthetic: annotation.set_multiple writes bounded items in one operation', async () => {
  const h = await initialized();
  const second = h.makeNode({ parent: h.page, name: 'Second' });
  const result = await h.runtime.dispatch('annotation.set_multiple', params({
    operation_id: 'op3',
    annotations: [
      { node_id: h.frame.id, key: 'a', markdown: 'A' },
      { node_id: second.id, key: 'b', markdown: 'B' },
    ],
  }));
  assert.equal(result.ok, true);
  assert.equal(result.data.applied_count, 2);
  assert.deepEqual(result.data.receipt.applied_node_ids, [h.frame.id, second.id]);
  const read = await h.runtime.dispatch('annotation.read', params({
    node_ids: [h.frame.id, second.id],
  }, INSTANCE));
  assert.equal(read.data.count, 2);
});

test('synthetic: text.set replaces characters and text.scan observes them', async () => {
  const h = await initialized();
  const text = h.makeNode({ parent: h.page, type: 'TEXT', name: 'Label', characters: 'Hello' });
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'op4', node_id: text.id, characters: 'Bonjour',
  }));
  assert.equal(result.ok, true);
  assert.deepEqual(result.data.changes, [{ node_id: text.id, characters: 'Bonjour' }]);
  assert.equal(h.nodes.get(text.id).characters, 'Bonjour');
  const scan = await h.runtime.dispatch('text.scan', params({}, INSTANCE));
  assert.deepEqual(scan.data.nodes, [{
    id: text.id, name: 'Label', characters: 'Bonjour',
    characters_length: 7, characters_truncated: false,
  }]);
});

test('synthetic: text.scan paginates large designs with a cursor', async () => {
  const h = await initialized();
  for (let index = 0; index < 5; index += 1) {
    h.makeNode({ parent: h.page, type: 'TEXT', name: `T${index}`, characters: `v${index}` });
  }
  const first = await h.runtime.dispatch('text.scan', params({ limit: 2 }));
  assert.equal(first.data.nodes.length, 2);
  assert.equal(first.data.truncated, true);
  assert.equal(first.data.next_cursor, '2');
  const second = await h.runtime.dispatch('text.scan', params({ limit: 2, cursor: '2' }));
  assert.equal(second.data.nodes.length, 2);
  assert.equal(second.data.next_cursor, '4');
  const last = await h.runtime.dispatch('text.scan', params({ limit: 2, cursor: '4' }));
  assert.equal(last.data.nodes.length, 1);
  assert.equal(last.data.next_cursor, null);
  assert.equal(last.data.truncated, false);
});

test('synthetic: text.set_multiple batch-replaces bounded nodes', async () => {
  const h = await initialized();
  const a = h.makeNode({ parent: h.page, type: 'TEXT', name: 'A', characters: 'a' });
  const b = h.makeNode({ parent: h.page, type: 'TEXT', name: 'B', characters: 'b' });
  const result = await h.runtime.dispatch('text.set_multiple', params({
    operation_id: 'op5',
    changes: [
      { node_id: a.id, characters: 'A1' },
      { node_id: b.id, characters: 'B1' },
    ],
  }));
  assert.equal(result.ok, true);
  assert.equal(result.data.applied_count, 2);
  assert.equal(h.nodes.get(a.id).characters, 'A1');
  assert.equal(h.nodes.get(b.id).characters, 'B1');
});

test('synthetic: invalid collaboration arguments never reach the plugin', async (t) => {
  const cases = [
    ['annotation.set missing key', 'annotation.set', { operation_id: 'op1', node_id: '1:1', markdown: 'x' }],
    ['annotation.set prototype key', 'annotation.set', { operation_id: 'op1', node_id: '1:1', key: '__proto__', markdown: 'x' }],
    ['annotation.set long markdown', 'annotation.set', { operation_id: 'op1', node_id: '1:1', key: 'a', markdown: 'x'.repeat(8193) }],
    ['annotation.read empty', 'annotation.read', { node_ids: [] }],
    ['text.set long characters', 'text.set', { operation_id: 'op2', node_id: '1:99', characters: 'x'.repeat(8193) }],
    ['text.scan bad limit', 'text.scan', { limit: 201 }],
    ['text.scan bad cursor', 'text.scan', { cursor: '../secret' }],
  ];
  for (const [label, method, fields] of cases) {
    await t.test(label, async () => {
      const h = await initialized();
      h.makeNode({ parent: h.page, type: 'TEXT', characters: 'hello' });
      assertError(await h.runtime.dispatch(method, params(fields)), 'invalid_arguments');
      assert.deepEqual(h.writes, []);
    });
  }
});

test('synthetic: text.set loads the node font before writing characters', async () => {
  const h = await initialized();
  const text = h.makeNode({ parent: h.page, type: 'TEXT', name: 'Label', characters: 'Hi',
    fontName: { family: 'Inter', style: 'Bold' } });
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'op4', node_id: text.id, characters: 'Bonjour',
  }));
  assert.equal(result.ok, true);
  assert.ok(h.calls.some(call => call[0] === 'loadFontAsync' && call[1] === 'Inter|Bold'));
  assert.equal(h.nodes.get(text.id).characters, 'Bonjour');
});

test('synthetic: text.set_multiple loads each font and fails truthfully if a font cannot load', async () => {
  const h = await initialized();
  const a = h.makeNode({ parent: h.page, type: 'TEXT', characters: 'a',
    fontName: { family: 'Inter', style: 'Bold' } });
  const b = h.makeNode({ parent: h.page, type: 'TEXT', characters: 'b',
    fontName: { family: 'Serif', style: 'Italic' } });
  h.hooks.loadFont = async (font) => {
    if (font.family === 'Serif') throw new Error('synthetic_font_failure');
  };
  const result = await h.runtime.dispatch('text.set_multiple', params({
    operation_id: 'op5', changes: [
      { node_id: a.id, characters: 'A' }, { node_id: b.id, characters: 'B' },
    ],
  }));
  assert.equal(result.ok, false);
  assert.equal(result.receipt.operation_id, 'op5');
  assert.equal(result.receipt.mutation_attempted, true);
  assert.deepEqual(result.receipt.applied_node_ids, []);
  assert.equal(h.writes.filter(write => write[0] === 'set' && write[2] === 'characters').length, 0);
});

test('synthetic: mixed-font text loads every font before writing characters', async () => {
  const h = await initialized();
  const fonts = [
    { family: 'Inter', style: 'Bold' },
    { family: 'Serif', style: 'Italic' },
  ];
  const text = h.makeNode({
    parent: h.page, type: 'TEXT', characters: 'Hi', fontRanges: fonts,
  });
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'opFont1', node_id: text.id, characters: 'Bonjour',
  }));
  assert.equal(result.ok, true);
  for (const font of fonts) {
    assert.ok(h.calls.some(call => call[0] === 'loadFontAsync' &&
      call[1] === font.family + '|' + font.style));
  }
  assert.equal(h.nodes.get(text.id).characters, 'Bonjour');
});

test('synthetic: mixed-font text fails truthfully when a listed font cannot load', async () => {
  const h = await initialized();
  const fonts = [
    { family: 'Inter', style: 'Bold' },
    { family: 'Serif', style: 'Italic' },
  ];
  const text = h.makeNode({
    parent: h.page, type: 'TEXT', characters: 'Hi', fontRanges: fonts,
  });
  h.hooks.loadFont = async (font) => {
    if (font.family === 'Serif') throw new Error('synthetic_font_failure');
  };
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'opFont2', node_id: text.id, characters: 'Bonjour',
  }));
  assert.equal(result.ok, false);
  assert.equal(result.receipt.applied_node_ids.length, 0);
  assert.equal(h.nodes.get(text.id).characters, 'Hi');
});

test('synthetic: applied ID is recorded when a post-write metadata step fails', async () => {
  const h = await initialized();
  const text = h.makeNode({ parent: h.page, type: 'TEXT', name: 'Label', characters: 'Hi' });
  // Let the metadata write (TEXT_TAG) fail by making setPluginData throw for it.
  const original = text.setPluginData;
  text.setPluginData = (key, value) => {
    if (key === 'dcc_mcp_text_edits') throw new Error('synthetic_metadata_failure');
    return original(key, value);
  };
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'opApplied1', node_id: text.id, characters: 'Changed',
  }));
  assert.equal(result.ok, false);
  assert.equal(result.receipt.applied_node_ids.length, 1);
  assert.equal(result.receipt.applied_node_ids[0], text.id);
  assert.equal(h.nodes.get(text.id).characters, 'Changed');
});

test('synthetic: emoji characters are counted in UTF-16 units consistently', async () => {
  const h = await initialized();
  const emoji = '😀';
  const text = h.makeNode({ parent: h.page, type: 'TEXT', characters: emoji });
  const scan = await h.runtime.dispatch('text.scan', params({}));
  assert.equal(scan.data.nodes[0].characters_length, 2);
  assert.equal(scan.data.nodes[0].characters_truncated, false);
  const write = await h.runtime.dispatch('text.set', params({
    operation_id: 'op4', node_id: text.id, characters: emoji.repeat(4096),
  }));
  assert.equal(write.ok, true);
  assert.equal(write.data.changes[0].characters.length, 8192);
});

test('synthetic: scan shrinks pages to fit the transport budget and keeps advancing', async () => {
  const h = await initialized();
  const big = '中'.repeat(8192); // 3-byte CJK units push a 200-node page over 2 MiB
  for (let i = 0; i < 300; i += 1) {
    h.makeNode({ parent: h.page, type: 'TEXT', name: `T${i}`, characters: big });
  }
  let cursor = undefined;
  let pages = 0;
  const seen = new Set();
  while (cursor !== null && pages < 40) {
    const extra = { limit: 200 };
    if (cursor !== undefined) extra.cursor = cursor;
    const result = await h.runtime.dispatch('text.scan', params(extra));
    assert.equal(result.ok, true);
    assert.ok(result.data.nodes.length > 0);
    assert.ok(result.data.nodes.length <= 200);
    for (const node of result.data.nodes) {
      assert.ok(!seen.has(node.id));
      seen.add(node.id);
    }
    if (result.data.next_cursor !== null) {
      assert.ok(Number(result.data.next_cursor) > Number(cursor || 0));
      assert.ok(Number(result.data.next_cursor) < 4096);
    }
    cursor = result.data.next_cursor;
    pages += 1;
  }
  assert.equal(cursor, null);
  assert.equal(seen.size, 300);
});

test('synthetic: scan at the node cap never emits an unusable cursor', async () => {
  const h = await initialized();
  // Deterministic synthetic cap simulation: 4096 text nodes, one page.
  for (let i = 0; i < 4096; i += 1) {
    h.makeNode({ parent: h.page, type: 'TEXT', name: `T${i}`, characters: 'x' });
  }
  const result = await h.runtime.dispatch('text.scan', params({ limit: 200 }));
  assert.equal(result.ok, true);
  const cursor = result.data.next_cursor;
  assert.ok(cursor === null || Number(cursor) < 4096);
});

test('synthetic: oversized projected response is rejected before any write', async () => {
  const h = await initialized();
  // Double quotes are escaped to two bytes in JSON, so the echoed response
  // approaches the bridge limit. 256 nodes x 4060 quotes keeps the request
  // under the input budget while the projected response exceeds it.
  const changes = [];
  for (let i = 0; i < 256; i += 1) {
    const node = h.makeNode({ parent: h.page, type: 'TEXT', name: `T${i}`, characters: 'x' });
    changes.push({ node_id: node.id, characters: '"'.repeat(4060) });
  }
  const result = await h.runtime.dispatch('text.set_multiple', params({
    operation_id: 'opBudget1', changes,
  }));
  assert.equal(result.ok, false);
  assert.equal(result.error, 'invalid_arguments');
  assert.ok(!h.marker());
  assert.equal(h.writes.filter(write => write[0] === 'set' && write[2] === 'characters').length, 0);
});

test('synthetic: scan truncation never leaves an unpaired surrogate', async () => {
  const h = await initialized();
  // One BMP char offsets the emoji so the 8192nd code unit lands on a high
  // surrogate; a plain slice would cut an emoji in half.
  const text = h.makeNode({
    parent: h.page, type: 'TEXT', name: 'Emoji', characters: 'A' + '😀'.repeat(5000),
  });
  const result = await h.runtime.dispatch('text.scan', params({ limit: 10 }));
  assert.equal(result.ok, true);
  const node = result.data.nodes.find(item => item.id === text.id);
  assert.equal(node.characters_truncated, true);
  assert.equal(node.characters_length, 1 + 10000);
  // No unpaired surrogate survives in the truncated characters.
  assert.deepEqual(Array.from(node.characters).length, 1 + 4095);
  for (let i = 0; i < node.characters.length; i += 1) {
    const code = node.characters.charCodeAt(i);
    if (code >= 0xD800 && code <= 0xDBFF) {
      const next = node.characters.charCodeAt(i + 1);
      assert.ok(next >= 0xDC00 && next <= 0xDFFF);
      i += 1;
    } else {
      assert.ok(!(code >= 0xDC00 && code <= 0xDFFF));
    }
  }
});

test('synthetic: text.set on a non-TEXT node fails without writing characters', async () => {
  const h = await initialized();
  const result = await h.runtime.dispatch('text.set', params({
    operation_id: 'op2', node_id: h.frame.id, characters: 'x',
  }));
  assertError(result, 'invalid_arguments');
  assert.equal(h.writes.filter(write => write[0] === 'set' && write[2] === 'characters').length, 0);
});

test('synthetic: write receipts survive a scope failure after mutation', async () => {
  const h = await initialized();
  h.hooks.mutation = (write) => {
    if (write[0] === 'setPluginData' && write[1] === 'dcc_mcp_document_id') h.figma.currentPage = h.otherPage;
  };
  const result = await h.runtime.dispatch('annotation.set', params({
    operation_id: 'op1', node_id: h.frame.id, key: 'review', markdown: 'x',
  }));
  assertError(result, 'scope_mismatch');
  assert.equal(result.receipt.operation_id, 'op1');
  assert.equal(result.receipt.mutation_attempted, true);
});

test('synthetic: changing scope before a write fails without document writes', async (t) => {
  for (const change of ['page', 'marker', 'deadline', 'closed']) {
    await t.test(change, async () => {
      const h = await initialized();
      const overrides = {};
      if (change === 'page') overrides.page_id = '0:2';
      if (change === 'marker') overrides.document_marker = 'other';
      if (change === 'deadline') overrides.deadline_ms = NOW - 1;
      if (change === 'closed') h.runtime.close();
      const code = change === 'deadline' ? 'deadline_exceeded'
        : change === 'closed' ? 'stale_instance' : 'scope_mismatch';
      assertError(await h.runtime.dispatch('annotation.set', params({
        operation_id: 'op1', node_id: h.frame.id, key: 'review', markdown: 'x', ...overrides,
      })), code);
      assert.deepEqual(h.writes, []);
    });
  }
});
