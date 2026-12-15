import fs from 'node:fs';
import path from 'node:path';
import { test as setup } from '@playwright/test';
import { LoginPage } from '../pages/LoginPage';
import { getWorkspaces } from '../fixtures/workspaces';

const workspaces = getWorkspaces();

/**
 * Human-assisted session capture (`npm run login`), producing a Playwright storageState
 * JSON per workspace in fixtures/workspaces.ts - for capture_new_chatbot.py's
 * PQA_CHATBOT_SESSION_FILE.
 *
 * The portal signs in through Parichay, so this cannot run unattended: it opens a
 * browser window on Parichay, the person signs in there themselves, and once the portal
 * shows them signed in, the session is saved. Nothing here types into Parichay.
 *
 * One sign-in is shared across every workspace: the script walks each configured
 * workspace (running its selectInApp, a no-op by default) and saves a separate
 * storageState snapshot per workspace.
 */
const SIGN_IN_WAIT_MS = 10 * 60_000;

setup('capture a shared session, then one storageState per workspace', async ({ page }) => {
  const loginPage = new LoginPage(page);
  await loginPage.openParichay();

  // eslint-disable-next-line no-console
  console.log('[auth-capture] Sign in with Parichay in the browser window. Waiting up to 10 minutes.');
  await loginPage.waitForSignedIn(SIGN_IN_WAIT_MS);

  for (const workspace of Object.values(workspaces)) {
    await workspace.selectInApp(page);
    fs.mkdirSync(path.dirname(workspace.storageStatePath), { recursive: true });
    await page.context().storageState({ path: workspace.storageStatePath });
    // eslint-disable-next-line no-console
    console.log(`[auth-capture] Saved ${workspace.name} -> ${workspace.storageStatePath}`);
  }
});
