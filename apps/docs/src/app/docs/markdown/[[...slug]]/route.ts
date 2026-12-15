export const dynamic = "force-static";

import { markdown } from '@/lib/markdown';
import { source } from '@/lib/source';
import { LOCALES } from "@/lib/urls";

interface Context { params: Promise<{ slug?: string[] }> }

export function generateStaticParams() {
  return LOCALES.flatMap((locale) => source.getPages(locale).map((page) => {
    const article = page.slugs.length ? page.slugs : ['index'];
    const slug = [...(locale === 'zh-Hans' ? ['zh-Hans'] : []), ...article];
    slug[slug.length - 1] += '.md';
    return { slug };
  }));
}

export async function GET(_request: Request, { params }: Context) {
  const { slug = [] } = await params;
  const article = [...slug];
  const last = article.length - 1;
  if (article[last]?.endsWith('.md')) article[last] = article[last].slice(0, -3);
  const locale = article[0] === 'zh-Hans' ? 'zh-Hans' : 'en';
  const slugs = locale === 'en' ? article : article.slice(1);
  const page = source.getPage(slugs.length === 1 && slugs[0] === 'index' ? [] : slugs, locale);
  if (!page) return new Response('Page not found', { status: 404 });
  return new Response(await markdown.page(page), {
    headers: {
      'Content-Type': 'text/markdown; charset=utf-8',
      'Content-Language': page.path.startsWith('zh-Hans/') ? 'zh-Hans' : 'en',
      Vary: 'Accept',
    },
  });
}
