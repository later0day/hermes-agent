import { fileURLToPath } from 'node:url';

export default {
  plugins: {
    '@tailwindcss/postcss': {},
    [fileURLToPath(new URL('./scripts/postcss-docs-base-path.cjs', import.meta.url))]: {},
  },
};
