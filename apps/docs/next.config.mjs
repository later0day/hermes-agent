import { createMDX } from 'fumadocs-mdx/next';
import { redirects } from './redirects.mjs';

const withMDX = createMDX();
const appDir = import.meta.dirname;
const assetPrefix = process.env.HERMES_DOCS_BASE_PATH || process.env.NEXT_PUBLIC_DOCS_BASE_PATH || '/docs';
const microfrontends = Boolean(process.env.VERCEL || process.env.VC_MICROFRONTENDS_CONFIG);
const withMicrofrontends = microfrontends
  ? (await import('@vercel/microfrontends/next/config')).withMicrofrontends
  : undefined;
// Keep the traditional local static build, without disabling the upstream dev/server routes.

const runtime = {
  redirects,
  async rewrites() {
    return [
      { source: '/docs/img/:path*', destination: '/img/:path*' },
      { source: '/docs/fonts/:path*', destination: '/fonts/:path*' },
      { source: '/docs/search-config.json', destination: '/search-config.json' },
      { source: '/docs/opensearch.xml', destination: '/docs/en/opensearch.xml' },
      { source: '/docs/zh-Hans/sitemap.xml', destination: '/docs/sitemap.xml' },
      { source: '/docs/zh-Hans/llms.txt', destination: '/docs/llms.txt' },
      { source: '/docs/zh-Hans/llms-full.txt', destination: '/docs/llms-full.txt' },
    ];
  },
  async headers() {
    return [{
      source: '/docs/:path*',
      missing: [{ type: 'host', value: 'hermesagent\\.com' }],
      headers: [{ key: 'X-Robots-Tag', value: 'noindex, nofollow' }],
    }, {
      source: '/docs/:path*',
      headers: [{
        key: 'Content-Security-Policy',
        value: [
          "default-src 'self'", "base-uri 'self'", "object-src 'none'",
          "frame-ancestors 'self' file: http://127.0.0.1:* http://localhost:*",
          "script-src 'self' 'unsafe-inline' https://vercel.live",
          "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
          "img-src 'self' data: blob: https:", "font-src 'self' data: https:",
          "media-src 'self' https://nousresearch.github.io https://hermes-assets.nousresearch.com",
          "connect-src 'self' https://nousresearch.github.io https://*.algolia.net https://*.algolianet.com https://vercel.live",
          "frame-src 'self' https://www.youtube.com https://www.youtube-nocookie.com https://vercel.live",
          "worker-src 'self' blob:",
        ].join('; '),
      }],
    }];
  },
};

function createConfig(phase) {
  const staticExport = phase === "phase-production-build" && !microfrontends;
  const config = withMDX({
  ...(staticExport ? { output: 'export' } : {
    ...runtime,
    pageExtensions: ['mdx', 'md', 'jsx', 'js', 'tsx', 'ts', 'runtime.ts'],
  }),
  agentRules: false,
  skipProxyUrlNormalize: true,
  trailingSlash: false,
  images: { unoptimized: true },
  reactStrictMode: true,
  serverExternalPackages: ['shiki', 'fumadocs-mdx'],
  outputFileTracingRoot: appDir,
  turbopack: { root: appDir },
  outputFileTracingExcludes: { '/docs/**': ['./public/**', './tests/**', './og/design/**'] },
});
  return config;
}

// app/docs already owns the /docs route. A Next basePath would duplicate it;
// embedded static exports customize their public mount through assetPrefix/urls.ts.
export default function nextConfig(phase) {
  const config = createConfig(phase);
  return microfrontends
    ? withMicrofrontends(config, { appName: "hermes-docs" })
    : { ...config, assetPrefix };
}
