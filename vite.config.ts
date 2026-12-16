import { defineConfig } from 'vite';
import react, { reactCompilerPreset } from '@vitejs/plugin-react';
import babel from '@rolldown/plugin-babel';
import stylex from '@stylexjs/unplugin';

const backendTarget = 'http://127.0.0.1:8800';

export default defineConfig({
  root: 'web',
  plugins: [stylex.vite({ useCSSLayers: true }), react(), babel({ presets: [reactCompilerPreset()] })],
  publicDir: false,
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            { name: 'react', test: /[\\/]node_modules[\\/](?:react|react-dom|scheduler)[\\/]/, priority: 40 },
            { name: 'motion', test: /[\\/]node_modules[\\/](?:motion|framer-motion|motion-dom|motion-utils)[\\/]/, priority: 30 },
            { name: 'base-ui', test: /[\\/]node_modules[\\/]@base-ui[\\/]/, priority: 20, entriesAware: true },
            { name: 'markdown', test: /[\\/]node_modules[\\/](?:react-markdown|remark-gfm|rehype-highlight)[\\/]/ }
          ]
        }
      }
    }
  },
  server: {
    port: 5173,
    proxy: {
      '/api': backendTarget,
      '/ws': { target: 'ws://127.0.0.1:8800', ws: true },
      '/icons': backendTarget,
      '/vendor': backendTarget,
      '/sw.js': backendTarget,
      '/visual-frame.html': backendTarget,
      '/manifest.webmanifest': backendTarget
    }
  }
});
