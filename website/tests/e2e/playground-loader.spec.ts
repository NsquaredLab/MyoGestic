import { expect, test, type Page } from '@playwright/test';

// A stand-in for Pyodide: every download waits for `next()`, and the app's start freezes the page like the real one.
const PYODIDE = `
    const wait = () => new Promise((done, fail) => { window.next = done; window.fail = m => fail(new Error(m)); });
    const install = Object.assign(wait, { callKwargs: wait });
    window.loadPyodide = async () => (await wait(), {
        canvas: { setCanvas2D() {} }, _api: {}, FS: { mkdirTree() {}, writeFile() {} },
        loadPackage: async () => {}, pyimport: () => ({ install }),
        runPython() { window.started = true; for (const t = performance.now(); performance.now() - t < 300;); },
    });`;

async function open(page: Page) {
    await page.route('**/pyodide.js', route => route.fulfill({ contentType: 'text/javascript', body: PYODIDE }));
    await page.route('**/wheels/manifest.json*', route => route.fulfill({ json: { wheel: 'myogestic.whl' } }));
    await page.goto('/MyoGestic/playground/');
}
const next = (page: Page) => page.evaluate(() => {
    const { next } = window as any;
    delete (window as any).next;
    next();
});
const waiting = (page: Page) => page.waitForFunction(() => 'next' in window, null, { polling: 20 });

test('the logo gets one take for each finished stage and the app opens', async ({ page }) => {
    await open(page);
    const takes = page.locator('#loader .train .in');
    for (const [done, text] of ['Loading Python…', 'Loading the interface…', 'Loading the packages…', 'Loading MyoGestic…'].entries()) {
        await waiting(page);
        await expect(page.getByRole('status')).toHaveText(text);
        await expect(takes).toHaveCount(done);
        await next(page);
    }
    await expect(page.locator('#loader')).toHaveCount(0);
    expect(await page.evaluate(() => (window as any).started)).toBe(true);
});

test('the app starts in a background tab, where no frame is drawn', async ({ page }) => {
    await page.addInitScript(() => { window.requestAnimationFrame = () => 0; });
    await open(page);
    for (let i = 0; i < 4; i++) { await waiting(page); await next(page); }
    await expect(page.locator('#loader')).toHaveCount(0);
});

test('an error stops the logo and says what went wrong', async ({ page }) => {
    await open(page);
    await waiting(page);
    await page.evaluate(() => (window as any).fail('no network'));
    await expect(page.getByRole('status')).toHaveText('Error: no network');
    await expect(page.locator('#logo')).toBeVisible();
    const running = () => page.evaluate(() => document.getAnimations().filter(a => a.playState === 'running').length);
    await expect.poll(running).toBe(0);
});

test('nothing moves when the visitor asked for less motion', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await open(page);
    await waiting(page);
    await next(page);
    await waiting(page);
    await expect(page.locator('#loader .train .in')).toHaveCount(1);
    expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
});
