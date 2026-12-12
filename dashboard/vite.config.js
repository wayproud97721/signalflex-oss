import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {defineConfig} from 'vite';

const resolve = createRequire(import.meta.url).resolve;

export default defineConfig({
  plugins: [{
    name: 'font-licenses',
    apply: 'build',
    generateBundle() {
      const licenses = ['inter', 'manrope', 'noto-sans-bengali'].map(font =>
        readFileSync(resolve('@fontsource/' + font + '/LICENSE'), 'utf8'));
      this.emitFile({type: 'asset', fileName: 'assets/font-licenses.txt', source: licenses.join('\n\n')});
    },
  }],
  server: {proxy: {'/api': 'http://127.0.0.1:8000'}},
  build: {
    rollupOptions: {
      output: {
        manualChunks: {react: ['react', 'react-dom/client']},
      },
    },
  },
});
