import assert from 'node:assert/strict';
import test from 'node:test';
import { existsSync } from 'node:fs';
import { publicSearchConfig, transformResultUrl } from '../src/lib/search.ts';

test('canonical-origin results become root-relative links that keep query and hash', () => {
  assert.equal(
    transformResultUrl('https://hermesagent.com/docs/user-guide/cli?x=1#setup'),
    '/docs/user-guide/cli?x=1#setup',
  );
  assert.equal(transformResultUrl('https://hermesagent.com/docs/skills/'), '/docs/skills/');
});

test('results indexed under the pre-cutover host still open', () => {
  assert.equal(
    transformResultUrl('https://hermes-agent.nousresearch.com/docs/user-guide/cli#setup'),
    '/docs/user-guide/cli#setup',
  );
});

test('search results reject foreign, malformed and non-docs destinations', () => {
  for (const url of [
    'https://example.com/path?a=1#b', 'not a url', 'javascript:alert(1)',
    'data:text/html,unsafe', '//example.com/path',
    'https://hermesagent.com/docsite/page',
    'https://hermesagent.com/private',
  ]) assert.equal(transformResultUrl(url), null, url);
});

test("static export uses packaged public search config when env is absent", () => {
  const saved = [process.env.NEXT_PUBLIC_ALGOLIA_APP_ID, process.env.NEXT_PUBLIC_ALGOLIA_SEARCH_KEY];
  delete process.env.NEXT_PUBLIC_ALGOLIA_APP_ID;
  delete process.env.NEXT_PUBLIC_ALGOLIA_SEARCH_KEY;
  try {
    const config = publicSearchConfig();
    assert.ok(existsSync(new URL("../src/lib/search-config.json", import.meta.url)));
    assert.ok(!existsSync(new URL("../public/search-config.json", import.meta.url)));
    assert.ok(config.appId);
    assert.ok(config.apiKey);
    assert.equal(typeof config.indexName, "string");
    assert.ok(config.indexName);
  } finally {
    if (saved[0] === undefined) delete process.env.NEXT_PUBLIC_ALGOLIA_APP_ID;
    else process.env.NEXT_PUBLIC_ALGOLIA_APP_ID = saved[0];
    if (saved[1] === undefined) delete process.env.NEXT_PUBLIC_ALGOLIA_SEARCH_KEY;
    else process.env.NEXT_PUBLIC_ALGOLIA_SEARCH_KEY = saved[1];
  }
});
