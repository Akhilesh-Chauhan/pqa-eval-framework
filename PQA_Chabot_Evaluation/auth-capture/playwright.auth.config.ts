import { defineConfig, devices } from '@playwright/test';
import dotenv from 'dotenv';

dotenv.config();

/**
 * Config for scripts/capture-auth.ts, run via `npm run login`. PQA_BASE_URL comes from .env.
 *
 * Headed, single-worker, no retries: a person signs in with Parichay in the window
 * mid-run, so the window must be visible and nothing may retry behind their back.
 * No trace: it would record the Parichay pages, including what is typed into them.
 */
export default defineConfig({
  testDir: '.',
  testMatch: /capture-auth\.ts/,
  fullyParallel: false,
  retries: 0,
  workers: 1,
  timeout: 12 * 60_000, // the sign-in wait is 10 minutes
  use: {
    baseURL: process.env.PQA_BASE_URL ?? 'https://pqa.myscheme.in/meityy',
    headless: false,
    actionTimeout: 15_000,
    navigationTimeout: 20_000,
    trace: 'off',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
});
