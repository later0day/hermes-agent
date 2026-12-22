import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, existsSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { runInNewContext } from 'node:vm';

import { LEGACY_REDIRECTS, sitemapXml } from '../scripts/postbuild.mjs';

const postbuild = fileURLToPath(new URL('../scripts/postbuild.mjs', import.meta.url));

// Every legacy alias needs its target in the export, so the fixture carries them all.
const englishPages = ['/', ...new Set(Object.values(LEGACY_REDIRECTS))];
const bilingualPages = [...englishPages, ...englishPages.map((route) => '/zh-Hans' + (route === '/' ? '' : route))];

function exportFixture(t, routes = bilingualPages) {
  const appDir = mkdtempSync(path.join(tmpdir(), 'hermes-docs-export-'));
  t.after(() => rmSync(appDir, { recursive: true, force: true }));
  mkdirSync(path.join(appDir, '.next'));
  for (const route of [...routes, '/_not-found']) {
    const file = path.join(appDir, 'out', route, 'index.html');
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, '<!doctype html><html><head><title>Fixture</title></head><body><h1>Fixture</h1></body></html>');
  }
  writeFileSync(path.join(appDir, '.next/prerender-manifest.json'), JSON.stringify({
    version: 4,
    routes: Object.fromEntries([...routes, '/_not-found'].map((route) => [route, {}])),
    dynamicRoutes: {},
    notFoundRoutes: [],
  }));
  return appDir;
}

function runPostbuild(appDir, env = {}) {
  return spawnSync(process.execPath, [postbuild, '--app-dir', appDir], {
    encoding: 'utf8', env: { ...process.env, ...env },
  });
}

test('the sitemap leaves out the search page, which robots.txt disallows', () => {
  const xml = sitemapXml(['/', '/search', '/zh-Hans', '/zh-Hans/search']);
  const locations = [...xml.matchAll(/<loc>(.*?)<\/loc>/g)].map((match) => match[1]);
  assert.deepEqual(locations, ['https://hermesagent.com/docs', 'https://hermesagent.com/docs/zh-Hans']);
});

test('postbuild publishes the exported route set as a public bilingual sitemap', (t) => {
  const appDir = exportFixture(t);
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  const xml = readFileSync(path.join(appDir, 'out/sitemap.xml'), 'utf8');
  const locations = [...xml.matchAll(/<loc>(.*?)<\/loc>/g)].map((match) => match[1]);
  assert.deepEqual(locations.sort(), bilingualPages.map((route) => 'https://hermesagent.com/docs' + (route === '/' ? '' : route)).sort());
  assert.ok(!xml.includes('_not-found'));
  // Production served a sitemap at the zh-Hans root too; keep that URL working.
  assert.equal(readFileSync(path.join(appDir, 'out/zh-Hans/sitemap.xml'), 'utf8'), xml);
  // Next's internal not-found route is not a page: 404.html serves misses.
  assert.ok(!existsSync(path.join(appDir, 'out/_not-found')));
  assert.ok(xml.includes('hreflang="zh-Hans" href="https://hermesagent.com/docs/zh-Hans/getting-started/quickstart"'));
  assert.ok(xml.includes('hreflang="x-default" href="https://hermesagent.com/docs/getting-started/quickstart"'));
});

