import { expect, test } from '@playwright/test';
import { mockLatestRun, runSummary } from './responses.mjs';

test('the account menu saves an appearance override and can follow the system again', async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.goto('/inbox');
  const menu = page.getByRole('button', { name: 'Menu', exact: true });
  const drawer = page.getByRole('dialog', { name: 'Menu' });
  const account = drawer.getByRole('region', { name: 'Account' });
  const theme = account.locator('.account-theme > summary');
  const root = page.locator('html');
  await expect(menu).toHaveText('');
  await expect(menu).toHaveCSS('min-width', '44px');
  const brand = page.getByRole('link', { name: 'Rolewatch', exact: true });
  expect((await menu.boundingBox())!.x).toBeGreaterThan((await brand.boundingBox())!.x);
  await expect(page.getByLabel(/account menu$/i)).toBeHidden();
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(16, 16, 18)');

  await menu.press('Enter');
  await expect(drawer).toHaveCSS('right', '0px');
  await drawer.getByRole('button', { name: 'Close menu' }).click();
  await expect(menu).toBeFocused();
  await menu.press('Enter');
  await expect(account.getByText('Local workspace')).toBeVisible();
  const light = page.getByRole('radio', { name: 'Light' });
  await expect(theme).toHaveCSS('min-height', '44px');
  await expect(page.getByRole('button', { name: 'Log out' })).toHaveCSS('min-height', '44px');
  await expect(theme).toHaveAccessibleName('Theme System');
  await expect(light).toBeHidden();
  await theme.press('Enter');
  const lightLabel = page.locator('.theme-options').getByText('Light', { exact: true });
  await expect(lightLabel).toHaveCSS('font-size', '12px');
  await lightLabel.click();
  await expect(light).toBeChecked();
  await expect(theme).toHaveAccessibleName('Theme Light');
  await expect(root).toHaveAttribute('data-appearance', 'light');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await page.reload();
  await expect(root).toHaveAttribute('data-appearance', 'light');
  await menu.click();
  await theme.click();
  await expect(light).toBeChecked();
  await page.getByRole('radio', { name: 'System' }).check();
  await expect(root).not.toHaveAttribute('data-appearance');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(16, 16, 18)');
});

test('the collapsed sidebar keeps the account menu and workspace Settings usable', async ({
  page,
}) => {
  await page.goto('/inbox');
  await page.getByRole('button', { name: 'Collapse navigation' }).click();
  const account = page.locator('.account-menu > summary');
  await account.press('Enter');
  const panel = page.locator('.account-panel');
  await expect(panel).toBeInViewport();
  await expect(panel.getByRole('button', { name: 'Log out' })).toBeDisabled();
  await expect(panel.getByRole('link', { name: /settings|profile/i })).toHaveCount(0);

  await panel.locator('.account-theme > summary').press('Tab');
  const contact = panel.getByRole('link', { name: 'Contact support (opens in a new tab)' });
  await expect(contact).toBeFocused();
  const [contactPage] = await Promise.all([page.waitForEvent('popup'), contact.press('Enter')]);
  await expect(contactPage).toHaveURL(/\/contact$/);
  await contactPage.close();

  await page.getByRole('heading', { name: 'Job inbox', exact: true }).click();
  await expect(panel).toBeHidden();

  const settings = page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('link', { name: 'Settings', exact: true });
  await account.press('Enter');
  await account.press('Shift+Tab');
  await expect(settings).toBeFocused();
  await expect(panel).toBeHidden();
  await settings.press('Enter');
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.getByRole('heading', { name: 'Profile', exact: true })).toBeVisible();
});

