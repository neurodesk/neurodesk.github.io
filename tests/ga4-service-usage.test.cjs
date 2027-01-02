const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.textContent = '';
  }
  append(child) {
    this.children.push(child);
  }
}

async function render(data, dataset, fetchImpl) {
  const block = new Element('div');
  block.dataset = { ga4ServiceUsageUrl: '/data/user-metrics.json', ...dataset };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../public/js/ga4-service-usage.js'), 'utf8'), {
    document: {
      readyState: 'complete',
      querySelectorAll: () => [block],
      createElement: (tag) => new Element(tag)
    },
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => data }))
  });
  await new Promise(setImmediate);
  return block;
}

function descendants(element, tag) {
  return element.children.flatMap((child) => [
    ...(child.tag === tag ? [child] : []),
    ...descendants(child, tag)
  ]);
}

const segments = [
  { id: 'play-america', name: 'Play US', totalUsers: 25 },
  { id: 'webapp-sct', name: 'Spinal Cord Toolbox', totalUsers: 42 },
  { id: 'webapp-new-tool', name: 'New tool', totalUsers: 0 },
  { id: 'neurodeskedu', name: 'NeurodeskEDU', totalUsers: 55 }
];

test('webapp prefix renders every app including new zero-usage entries', async () => {
  const block = await render({ segments }, { ga4ServiceUsageIdPrefix: 'webapp-' });
  const rows = descendants(descendants(block, 'tbody')[0], 'tr');
  assert.deepEqual(rows.map((row) => row.children[0].textContent), ['Spinal Cord Toolbox', 'New tool']);
  assert.deepEqual(rows.map((row) => row.children[1].textContent), ['42', '0']);
});

test('explicit service ids preserve EDU and Play selection order', async () => {
  const block = await render({ segments }, { ga4ServiceUsageIds: 'neurodeskedu,play-america' });
  const rows = descendants(descendants(block, 'tbody')[0], 'tr');
  assert.deepEqual(rows.map((row) => row.children[0].textContent), ['NeurodeskEDU', 'Play US']);
});

test('unavailable and missing webapp data have explicit status', async () => {
  for (const data of [{ unavailable: true, segments }, { segments: [segments[0]] }]) {
    const block = await render(data, { ga4ServiceUsageIdPrefix: 'webapp-' });
    assert.equal(descendants(block, 'table').length, 0);
    assert.match(descendants(block, 'span')[0].textContent, /not available|not configured/);
  }
});

test('non-https segment URLs are rendered as plain text instead of links', async () => {
  const block = await render({
    segments: [
      { id: 'webapp-good', name: 'Good', url: 'https://webapps.neurodesk.org/good/', totalUsers: 10 },
      { id: 'webapp-js', name: 'BadJS', url: 'javascript:alert(1)', totalUsers: 5 },
      { id: 'webapp-http', name: 'BadHTTP', url: 'http://example.com/', totalUsers: 2 }
    ]
  }, { ga4ServiceUsageIdPrefix: 'webapp-' });
  const links = descendants(block, 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, 'https://webapps.neurodesk.org/good/');
  assert.equal(links[0].textContent, 'Good');
});

test('failed fetch renders error status without table', async () => {
  for (const fetchImpl of [
    async () => ({ ok: false, status: 503 }),
    async () => { throw new Error('network down'); }
  ]) {
    const block = await render(null, { ga4ServiceUsageIdPrefix: 'webapp-' }, fetchImpl);
    assert.equal(descendants(block, 'table').length, 0);
    assert.equal(descendants(block, 'span')[0].textContent, 'Service usage statistics could not be loaded.');
  }
});

test('intro appends tracking start dates and table renders period users', async () => {
  const block = await render({
    periodDays: 14,
    segments: [
      { id: 'neurodeskedu', name: 'NeurodeskEDU', totalUsers: 55, periodUsers: 12, trackingStartDate: '2026-07-14' },
      { id: 'play-america', name: 'Play US', totalUsers: 25, periodUsers: 4, trackingStartDate: null }
    ]
  }, {
    ga4ServiceUsageIds: 'neurodeskedu,play-america',
    ga4ServiceUsageIntro: 'Hosted services.'
  });
  const intro = descendants(block, 'p')[0].textContent;
  assert.match(intro, /^Hosted services\. Tracking started: NeurodeskEDU: .*2026.*; Play US: not yet recorded\.$/);
  const headers = descendants(descendants(block, 'thead')[0], 'th').map((th) => th.textContent);
  assert.deepEqual(headers, ['Service', 'Users to date', 'Users (14 days)']);
  const rows = descendants(descendants(block, 'tbody')[0], 'tr');
  assert.deepEqual(rows.map((row) => row.children[2].textContent), ['12', '4']);
});

test('metrics page selects catalog apps by prefix', () => {
  const page = fs.readFileSync(path.join(__dirname, '../src/content/docs/overview/metrics.mdx'), 'utf8');
  assert.match(page, /data-ga4-service-usage-id-prefix="webapp-"/);
  assert.doesNotMatch(page, /data-ga4-service-usage-ids="webapp-/);
});
