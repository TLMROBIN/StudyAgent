import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { VantResolver } from '@vant/auto-import-resolver'

const apiProxyTarget = process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8001'
const publicBase = process.env.VITE_PUBLIC_BASE || '/'

export default defineConfig({
  base: publicBase,
  plugins: [
    vue(),
    AutoImport({
      resolvers: [VantResolver()],
    }),
    Components({
      resolvers: [VantResolver()],
    }),
  ],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/health': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
    },
  },
  build: {
    target: 'chrome80',
    cssTarget: 'chrome80',
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules/katex')) {
            return 'math'
          }
          if (id.includes('node_modules/axios')) {
            return 'network'
          }
          if (id.includes('node_modules/vant/')) {
            return 'vant'
          }
          if (
            id.includes('node_modules/vue/')
            || id.includes('node_modules/vue-router/')
            || id.includes('node_modules/pinia/')
          ) {
            return 'framework'
          }
        },
      },
    },
  },
})
