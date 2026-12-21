import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      src: '/src',
    },
  },
  server: {
    port: 1420,
    strictPort: true,
    watch: {
      ignored: ['**/src-tauri/target/**'],
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      output: {
        // Keep the markdown/syntax-highlighting stack out of the app chunk so
        // the shell starts on a small bundle and the rest loads in parallel.
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (/[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return 'react';
          if (
            /[\\/](react-markdown|remark-[^\\/]+|rehype-[^\\/]+|katex|highlight\.js|lowlight|micromark[^\\/]*|mdast[^\\/]*|hast[^\\/]*|unified|unist[^\\/]*|vfile[^\\/]*|devlop|property-information|space-separated-tokens|comma-separated-tokens|ccount|character-entities[^\\/]*|decode-named-character-reference|trim-lines|inline-style-parser|style-to-js|style-to-object|bail|trough|is-plain-obj|zwitch|longest-streak|markdown-table|escape-string-regexp|html-url-attributes|estree[^\\/]*)[\\/]/.test(
              id,
            )
          ) {
            return 'markdown';
          }
          return 'vendor';
        },
      },
    },
  },
});
