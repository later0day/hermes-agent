#!/usr/bin/env node
import { existsSync, readFileSync, writeFileSync, mkdirSync, statSync, cpSync, rmSync, renameSync, readdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { canonicalUrl, localizedHref, publicHref, splitLocalePath, LOCALES, DOCS_BASE_PATH } from '../src/lib/urls.ts';
import { writeOpenSearch } from './opensearch.mjs';

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const internalRoutes = new Set(['/_not-found', '/_global-error', '/404', '/500']);
const nonPageRoutes = new Set([
  '/docs/markdown', '/docs/mcp', '/search-config.json', '/docs/search-config.json',
  '/docs/sitemap.xml', '/docs/llms.txt', '/docs/llms-full.txt',
  '/docs/en/opensearch.xml', '/docs/zh-Hans/opensearch.xml',
]);
const nonPagePrefixes = ['/og/', '/docs/og/', '/docs/markdown/'];

/** The app routes carry /docs and an explicit default locale; public English URLs hide both. */
function publicRoute(route) {
  if (route === '/docs/en') return '/';
  if (route.startsWith('/docs/en/')) return route.slice('/docs/en'.length);
  if (route === '/docs/zh-Hans' || route.startsWith('/docs/zh-Hans/')) return route.slice('/docs'.length);
  return route;
}

/** Convert the public prefixed href back to the route key used by the export manifest. */
function routeHref(href, locale) {
  return localizedHref(href, locale).slice(DOCS_BASE_PATH.length) || '/';
}

export function htmlPath(outputDir, route) {
  if (!route.startsWith('/') || route.startsWith('//') || /[?#\\]/.test(route)) {
    throw new Error(`Invalid exported route: ${route}`);
  }
  const segments = route.split('/').filter(Boolean);
  for (const segment of segments) {
    const decoded = decodeURIComponent(segment);
    if (decoded === '.' || decoded === '..' || /[\\\0]/.test(decoded)) {
      throw new Error(`Invalid exported route segment: ${route}`);
    }
  }
  return path.join(outputDir, ...segments, 'index.html');
}

function manifestRouteMap(appDir) {
  const manifest = JSON.parse(readFileSync(path.join(appDir, '.next/prerender-manifest.json'), 'utf8'));
  if (!manifest.routes || typeof manifest.routes !== 'object' || Array.isArray(manifest.routes)) {
    throw new Error('The Next prerender manifest has no route map');
  }
  const notFound = new Set(manifest.notFoundRoutes ?? []);
  const entries = Object.keys(manifest.routes)
    .filter((route) => !internalRoutes.has(route) && !notFound.has(route) && !nonPageRoutes.has(route)
      && !nonPagePrefixes.some((prefix) => route.startsWith(prefix)))
    .map((exported) => [publicRoute(exported), exported])
    .sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0);
  if (!entries.length) throw new Error('The export contains no prerendered pages');
  const routes = new Map();
  for (const [route, exported] of entries) {
    if (routes.has(route)) throw new Error(`Duplicate exported page route: ${route}`);
    routes.set(route, exported);
  }
  return routes;
}

function manifestRoutes(appDir) {
  return [...manifestRouteMap(appDir).keys()];
}

/**
 * With trailingSlash off Next writes `x.html` (and `x.txt`, the RSC payload
 * client navigation fetches). The production edge serves `/docs/x` from
 * `x/index.html`, so move each page there; payloads and segment files stay.
 * A flat `x.html` left behind would be a second URL for the same page.
 */
function moveExportedFile(source, target) {
  if (source === target || !existsSync(source)) return;
  if (existsSync(target)) throw new Error(`Refusing to replace existing export: ${target}`);
  mkdirSync(path.dirname(target), { recursive: true });
  renameSync(source, target);
}

function nestPages(appDir, routeMap) {
  const outputDir = path.join(appDir, 'out');
  for (const [route, exported] of routeMap) {
    if (exported !== '/') {
      const flat = path.join(outputDir, ...exported.split('/').filter(Boolean)) + '.html';
      if (existsSync(flat)) {
        const nested = htmlPath(outputDir, exported);
        mkdirSync(path.dirname(nested), { recursive: true });
        renameSync(flat, nested);
      }
    }
    moveExportedFile(htmlPath(outputDir, exported), htmlPath(outputDir, route));
    moveExportedFile(rscPath(outputDir, exported), rscPath(outputDir, route));
  }
}

function publishMarkdown(outputDir) {
  const internal = path.join(outputDir, 'docs/markdown');
  if (!existsSync(internal)) return;
  function move(directory) {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const source = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        move(source);
      } else if (entry.isFile() && entry.name.endsWith('.md')) {
        const target = path.join(outputDir, path.relative(internal, source));
        if (existsSync(target)) throw new Error(`Refusing to replace existing Markdown export: ${target}`);
        mkdirSync(path.dirname(target), { recursive: true });
        renameSync(source, target);
      }
    }
  }
  move(internal);
  rmSync(internal, { recursive: true });
}

