import packagedSearchConfig from "./search-config.json" with { type: "json" };
import { LEGACY_SITE_URL, OFFICIAL_DOCS_BASE_PATH, SITE_URL, publicHref } from './urls.ts';

export const FUMADOCS_INDEX = 'hermes-docs-fumadocs-v1';

export function publicSearchConfig() {
  const envAppId = process.env.NEXT_PUBLIC_ALGOLIA_APP_ID?.trim();
  const envApiKey = process.env.NEXT_PUBLIC_ALGOLIA_SEARCH_KEY?.trim();
  const hasEnvConfig = Boolean(envAppId && envApiKey);
  const appId = hasEnvConfig ? envAppId : packagedSearchConfig.appId?.trim();
  const apiKey = hasEnvConfig ? envApiKey : packagedSearchConfig.apiKey?.trim();
  if (!appId || !apiKey) throw new Error("Fumadocs search requires a public app ID and search-only key");
  return { appId, apiKey, indexName: hasEnvConfig ? FUMADOCS_INDEX : packagedSearchConfig.indexName };
}

/** Keep trusted docs hits on the preview origin; reject unrelated destinations. */
export function transformResultUrl(url: string): string | null {
  try {
    const parsed = new URL(url, SITE_URL);
    if (parsed.pathname.includes('//')) return null;
    if ((parsed.origin !== SITE_URL && parsed.origin !== LEGACY_SITE_URL)
      || (parsed.pathname !== OFFICIAL_DOCS_BASE_PATH && !parsed.pathname.startsWith(`${OFFICIAL_DOCS_BASE_PATH}/`))) return null;
    return publicHref(parsed.pathname + parsed.search + parsed.hash);
  } catch {
    return null;
  }
}
