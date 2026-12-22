module.exports = () => ({
  postcssPlugin: 'hermes-docs-base-path',
  Declaration(declaration) {
    const basePath = process.env.NEXT_PUBLIC_DOCS_BASE_PATH || '/docs';
    declaration.value = declaration.value.replace(/url\((["']?)\/docs\//g,
      (_match, quote) => `url(${quote}${basePath}/`);
  },
});
module.exports.postcss = true;