function publishMachineArtifacts(outputDir) {
  for (const name of ['llms.txt', 'llms-full.txt']) {
    moveExportedFile(path.join(outputDir, 'docs', name), path.join(outputDir, name));
  }
  moveExportedFile(path.join(outputDir, 'docs/og'), path.join(outputDir, 'og'));
}

/** The RSC payload client navigation fetches for a route: `x.txt`, or `index.txt` at the root. */
export function rscPath(outputDir, route) {
  if (route === '/') return path.join(outputDir, 'index.txt');
  return path.join(path.dirname(htmlPath(outputDir, route))) + '.txt';
}

export function exportedRoutes(appDir) {
  const routes = manifestRoutes(appDir);
  for (const route of routes) {
    const info = statSync(htmlPath(path.join(appDir, 'out'), route), { throwIfNoEntry: false });
    if (!info?.isFile()) throw new Error(`Missing exported HTML for ${route}`);
    if (!info.size) throw new Error(`Empty exported HTML for ${route}`);
  }
  return routes;
}

export function escapeMarkup(value) {
  return value.replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

export const LEGACY_REDIRECTS = {
  '/guides/automation-templates': '/guides/automation-blueprints',
  '/guides/build-a-hermes-plugin': '/developer-guide/plugins',
  '/quickstart': '/getting-started/quickstart',
  '/installation': '/getting-started/installation',
  // Skill pages that moved from bundled/ to optional/ when the skill graduated.
  // The bundled URLs still rank and inbound links still point at them.
  '/user-guide/skills/bundled/autonomous-ai-agents/autonomous-ai-agents-opencode': '/user-guide/skills/optional/autonomous-ai-agents/autonomous-ai-agents-opencode',
  '/user-guide/skills/bundled/creative/creative-design-md': '/user-guide/skills/optional/creative/creative-design-md',
  '/user-guide/skills/bundled/media/media-gif-search': '/user-guide/skills/optional/media/media-gif-search',
  '/user-guide/skills/bundled/media/media-songsee': '/user-guide/skills/optional/media/media-songsee',
  '/user-guide/skills/bundled/productivity/productivity-box': '/user-guide/skills/optional/productivity/productivity-box',
  '/user-guide/skills/bundled/productivity/productivity-google-workspace': '/user-guide/skills/optional/productivity/productivity-google-workspace',
  '/user-guide/skills/bundled/research/research-llm-wiki': '/user-guide/skills/optional/research/research-llm-wiki',
  '/user-guide/skills/bundled/software-development/software-development-hermes-agent-skill-authoring': '/user-guide/skills/optional/software-development/software-development-hermes-agent-skill-authoring',
  '/user-guide/skills/bundled/software-development/software-development-inspecting-hermes-desktop-dom': '/user-guide/skills/optional/software-development/software-development-inspecting-hermes-desktop-dom',
  '/user-guide/skills/bundled/software-development/software-development-node-inspect-debugger': '/user-guide/skills/optional/software-development/software-development-node-inspect-debugger',
  '/user-guide/skills/bundled/software-development/software-development-python-debugpy': '/user-guide/skills/optional/software-development/software-development-python-debugpy',
};

const redirectMarker = '<!-- hermes-docs-redirect -->';
const redirectScript = `(() => {
  const target = new URL(document.currentScript.dataset.redirect, window.location.origin);
  if (window.location.search) target.search = window.location.search;
  if (window.location.hash) target.hash = window.location.hash;
  window.location.replace(target.href);
})();
`;

export function redirectEntries(routes) {
  const known = new Set(routes);
  return LOCALES.flatMap((locale) => Object.entries(LEGACY_REDIRECTS).map(([from, to]) => {
    const entry = { from: routeHref(from, locale), to: routeHref(to, locale), locale };
    if (!known.has(entry.to)) throw new Error(`Missing legacy redirect target: ${entry.to}`);
    if (known.has(entry.from)) throw new Error(`Legacy redirect would replace a page: ${entry.from}`);
    return entry;
  }));
}

export function redirectScriptAsset() {
  const digest = createHash('sha256').update(redirectScript).digest('hex').slice(0, 16);
  return { url: `/_next/static/docs-redirect-${digest}.js`, content: redirectScript };
}

export function redirectHtml({ to, locale }, scriptUrl) {
  const target = escapeMarkup(publicHref(to));
  return `${redirectMarker}
<!doctype html>
<html lang="${locale}"><head><meta charset="utf-8">
<title>Redirecting</title>
<link rel="canonical" href="${escapeMarkup(canonicalUrl(to))}">
<script src="${publicHref(scriptUrl)}" data-redirect="${target}"></script>
<meta http-equiv="refresh" content="0;url=${target}">
</head><body><p>Continue to <a href="${target}">${target}</a>.</p></body></html>
`;
}

function writeRedirects(outputDir, entries) {
  const asset = redirectScriptAsset();
  const assetFile = path.join(outputDir, asset.url);
  mkdirSync(path.dirname(assetFile), { recursive: true });
  writeFileSync(assetFile, asset.content);
  for (const entry of entries) {
    const file = htmlPath(outputDir, entry.from);
    if (existsSync(file) && !readFileSync(file, 'utf8').startsWith(redirectMarker)) {
      throw new Error(`Refusing to replace existing export: ${entry.from}`);
    }
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, redirectHtml(entry, asset.url));
  }
}

