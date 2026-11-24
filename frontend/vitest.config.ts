import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react-swc';

// Kept separate from vite.config.ts on purpose: the app config loads
// vite-plugin-checker, which typechecks the whole project on every build start
// and has no business running inside a unit-test process.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    restoreMocks: true,
  },
});