test('postbuild serves slashless pages from x/index.html and leaves RSC payloads at x.txt', (t) => {
  // Next writes x.html with trailingSlash off; the production edge serves
  // /docs/x from x/index.html and /docs/x.txt (client navigation) verbatim.
  const appDir = exportFixture(t, []);
  const flat = { '/': 'index', '/getting-started/quickstart': 'getting-started/quickstart', '/zh-Hans': 'zh-Hans' };
  for (const [route, base] of Object.entries(flat)) {
    const html = path.join(appDir, 'out', route === '/' ? 'index.html' : base + '.html');
    mkdirSync(path.dirname(html), { recursive: true });
    writeFileSync(html, `<!doctype html><title>${route}</title>`);
    writeFileSync(path.join(appDir, 'out', base + '.txt'), 'RSC');
  }
  // Legacy-alias targets in both locales, so the redirect step has pages to point at.
  const targets = bilingualPages.filter((route) => !(route in flat) && route !== '/zh-Hans/getting-started/quickstart');
  for (const route of [...targets, '/zh-Hans/getting-started/quickstart']) {
    mkdirSync(path.join(appDir, 'out', route), { recursive: true });
    writeFileSync(path.join(appDir, 'out', route, 'index.html'), '<!doctype html>');
  }
  writeFileSync(path.join(appDir, 'out/_not-found.html'), '<!doctype html>');
  writeFileSync(path.join(appDir, 'out/_not-found.txt'), 'RSC');
  writeFileSync(path.join(appDir, '.next/prerender-manifest.json'), JSON.stringify({
    version: 4, dynamicRoutes: {}, notFoundRoutes: [],
    routes: Object.fromEntries([...Object.keys(flat), ...targets, '/zh-Hans/getting-started/quickstart', '/_not-found'].map((route) => [route, {}])),
  }));
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(readFileSync(path.join(appDir, 'out/getting-started/quickstart/index.html'), 'utf8'), '<!doctype html><title>/getting-started/quickstart</title>');
  assert.equal(readFileSync(path.join(appDir, 'out/zh-Hans/index.html'), 'utf8'), '<!doctype html><title>/zh-Hans</title>');
  assert.ok(!existsSync(path.join(appDir, 'out/getting-started/quickstart.html')), 'flat copy would be a second URL');
  assert.ok(existsSync(path.join(appDir, 'out/getting-started/quickstart.txt')));
  assert.ok(existsSync(path.join(appDir, 'out/index.html')) && existsSync(path.join(appDir, 'out/index.txt')));
  for (const leftover of ['_not-found.html', '_not-found.txt']) assert.ok(!existsSync(path.join(appDir, 'out', leftover)), leftover);
  // A second run is a no-op.
  assert.equal(runPostbuild(appDir).status, 0);
});

test('legacy aliases preserve language, preview origin, query and fragment', (t) => {
  const appDir = exportFixture(t);
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  const aliases = {
    '/guides/automation-templates': '/guides/automation-blueprints',
    '/guides/build-a-hermes-plugin': '/developer-guide/plugins',
    '/quickstart': '/getting-started/quickstart',
    '/installation': '/getting-started/installation',
    '/user-guide/skills/bundled/media/media-songsee': '/user-guide/skills/optional/media/media-songsee',
  };
  for (const prefix of ['', '/zh-Hans']) {
    for (const [from, to] of Object.entries(aliases)) {
      const target = '/docs' + prefix + to;
      const aliasFile = path.join(appDir, 'out', prefix + from, 'index.html');
      assert.ok(existsSync(aliasFile), `Missing legacy alias: ${prefix + from}`);
      const html = readFileSync(aliasFile, 'utf8');
      assert.ok(html.includes(`href="https://hermesagent.com${target}"`));
      assert.ok(html.includes(`content="0;url=${target}"`));
      assert.ok(html.includes(`data-redirect="${target}"`));
      const asset = html.match(/<script[^>]+src="([^"]+)"/)[1];
      assert.ok(asset.startsWith('/docs/_next/static/'));
      const script = readFileSync(path.join(appDir, 'out', asset.slice('/docs/'.length)), 'utf8');
      const origin = 'http://127.0.0.1:43123';
      let destination;
      runInNewContext(script, {
        URL,
        document: { currentScript: { dataset: { redirect: target } } },
        window: { location: { origin, search: '?mode=pick&profile=test', hash: '#install', replace: (url) => { destination = url; } } },
      });
      assert.equal(destination, origin + target + '?mode=pick&profile=test#install');
    }
  }
});