// robots.txt disallows /docs/search, so the search page stays out of the sitemap.
const SITEMAP_EXCLUDED_PATHS = new Set(['/search']);

export function sitemapXml(routes) {
  const knownRoutes = new Set(routes);
  const listed = routes.filter((route) => !SITEMAP_EXCLUDED_PATHS.has(splitLocalePath(route).path));
  const entries = listed.map((route) => {
    const { path: logicalPath } = splitLocalePath(route);
    const alternates = LOCALES.map((locale) => [locale, routeHref(logicalPath, locale)])
      .filter(([, href]) => knownRoutes.has(href))
      .map(([locale, href]) => `    <xhtml:link rel="alternate" hreflang="${locale}" href="${escapeMarkup(canonicalUrl(href))}"/>`);
    const defaultRoute = knownRoutes.has(logicalPath) ? logicalPath : route;
    alternates.push(`    <xhtml:link rel="alternate" hreflang="x-default" href="${escapeMarkup(canonicalUrl(defaultRoute))}"/>`);
    return ['  <url>', `    <loc>${escapeMarkup(canonicalUrl(route))}</loc>`, ...alternates, '  </url>'].join('\n');
  });
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ...entries,
    '</urlset>',
    '',
  ].join('\n');
}

function writeLocalizedArtifacts(outputDir) {
  // Docusaurus published the same machine-readable files under each locale.
  for (const locale of LOCALES.filter((locale) => locale !== 'en')) {
    for (const relative of ['api', 'oauth', 'llms.txt', 'llms-full.txt', 'sitemap.xml']) {
      const source = path.join(outputDir, relative);
      if (!existsSync(source)) continue; // The validator owns required-artifact checks.
      cpSync(source, path.join(outputDir, locale, relative), { recursive: true, force: true });
    }
  }
}

export function finishExport(appDir = appRoot) {
  const outputDir = path.join(appDir, 'out');
  nestPages(appDir, manifestRouteMap(appDir));
  publishMarkdown(outputDir);
  publishMachineArtifacts(outputDir);
  const routes = exportedRoutes(appDir);
  const redirects = redirectEntries(routes);
  // Next exports its internal not-found route as a page; 404.html already serves misses.
  for (const leftover of ['_not-found', '_not-found.html', '_not-found.txt']) {
    rmSync(path.join(outputDir, leftover), { recursive: true, force: true });
  }
  writeFileSync(path.join(outputDir, 'sitemap.xml'), sitemapXml(routes));
  writeRedirects(outputDir, redirects);
  writeOpenSearch(outputDir);
  writeLocalizedArtifacts(outputDir);
  return { pages: routes.length, redirects: redirects.length };
}

if (import.meta.main) {
  try {
    const { values } = parseArgs({ options: { 'app-dir': { type: 'string' } } });
    console.log(JSON.stringify(finishExport(values['app-dir'] ? path.resolve(values['app-dir']) : appRoot)));
  } catch (error) {
    console.error(`[docs postbuild] ${error.message}`);
    process.exitCode = 1;
  }
}