test('desktop navigation slides in both directions and respects reduced motion', async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.route('**/api/jobs/metadata?scope=queues&*', (route) =>
    route.fulfill({ json: { totals: { review: 123456, applications: 3, skipped: 0 } } }),
  );
  await page.goto('/inbox');
  const sidebar = page.locator('.app-sidebar');
  const toggle = sidebar.getByRole('button', { name: /^(Collapse|Expand) navigation$/ });
  const inboxCount = sidebar.getByRole('link', { name: 'Job inbox 123456' }).getByText('123456');
  const applicationCount = sidebar.getByRole('link', { name: 'Applications 3' }).getByText('3');
  await expect(inboxCount).toBeVisible();
  await expect(sidebar.getByRole('link', { name: /^Skipped/ })).toHaveText('Skipped');

  const toggleNavigation = () =>
    toggle.evaluate((button: HTMLButtonElement) => {
      const rail = button.closest('.app-sidebar')!;
      const icon = rail.querySelector('.app-nav a svg')!;
      const position = () => {
        const { x, y } = button.getBoundingClientRect();
        return {
          width: rail.getBoundingClientRect().width,
          iconX: icon.getBoundingClientRect().x,
          x,
          y,
        };
      };
      const before = position();
      button.click();
      return { before, start: position() };
    });

  const collapse = await toggleNavigation();
  expect(collapse.start).toEqual(collapse.before);
  await expect(sidebar).toHaveCSS('width', '64px');
  for (const count of [inboxCount, applicationCount]) {
    await expect(count).toHaveCSS('clip-path', 'none');
    await expect(count).toBeInViewport({ ratio: 1 });
  }

  const expand = await toggleNavigation();
  expect(expand.before.iconX).toBe(collapse.before.iconX);
  expect(expand.start).toEqual(expand.before);
  await expect(sidebar).toHaveCSS('width', '224px');

  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect((await toggleNavigation()).start.width).toBe(64);
});

test('switches workspace language and keeps it across pages and reloads', async ({ page }) => {
  await mockLatestRun(page, () => ({ ...runSummary(false), full_search_completed: true }));
  await page.goto('/inbox');
  const account = page.locator('.account-menu > summary');
  await account.click();
  const language = page.locator('.account-language > summary');
  await expect(language).toHaveAccessibleName('Language English');
  await language.press('Enter');
  const portuguese = page.getByRole('button', { name: 'Português', exact: true });
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await expect(portuguese).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');
  await expect(page.getByRole('complementary', { name: 'Beta público' })).toContainText(
    'O Rolewatch está em beta público.',
  );
  await expect(page.getByRole('link', { name: 'Configurações', exact: true })).toBeVisible();
  await expect(language).toHaveAccessibleName('Idioma Português');
  await expect(portuguese).toHaveAttribute('aria-current', 'true');
  await portuguese.press('Escape');
  await expect(language).toBeFocused();
  await expect(portuguese).toBeHidden();
  await language.press('Escape');
  await expect(account).toBeFocused();
  await page.getByRole('link', { name: 'Configurações', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Perfil', exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Perfil', exact: true })).toBeVisible();

  await account.click();
  const spanish = page.getByRole('button', { name: 'Español', exact: true });
  await language.press('ArrowUp');
  await expect(spanish).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
  await language.press('Escape');
  await language.press('Escape');
  await page.getByRole('link', { name: 'Candidaturas', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Candidaturas', exact: true })).toBeVisible();
  await page.goto('/contact');
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
  await expect(page.getByLabel('Idioma', { exact: true })).toHaveValue('es');
  await expect(page.getByRole('heading', { name: 'Contacto' })).toBeVisible();
  await page.getByRole('button', { name: 'Enviar comentarios' }).click();
  await expect(
    page.getByRole('textbox', { name: '¿Qué falló o qué podría funcionar mejor?' }),
  ).toBeFocused();
});

test('the mobile drawer can change the workspace language', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.goto('/settings');
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Menu' });
  await drawer.locator('.account-language > summary').click();
  const spanish = drawer.getByRole('button', { name: 'Español', exact: true });
  await expect(spanish.locator('use')).toHaveAttribute('href', '/landing/language-flags.svg#es');
  await spanish.click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
});
