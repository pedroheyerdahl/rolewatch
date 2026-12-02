import { expect, test } from '@playwright/test';

test('the account menu saves an appearance override and can follow the system again', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.goto('/');
  const account = page.locator('.account-menu > summary');
  const theme = page.locator('.account-theme > summary');
  const root = page.locator('html');
  await expect(account).toHaveAccessibleName(/account menu$/i);
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(16, 16, 18)');

  await account.press('Enter');
  const light = page.getByRole('radio', { name: 'Light' });
  await expect(theme).toHaveAccessibleName('Theme System');
  await expect(light).toBeHidden();
  await theme.press('Enter');
  await light.check();
  await expect(theme).toHaveAccessibleName('Theme Light');
  await expect(root).toHaveAttribute('data-appearance', 'light');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await light.press('Escape');
  await expect(light).toBeHidden();
  await expect(theme).toBeFocused();
  await theme.press('Escape');
  await expect(account).toBeFocused();

  await page.reload();
  await expect(root).toHaveAttribute('data-appearance', 'light');
  await account.click();
  await theme.click();
  await expect(light).toBeChecked();
  await page.getByRole('radio', { name: 'System' }).check();
  await expect(root).not.toHaveAttribute('data-appearance');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(16, 16, 18)');
});

test('the account menu opens Stats and trends and keeps workspace Settings separate', async ({ page }) => {
  await page.goto('/');
  const account = page.locator('.account-menu > summary');
  await account.press('Enter');
  const panel = page.locator('.account-panel');
  await expect(panel.getByRole('button', { name: 'Log out' })).toBeDisabled();
  await expect(panel.getByRole('link', { name: /settings|profile/i })).toHaveCount(0);
  await panel.getByRole('link', { name: 'Stats and trends' }).press('Enter');
  await expect(page).toHaveURL(/view=stats$/);
  await expect(page.getByRole('heading', { name: 'Stats and trends', exact: true })).toBeVisible();
  await expect(panel).toBeHidden();
  await expect(account).toBeFocused();
  const settings = page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Settings', exact: true });
  await settings.press('Enter');
  await expect(page).toHaveURL(/view=profile$/);
  await expect(page.getByRole('heading', { name: 'Profile', exact: true })).toBeVisible();
});
