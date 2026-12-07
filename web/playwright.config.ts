import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  // Mocked API routes keep tests independent, so large files spread across workers.
  fullyParallel: true,
  use: {
    baseURL: process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3039',
    trace: 'retain-on-failure',
  },
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'list',
  projects: [
    {
      name: 'chromium',
      use: devices['Desktop Chrome'],
      testIgnore: '**/pilot-auth.spec.ts',
      grepInvert: /@mobile/,
    },
    {
      name: 'mobile',
      use: devices['Pixel 7'],
      testMatch: ['**/schedule.spec.ts', '**/inbox.spec.ts', '**/onboarding.spec.ts'],
      grep: /@mobile/,
    },
    {
      name: 'pilot',
      // These tests share the stateful WorkOS fixture server.
      fullyParallel: false,
      testMatch: '**/pilot-auth.spec.ts',
      use: { ...devices['Pixel 7'], baseURL: process.env.ROLEWATCH_TEST_PILOT_URL ?? '' },
    },
  ],
});
