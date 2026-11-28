import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'LABREPORT_');
  const target = env.LABREPORT_BACKEND_URL || 'http://127.0.0.1:8000';

  return {
    plugins: [react(), tailwindcss()],
    server: {
      host: '127.0.0.1',
      port: 5173,
      strictPort: true,
      proxy: {
        // Keep the browser Host so FastAPI builds same-origin preview and download URLs.
        '/api': { target, changeOrigin: false },
        '/static': { target, changeOrigin: false },
      },
    },
  };
});
