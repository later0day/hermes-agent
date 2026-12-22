import { i18n } from "./i18n";
import { source } from "./source";

export function documentStaticParams() {
  return i18n.languages.flatMap((lang) =>
    source.getPages(lang).map((page) => ({ lang, slug: page.slugs })),
  );
}
