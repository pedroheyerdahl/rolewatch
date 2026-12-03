import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3039',
    trace: 'retain-on-failure',
  },
  retries: process.env.CI ? 2 : 0,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'list',
  projects: [
    {
      name: 'chromium',
      use: devices['Desktop Chrome'],
      testIgnore: '**/pilot-auth.spec.mjs',
      grepInvert: /@mobile/,
    },
    {
      name: 'mobile',
      use: devices['Pixel 7'],
      testMatch: ['**/schedule.spec.mjs', '**/inbox.spec.mjs', '**/onboarding.spec.mjs'],
      grep: /@mobile/,
    },
    {
      name: 'pilot',
      testMatch: '**/pilot-auth.spec.mjs',
      use: { ...devices['Pixel 7'], baseURL: process.env.ROLEWATCH_TEST_PILOT_URL ?? '' },
    },
  ],
});
