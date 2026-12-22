import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { localizedHref, publicHref, canonicalUrl, splitLocalePath, MARKETPLACE_URL } from '../src/lib/urls.ts';

test('framework links include the docs mount and one locale', () => {
  assert.equal(localizedHref('/getting-started/quickstart', 'en'), '/docs/getting-started/quickstart');
  assert.equal(localizedHref('/getting-started/quickstart', 'zh-Hans'), '/docs/zh-Hans/getting-started/quickstart');
  assert.equal(localizedHref('/docs/zh-Hans/getting-started/quickstart', 'en'), '/docs/getting-started/quickstart');
  assert.equal(localizedHref('/docs/skills?source=bundled#install', 'zh-Hans'), '/docs/zh-Hans/skills?source=bundled#install');
});

test('public files and canonical URLs carry exactly one docs mount', () => {
  assert.equal(publicHref('/api/model-catalog.json'), '/docs/api/model-catalog.json');
  assert.equal(publicHref('/docs/api/model-catalog.json'), '/docs/api/model-catalog.json');
  assert.equal(publicHref('/'), '/docs/');
  assert.equal(canonicalUrl('/zh-Hans/user-guide/cli'), 'https://hermesagent.com/docs/zh-Hans/user-guide/cli');
  assert.equal(canonicalUrl('/docs/zh-Hans/user-guide/cli/'), 'https://hermesagent.com/docs/zh-Hans/user-guide/cli');
  // Production serves the slashless form; /x/ answers 308 -> /x at the edge.
  assert.equal(canonicalUrl('/'), 'https://hermesagent.com/docs');
  assert.equal(canonicalUrl('/zh-Hans'), 'https://hermesagent.com/docs/zh-Hans');
  assert.equal(canonicalUrl('/plugins?view=all#install'), 'https://hermesagent.com/docs/plugins?view=all#install');
});

test('outside URLs and document-local fragments are not localized', () => {
  for (const href of ['https://example.com/path', 'mailto:hello@example.com', 'hermes://plugin/install?name=sample', '#setup']) {
    assert.equal(localizedHref(href, 'zh-Hans'), href);
    assert.equal(publicHref(href), href);
  }
});

test('locale parsing respects path segments, queries and the base path', () => {
  assert.deepEqual(splitLocalePath('/docs/zh-Hans/user-guide/cli?x=1#setup'), { locale: 'zh-Hans', path: '/user-guide/cli?x=1#setup' });
  assert.deepEqual(splitLocalePath('/docs/zh-Hans-extra'), { locale: 'en', path: '/zh-Hans-extra' });
  assert.deepEqual(splitLocalePath('/docs'), { locale: 'en', path: '/' });
});

test('the embedded build uses its public mount while canonical and search inputs stay official', () => {
  const source = `
    import { publicHref, canonicalUrl, splitLocalePath } from './src/lib/urls.ts';
    import { transformResultUrl } from './src/lib/search.ts';
    import { pageOpenGraph, siteMetadata } from './src/lib/metadata-defaults.ts';
    import { pageCardHref } from './src/lib/og-card.ts';
    const actual = {
      asset: publicHref('/api/model-catalog.json'),
      officialAsset: publicHref('/docs/api/model-catalog.json'),
      canonical: canonicalUrl('/zh-Hans/user-guide/cli'),
      locale: splitLocalePath('/documentation/zh-Hans/user-guide/cli?x=1#setup'),
      search: transformResultUrl('https://hermesagent.com/docs/user-guide/cli?x=1#setup'),
      searchRoot: transformResultUrl('https://hermesagent.com/docs'),
    };
    const expected = {
      asset: '/documentation/api/model-catalog.json',
      officialAsset: '/documentation/api/model-catalog.json',
      canonical: 'https://hermesagent.com/docs/zh-Hans/user-guide/cli',
      locale: { locale: 'zh-Hans', path: '/user-guide/cli?x=1#setup' },
      search: '/documentation/user-guide/cli?x=1#setup',
      searchRoot: '/documentation',
    };
    assert.deepEqual(actual, expected);
    const graph = pageOpenGraph();
    assert.ok(graph.images[0].url.startsWith('/docs/'));
    assert.ok(graph.videos[0].url.startsWith('https://hermesagent.com/docs/'));
    assert.equal(pageCardHref('/user-guide/desktop', 'Desktop'), '/docs/og/user-guide/desktop/image.png');
    assert.equal(siteMetadata('en').icons.icon, '/documentation/img/favicon.ico');
  `;
  const result = spawnSync(process.execPath, ['--experimental-strip-types', '--input-type=module', '--eval', source], {
    cwd: new URL('..', import.meta.url),
    env: { ...process.env, NEXT_PUBLIC_DOCS_BASE_PATH: '/documentation' },
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
});

test('the skills and plugins catalogs live on the marketplace, not under /docs', () => {
  // Production 308s /docs/skills and /docs/plugins to these URLs at the edge.
  assert.equal(MARKETPLACE_URL.skills, 'https://hermesagent.com/marketplace?kind=skills');
  assert.equal(MARKETPLACE_URL.plugins, 'https://hermesagent.com/marketplace?kind=plugins');
});
