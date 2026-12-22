import { resolveDocumentLink } from '../lib/content.mjs';
import { publicHref } from '../lib/urls.ts';

function walk(node, visit) {
  visit(node);
  if (node.children) for (const child of node.children) walk(child, visit);
}

/** GitHub-readable source links become app routes, not deployed file URLs. */
export function remarkDocumentLinks({ contentDir }) {
  return (tree, file) => {
    walk(tree, (node) => {
      if (node.type === 'link' || node.type === 'definition') {
        node.url = resolveDocumentLink(file.path, node.url, contentDir);
      }
    });
  };
}

/** Docusaurus also accepted unlabeled fences and these readable aliases. */
export function remarkCodeLanguages() {
  const aliases = { ascii: 'text', listing: 'text', excel: 'text', conf: 'text', cron: 'text', jsonl: 'json', env: 'dotenv', txt: 'text', plaintext: 'text' };
  return (tree) => walk(tree, (node) => {
    if (node.type === 'code' && node.lang in aliases) node.lang = aliases[node.lang];
  });
}

export function rehypeDocumentAssets() {
  const media = new Set(['img', 'video', 'audio', 'source', 'track']);
  return (tree) => walk(tree, (node) => {
    if (node.type === 'element' && media.has(node.tagName)) {
      for (const name of ['src', 'poster']) {
        const value = node.properties[name];
        if (typeof value === 'string' && value.startsWith('/')) node.properties[name] = publicHref(value);
      }
    } else if ((node.type === 'mdxJsxFlowElement' || node.type === 'mdxJsxTextElement') && media.has(node.name)) {
      for (const attribute of node.attributes) {
        if (['src', 'poster'].includes(attribute.name) && typeof attribute.value === 'string' && attribute.value.startsWith('/')) {
          attribute.value = publicHref(attribute.value);
        }
      }
    }
  });
}
