export const SITE_URL = 'https://hermesagent.com';
/** The pre-cutover host, which 301s to SITE_URL. The search index still holds its URLs until the next crawl. */
export const LEGACY_SITE_URL = 'https://hermes-agent.nousresearch.com';
export const OFFICIAL_DOCS_BASE_PATH = '/docs';
export const DOCS_BASE_PATH = process.env.NEXT_PUBLIC_DOCS_BASE_PATH || OFFICIAL_DOCS_BASE_PATH;
export const LOCALES = ['en', 'zh-Hans'] as const;

/** The skills and plugins catalogs moved off /docs; the edge 308s the old hubs here. */
export const MARKETPLACE_URL = {
  skills: `${SITE_URL}/marketplace?kind=skills`,
  plugins: `${SITE_URL}/marketplace?kind=plugins`,
} as const;
export type Locale = (typeof LOCALES)[number];

function isOutsidePath(href: string): boolean {
  return /^(?:[a-z][a-z\d+.-]*:|\/\/|#)/i.test(href);
}

function hasPrefix(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`);
}

/** Return the logical page path, independent of its deployment and language. */
export function splitLocalePath(href: string): { locale: Locale; path: string } {
  const suffixIndex = href.search(/[?#]/);
  const suffix = suffixIndex < 0 ? '' : href.slice(suffixIndex);
  let path = suffixIndex < 0 ? href : href.slice(0, suffixIndex);
  for (const prefix of [DOCS_BASE_PATH, OFFICIAL_DOCS_BASE_PATH]) {
    if (hasPrefix(path, prefix)) {
      path = path.slice(prefix.length);
      break;
    }
  }
  const locale = hasPrefix(path, '/zh-Hans') ? 'zh-Hans' : 'en';
  if (locale === 'zh-Hans') path = path.slice('/zh-Hans'.length);
  return { locale, path: (path || '/') + suffix };
}

function localePath(href: string, locale: Locale): string {
  const { path } = splitLocalePath(href.startsWith('/') ? href : `/${href}`);
  return locale === 'en' ? path : `/${locale}${path === '/' ? '' : path}`;
}

export function localizedHref(href: string, locale: Locale = 'en'): string {
  if (isOutsidePath(href)) return href;
  return DOCS_BASE_PATH + localePath(href, locale).replace(/^([^?#]*?)\/+(?=[?#]|$)/, '$1');
}

/** Native anchors, images and fetch do not receive Next's automatic basePath. */
function withBasePath(href: string, basePath: string): string {
  if (isOutsidePath(href)) return href;
  const path = href.startsWith('/') ? href : `/${href}`;
  const pathname = path.split(/[?#]/, 1)[0];
  const existing = [DOCS_BASE_PATH, OFFICIAL_DOCS_BASE_PATH].find((prefix) => hasPrefix(pathname, prefix));
  return existing ? `${basePath}${path.slice(existing.length)}` : `${basePath}${path}`;
}

export function publicHref(href: string): string {
  return withBasePath(href, DOCS_BASE_PATH);
}

export function officialHref(href: string): string {
  return withBasePath(href, OFFICIAL_DOCS_BASE_PATH);
}

/** The public URL for a page: slashless, like every link the site renders
 * (trailingSlash is off). The production edge answers `/docs/x/` with a 308
 * to `/docs/x` and serves `/docs/x` from the export's `x/index.html`. */
export function canonicalUrl(href: string): string {
  const url = new URL(withBasePath(href, OFFICIAL_DOCS_BASE_PATH), SITE_URL);
  url.pathname = url.pathname.replace(/\/+$/, '');
  return url.href;
}
