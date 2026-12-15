import { type Page } from '@playwright/test';

/**
 * Parichay sign-in. The portal's "Sign in" button sends the browser to Parichay
 * (parichay.staging.nic.in, seen 2026-12-02), and Parichay sends it back signed in.
 * The person signs in on Parichay themselves, in the visible window: this file only
 * opens the page and waits for the portal's signed-in page. If the portal changes,
 * compare with `npx playwright codegen https://pqa.myscheme.in/meityy`.
 *
 * Only used by scripts/capture-auth.ts.
 */
export class LoginPage {
  constructor(private readonly page: Page) {}

  // The portal lives at the full PQA_BASE_URL path (/meityy), not the bare origin.
  private readonly portalUrl = process.env.PQA_BASE_URL ?? 'https://pqa.myscheme.in/meityy';

  async openParichay() {
    await this.page.goto(this.portalUrl);
    await this.page.getByRole('button', { name: 'Sign in' }).click();
    await this.page.waitForURL((url) => url.host.includes('parichay'));
  }

  async waitForSignedIn(timeoutMs: number) {
    const portalHost = new URL(this.portalUrl).host;
    await this.page.waitForURL((url) => url.host === portalHost, { timeout: timeoutMs });
    // Back on the portal: it shows either a role picker or the signed-in page.
    await this.page
      .getByText('Select your role to continue')
      .or(this.page.getByRole('button', { name: 'Account menu' }))
      .first()
      .waitFor({ timeout: 45_000 });
  }
}
