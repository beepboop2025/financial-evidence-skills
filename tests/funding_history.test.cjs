const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = readFileSync(path.join(__dirname, '../docs/funding/funding.js'), 'utf8');

function page() {
  const elements = new Map();
  const requests = [];
  function element() {
    return {
      value: '', children: [], classList: {toggle() {}},
      listeners: {},
      addEventListener(type, listener) { this.listeners[type] = listener; },
      append(child) { this.children.push(child); },
      replaceChildren(...children) { this.children = children; },
      get firstChild() { return this.children[0]; },
    };
  }
  function get(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  function fetch(url, options) {
    return new Promise((resolve, reject) => {
      requests.push({
        url: new URL(url), timeout: options.signal, reject,
        answer(data) { resolve({ok: true, json: async () => data}); },
      });
    });
  }
  vm.runInNewContext(script, {
    document: {getElementById: get, createElement: element, addEventListener() {}},
    fetch, URLSearchParams, AbortSignal: {timeout(ms) { return ms; }},
    location: {search: '?operator=1'}, setInterval() {},
  });
  return {get, requests: pathname => requests.filter(r => r.url.pathname.endsWith(pathname))};
}

const history = {packets: ['a','b'].map((packet_id) => ({
  packet_id, archived_at: '2026-12-03T10:00:00Z', review_asof: '2026-12-02',
})), packet_count: 2, first_archived_at: '2026-12-03T10:00:00Z'};
const flush = () => new Promise(resolve => setImmediate(resolve));

test('a slow history query can be retried with no cutoff and a stale reply is ignored', async () => {
  const ui = page();
  const first = ui.requests('/history')[0];
  assert.ok(first.timeout > ui.requests('/latest')[0].timeout);
  ui.get('as-of').value = '2026-12-02T12:00';
  ui.get('query-history').listeners.click();
  const dated = ui.requests('/history')[1];
  assert.equal(dated.url.searchParams.get('as_of'), '2026-12-02T12:00:00Z');
  dated.reject(new Error('timed out'));
  await flush();
  assert.match(ui.get('history-status').textContent, /retry/);
  assert.equal(ui.get('compare').disabled, true);
  ui.get('as-of').value = '';
  ui.get('query-history').listeners.click();
  const retry = ui.requests('/history')[2];
  assert.equal(retry.url.search, '');
  retry.answer(history);
  await flush();
  first.answer({...history, packets: [], packet_count: 0});
  await flush();
  assert.equal(ui.get('before').children.length, 2);
  assert.equal(ui.get('compare').disabled, false);
});

test('changing either packet clears the old comparison and rejects its pending response', async () => {
  const ui = page();
  ui.requests('/history')[0].answer(history);
  await flush();
  ui.get('before').value = 'a';
  ui.get('after').value = 'b';
  const first = ui.get('compare').listeners.click();
  ui.requests('/compare')[0].answer({changes: []});
  await first;
  assert.match(ui.get('comparison-status').textContent, /No input values/);
  ui.get('after').listeners.change();
  assert.deepEqual(ui.get('comparison').children, []);
  assert.equal(ui.get('comparison-status').textContent, '');
  const pending = ui.get('compare').listeners.click();
  ui.get('before').value = 'b';
  ui.get('before').listeners.change();
  ui.requests('/compare')[1].answer({changes: []});
  await pending;
  assert.deepEqual(ui.get('comparison').children, []);
  assert.equal(ui.get('comparison-status').textContent, '');
});