test('embedded CSS is rebased before Next hashes and exports its static assets', () => {
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import assert from 'node:assert/strict';
    import { createRequire } from 'node:module';
    import { getPostCssPlugins } from 'next/dist/build/webpack/config/blocks/css/plugins.js';
    const require = createRequire(${JSON.stringify(new URL('../package.json', import.meta.url).href)});
    const postcss = createRequire(require.resolve('next/package.json'))('postcss');
    const plugins = await getPostCssPlugins(${JSON.stringify(fileURLToPath(new URL('..', import.meta.url)))}, [], true);
    const source = ${JSON.stringify(`@font-face{src:url('/docs/fonts/inter.woff2')} .mono{src:url("/docs/fonts/mono.woff2")} .raw{src:url(/docs/fonts/raw.woff2)} .external{src:url(https://hermesagent.com/docs/fonts/external.woff2)}`)};
    const result = await postcss(plugins).process(source, { from: undefined });
    const pluginFactory = require('./scripts/postcss-docs-base-path.cjs');
    const turbopackResult = await postcss([pluginFactory({})]).process(source, { from: undefined });
    assert.equal(turbopackResult.css, result.css);
    assert.ok(result.css.includes("url('/documentation/fonts/inter.woff2')"), result.css);
    assert.ok(result.css.includes('url("/documentation/fonts/mono.woff2")'), result.css);
    assert.ok(result.css.includes('url(/documentation/fonts/raw.woff2)'), result.css);
    assert.ok(result.css.includes('url(https://hermesagent.com/docs/fonts/external.woff2)'), result.css);
  `], { cwd: new URL('..', import.meta.url), encoding: 'utf8', env: { ...process.env, NEXT_PUBLIC_DOCS_BASE_PATH: '/documentation' } });
  assert.equal(result.status, 0, result.stderr);
});

test('embedded postbuild rebases native redirects and preserves compiled CSS and canonical URLs', (t) => {
  const appDir = exportFixture(t);
  const css = path.join(appDir, 'out/_next/static/app.css');
  const compiledCss = '@font-face{src:url(\'/documentation/fonts/inter.woff2\')}';
  mkdirSync(path.dirname(css), { recursive: true });
  writeFileSync(css, compiledCss);

  const result = runPostbuild(appDir, { NEXT_PUBLIC_DOCS_BASE_PATH: '/documentation' });

  assert.equal(result.status, 0, result.stderr);
  const html = readFileSync(path.join(appDir, 'out/quickstart/index.html'), 'utf8');
  assert.ok(html.includes('href="https://hermesagent.com/docs/getting-started/quickstart"'));
  assert.ok(html.includes('content="0;url=/documentation/getting-started/quickstart"'));
  assert.ok(html.includes('data-redirect="/documentation/getting-started/quickstart"'));
  assert.match(html, /<script[^>]+src="\/documentation\/_next\/static\//);
  assert.equal(readFileSync(css, 'utf8'), compiledCss);
});

test('postbuild refuses empty exported pages', (t) => {
  const appDir = exportFixture(t);
  writeFileSync(path.join(appDir, 'out/getting-started/quickstart/index.html'), '');
  const result = runPostbuild(appDir);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /empty|nonempty/i);
  assert.match(result.stderr, /getting-started\/quickstart/);
});

test('postbuild does not overwrite an existing page with an alias', (t) => {
  const appDir = exportFixture(t);
  const file = path.join(appDir, 'out/quickstart/index.html');
  mkdirSync(path.dirname(file), { recursive: true });
  const original = '<!doctype html><title>Existing page</title>';
  writeFileSync(file, original);
  const result = runPostbuild(appDir);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Refusing to replace existing export: \/quickstart/);
  assert.equal(readFileSync(file, 'utf8'), original);
});

test('postbuild mirrors canonical artifact bytes at the legacy locale URLs', (t) => {
  const appDir = exportFixture(t);
  const artifacts = ['api/model-catalog.json', 'api/nested/feed.json', 'oauth/client-metadata.json', 'llms.txt', 'llms-full.txt'];
  for (const relative of artifacts) {
    const file = path.join(appDir, 'out', relative);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, `Canonical ${relative}\n`);
  }
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  for (const relative of artifacts) {
    assert.deepEqual(
      readFileSync(path.join(appDir, 'out', 'zh-Hans', relative)),
      readFileSync(path.join(appDir, 'out', relative)),
    );
  }
  assert.equal(runPostbuild(appDir).status, 0);
});

test('the postbuild CLI executes through a symlinked entry point', (t) => {
  const appDir = exportFixture(t);
  const link = path.join(appDir, 'postbuild-link.mjs');
  symlinkSync(postbuild, link);
  const result = spawnSync(process.execPath, [link, '--app-dir', appDir], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  assert.ok(existsSync(path.join(appDir, 'out/sitemap.xml')));
  assert.match(result.stdout, /pages/);
});

test('repeated postbuild preserves identical sitemap and redirect bytes', (t) => {
  const appDir = exportFixture(t);
  assert.equal(runPostbuild(appDir).status, 0);
  const paths = ['sitemap.xml', 'quickstart/index.html', 'zh-Hans/installation/index.html'];
  const before = paths.map((file) => readFileSync(path.join(appDir, 'out', file), 'utf8'));
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(paths.map((file) => readFileSync(path.join(appDir, 'out', file), 'utf8')), before);
});

test("postbuild publishes Markdown at public article URLs without file-directory collisions", (t) => {
  const appDir = exportFixture(t);
  for (const relative of [
    "index.md",
    "getting-started/quickstart.md",
    "zh-Hans/getting-started/quickstart.md",
    "integrations.md",
    "integrations/buzz.md",
  ]) {
    const file = path.join(appDir, "out/docs/markdown", relative);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, `Markdown ${relative}`);
  }
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  for (const relative of [
    "index.md",
    "getting-started/quickstart.md",
    "zh-Hans/getting-started/quickstart.md",
    "integrations.md",
    "integrations/buzz.md",
  ]) {
    assert.equal(readFileSync(path.join(appDir, "out", relative), "utf8"), `Markdown ${relative}`);
  }
  assert.ok(!existsSync(path.join(appDir, "out/docs/markdown")));
});

test("postbuild publishes app-mounted LLM feeds at their compatibility URLs", (t) => {
  const appDir = exportFixture(t);
  for (const name of ["llms.txt", "llms-full.txt"]) {
    const file = path.join(appDir, "out/docs", name);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, `Feed ${name}`);
  }
  const card = path.join(appDir, "out/docs/og/getting-started/quickstart/image.png");
  mkdirSync(path.dirname(card), { recursive: true });
  writeFileSync(card, "PNG fixture");
  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  for (const name of ["llms.txt", "llms-full.txt"]) {
    assert.equal(readFileSync(path.join(appDir, "out", name), "utf8"), `Feed ${name}`);
    assert.equal(readFileSync(path.join(appDir, "out/zh-Hans", name), "utf8"), `Feed ${name}`);
    assert.ok(!existsSync(path.join(appDir, "out/docs", name)));
  }
  assert.equal(readFileSync(path.join(appDir, "out/og/getting-started/quickstart/image.png"), "utf8"), "PNG fixture");
  assert.ok(!existsSync(path.join(appDir, "out/docs/og")));
  assert.equal(runPostbuild(appDir).status, 0);
});

test('postbuild normalizes explicit app locale routes and excludes route handlers', (t) => {
  const appDir = exportFixture(t, []);
  const appRoute = (route) => route.startsWith('/zh-Hans')
    ? '/docs' + route
    : '/docs/en' + (route === '/' ? '' : route);
  const nonPages = [
    '/docs/og/getting-started/quickstart/image.png',
    '/docs/markdown',
    '/docs/markdown/getting-started/quickstart',
    '/docs/mcp',
    '/search-config.json',
    '/docs/en/opensearch.xml',
    '/docs/zh-Hans/opensearch.xml',
    '/docs/sitemap.xml',
  ];
  for (const route of bilingualPages) {
    const exported = appRoute(route);
    const html = path.join(appDir, 'out', ...exported.split('/').filter(Boolean)) + '.html';
    mkdirSync(path.dirname(html), { recursive: true });
    writeFileSync(html, `<!doctype html><title>${route}</title>`);
    const rsc = path.join(appDir, 'out', ...exported.split('/').filter(Boolean)) + '.txt';
    writeFileSync(rsc, `RSC ${route}`);
  }
  writeFileSync(path.join(appDir, '.next/prerender-manifest.json'), JSON.stringify({
    version: 4,
    routes: Object.fromEntries([...bilingualPages.map(appRoute), ...nonPages, '/_not-found'].map((route) => [route, {}])),
    dynamicRoutes: {},
    notFoundRoutes: [],
  }));

  const result = runPostbuild(appDir);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(readFileSync(path.join(appDir, 'out/index.html'), 'utf8'), '<!doctype html><title>/</title>');
  assert.equal(
    readFileSync(path.join(appDir, 'out/getting-started/quickstart/index.html'), 'utf8'),
    '<!doctype html><title>/getting-started/quickstart</title>',
  );
  assert.equal(
    readFileSync(path.join(appDir, 'out/zh-Hans/getting-started/quickstart/index.html'), 'utf8'),
    '<!doctype html><title>/zh-Hans/getting-started/quickstart</title>',
  );
  assert.equal(readFileSync(path.join(appDir, 'out/getting-started/quickstart.txt'), 'utf8'), 'RSC /getting-started/quickstart');
  assert.ok(!existsSync(path.join(appDir, 'out/docs/en/getting-started/quickstart.html')));
  const xml = readFileSync(path.join(appDir, 'out/sitemap.xml'), 'utf8');
  const locations = [...xml.matchAll(/<loc>(.*?)<\/loc>/g)].map((match) => match[1]);
  assert.deepEqual(
    locations.sort(),
    bilingualPages.map((route) => 'https://hermesagent.com/docs' + (route === '/' ? '' : route)).sort(),
  );
  for (const route of nonPages) assert.ok(!xml.includes(route), route);
  assert.equal(runPostbuild(appDir).status, 0);
});

test('Next config separates local static export from upstream runtime behavior', () => {
  const cases = [
    {
      name: 'static',
      env: {
        NEXT_PHASE: 'phase-production-build',
        HERMES_DOCS_BASE_PATH: '/documentation',
        NEXT_PUBLIC_DOCS_BASE_PATH: '/documentation',
      },
      source: `
        assert.equal(config.output, 'export');
        assert.equal(config.trailingSlash, false);
        assert.equal(config.assetPrefix, '/documentation');
        assert.equal(config.redirects, undefined);
        assert.equal(config.rewrites, undefined);
        assert.equal(config.headers, undefined);
        assert.ok(!config.pageExtensions.includes('runtime.ts'));
        assert.ok(config.pageExtensions.includes('mdx') && config.pageExtensions.includes('md'));
      `,
    },
    {
      name: 'runtime',
      env: { NEXT_PHASE: 'phase-development-server' },
      source: `
        assert.notEqual(config.output, 'export');
        assert.equal(config.trailingSlash, false);
        assert.equal(config.assetPrefix, '/docs');
        assert.equal(typeof config.redirects, 'function');
        assert.equal(typeof config.rewrites, 'function');
        assert.equal(typeof config.headers, 'function');
        assert.equal(config.skipProxyUrlNormalize, true);
        assert.ok(config.pageExtensions.includes('runtime.ts'));
        assert.ok(config.pageExtensions.includes('mdx') && config.pageExtensions.includes('md'));
        const headers = await config.headers();
        assert.equal(headers[0].missing[0].value, ['hermesagent', '.com'].join(String.fromCharCode(92)));
        const rewrites = await config.rewrites();
        assert.ok(rewrites.some((rule) => rule.source === '/docs/opensearch.xml' && rule.destination === '/docs/en/opensearch.xml'));
      `,
    },
  ];
  for (const { name, env, source } of cases) {
    const cleanEnv = { ...process.env, ...env };
    delete cleanEnv.VERCEL;
    delete cleanEnv.VC_MICROFRONTENDS_CONFIG;
    if (name === 'runtime') {
      delete cleanEnv.HERMES_DOCS_BASE_PATH;
      delete cleanEnv.NEXT_PUBLIC_DOCS_BASE_PATH;
    }
    const result = spawnSync(process.execPath, ['--input-type=module', '--eval', `
      import assert from 'node:assert/strict';
      const { default: configFactory } = await import('./next.config.mjs');
      const config = configFactory(process.env.NEXT_PHASE);
      ${source}
    `], { cwd: new URL('..', import.meta.url), env: cleanEnv, encoding: 'utf8' });
    assert.equal(result.status, 0, `${name}: ${result.stderr}`);
  }
});

test("local build publishes static artifacts while Vercel keeps its runtime build", () => {
  const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
  assert.equal(pkg.scripts.build, "npm run build:vercel && node scripts/postbuild.mjs");
  assert.equal(pkg.scripts["build:vercel"], "next build");
});

test("Next config accepts the production phase supplied directly by Next", () => {
  const env = { ...process.env };
  delete env.NEXT_PHASE;
  delete env.VERCEL;
  delete env.VC_MICROFRONTENDS_CONFIG;
  const result = spawnSync(process.execPath, ["--input-type=module", "--eval", `
    import assert from "node:assert/strict";
    const { default: configFactory } = await import("./next.config.mjs");
    const config = configFactory("phase-production-build");
    assert.equal(config.output, "export");
  `], { cwd: new URL("..", import.meta.url), env, encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
});

test("catch-all document route supplies lang and slug for every localized page", async () => {
  const { documentStaticParams } = await import("../src/lib/document-params.ts");
  const { source } = await import("../src/lib/source.ts");
  const params = await documentStaticParams();
  const expectedCount = ["en", "zh-Hans"].reduce((count, locale) => count + source.getPages(locale).length, 0);
  assert.equal(params.length, expectedCount);
  assert.ok(params.every((entry) => typeof entry.lang === "string" && Array.isArray(entry.slug)));
  assert.deepEqual(new Set(params.map((entry) => entry.lang)), new Set(["en", "zh-Hans"]));
});

test("sitemap route is static and emits bilingual page entries", async () => {
  const route = await import("../src/app/docs/sitemap.ts");
  assert.equal(route.dynamic, "force-static");
  const entries = await route.default();
  assert.ok(entries.length > 0);
  assert.ok(entries.every((entry) => entry.url && entry.alternates?.languages?.en && entry.alternates?.languages?.["zh-Hans"]));
});

test("Markdown is static and MCP remains a runtime route", async () => {
  const markdownRoute = await import("../src/app/docs/markdown/[[...slug]]/route.ts");
  assert.equal(markdownRoute.dynamic, "force-static");
  const runtime = await import("../src/app/docs/mcp/route.runtime.ts");
  assert.notEqual(runtime.dynamic, "force-static");
  assert.equal(typeof runtime.POST, "function");
});

test("Markdown route supplies static params for every localized document", async () => {
  const route = await import("../src/app/docs/markdown/[[...slug]]/route.ts");
  const { source } = await import("../src/lib/source.ts");
  const params = await route.generateStaticParams();
  const expectedCount = source.getPages("en").length + source.getPages("zh-Hans").length;
  assert.equal(params.length, expectedCount);
  assert.ok(params.every((entry) => Array.isArray(entry.slug) && entry.slug.length > 0));
  assert.ok(params.every((entry) => entry.slug.at(-1).endsWith(".md")));
});

test("Markdown static URLs and runtime proxy URLs resolve the same document", async () => {
  const route = await import("../src/app/docs/markdown/[[...slug]]/route.ts");
  const { source } = await import("../src/lib/source.ts");
  const page = source.getPages("en").find((entry) => entry.slugs.length > 0);
  const staticSlug = [...page.slugs];
  staticSlug[staticSlug.length - 1] += ".md";
  const request = new Request("https://hermesagent.com/docs/markdown");
  const runtime = await route.GET(request, { params: Promise.resolve({ slug: page.slugs }) });
  const exported = await route.GET(request, { params: Promise.resolve({ slug: staticSlug }) });
  assert.equal(runtime.status, 200);
  assert.equal(exported.status, 200);
  assert.equal(await exported.text(), await runtime.text());
});
