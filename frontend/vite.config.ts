import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api/v2': { target: 'http://localhost:8003', changeOrigin: true },
      '/ws/positions':  { target: 'ws://localhost:8002',  ws: true, changeOrigin: true },
      '/ws/stream':     { target: 'ws://localhost:8003',  ws: true, changeOrigin: true },
      '/ws/trade':      { target: 'ws://localhost:8002',  ws: true, changeOrigin: true },
      '/api':    { target: 'http://localhost:8002', changeOrigin: true },
      // Django pages — all proxied so auth cookies work from :3000
      '/signals':                   { target: 'http://localhost:8002', changeOrigin: true },
      '/marketdata':                { target: 'http://localhost:8002', changeOrigin: true },
      '/option_chain':              { target: 'http://localhost:8002', changeOrigin: true },
      '/sniper':                    { target: 'http://localhost:8002', changeOrigin: true },
      '/option-reversals':          { target: 'http://localhost:8002', changeOrigin: true },
      '/reversal-signals':          { target: 'http://localhost:8002', changeOrigin: true },
      '/autotrade':                 { target: 'http://localhost:8002', changeOrigin: true },
      '/market-intelligence':       { target: 'http://localhost:8002', changeOrigin: true },
      // Auth routes — user logs in at :3000/login/ so iframes share the same cookie
      '/login':                     { target: 'http://localhost:8002', changeOrigin: true },
      '/logout':                    { target: 'http://localhost:8002', changeOrigin: true },
      '/accounts':                  { target: 'http://localhost:8002', changeOrigin: true },
      '/profile':                   { target: 'http://localhost:8002', changeOrigin: true },
      '/guide':                     { target: 'http://localhost:8002', changeOrigin: true },
      '/dashboard':                 { target: 'http://localhost:8002', changeOrigin: true },
      '/admin':                     { target: 'http://localhost:8002', changeOrigin: true },
      '/static':                    { target: 'http://localhost:8002', changeOrigin: true },
    }
  },
  build: { outDir: 'dist', emptyOutDir: true }
})
