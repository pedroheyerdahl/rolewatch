// Run with the preview server running: node --test tests/decisions.test.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const { resolve } = require('node:path');
const { chromium } = createRequire(resolve(__dirname, '../../../web/package.json'))('@playwright/test');
const root = process.env.ROLEWATCH_PREVIEW_URL || 'http://127.0.0.1:4178';
let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });
async function promptSkip(page, id) {
  await page.locator('[data-job="'+id+'"]').click();
  await page.getByRole('button', {name:'Skip', exact:true}).click();
}
async function skipped(page) {
  await page.goto(root+'/#skipped');
  await page.locator('.role').first().waitFor();
  return page.locator('.role').evaluateAll(nodes => nodes.map(node=>node.dataset.job).sort());
}

test('Back cancels the pending skip before the selected job changes', async t => {
  const context=await browser.newContext(); t.after(()=>context.close());
  const p=await context.newPage();
  await p.goto(root+'/#applications');
  await p.locator('[data-nav="inbox"]').click();
  await promptSkip(p,'meridian');
  await p.goBack();
  await p.getByRole('heading',{name:'Applications',exact:true}).waitFor();
  assert.equal(await p.locator('#feedback-dialog[open]').count(),0);
  assert.deepEqual(await skipped(p),['canvas']);
});

test('two tabs keep independent skips, reasons and Undo', async t => {
  const context=await browser.newContext(); t.after(()=>context.close());
  const a=await context.newPage(), b=await context.newPage(), observer=await context.newPage();
  await Promise.all([a.goto(root),b.goto(root)]);
  await promptSkip(a,'meridian'); await promptSkip(b,'northstar');
  await a.locator('#feedback-reason').selectOption('skill-gap');
  await b.locator('#feedback-reason').selectOption('compensation');
  await a.locator('.feedback-save').click(); await b.locator('.feedback-save').click();
  assert.deepEqual(await skipped(observer),['canvas','meridian','northstar']);
  for(const [id,reason] of [['meridian','skill-gap'],['northstar','compensation']]){
    await observer.locator('[data-job="'+id+'"]').click();
    assert.equal(await observer.locator('.decision-note span').innerText(),await observer.evaluate(r=>screenFeedback.label(r),reason));
  }
  await a.getByRole('button',{name:'Undo',exact:true}).click(); await observer.reload();
  assert.deepEqual(await skipped(observer),['canvas','northstar']);
});

test('legacy decisions survive a restore, an edit in another tab and stale Undo', async t => {
  const context=await browser.newContext(); t.after(()=>context.close());
  const a=await context.newPage(), b=await context.newPage();
  await a.goto(root);
  await a.evaluate(()=>localStorage.setItem('rolewatch-preview-decisions-v1',JSON.stringify({
    meridian:{queue:'skipped'},northstar:{queue:'saved'}
  })));
  await a.reload(); await b.goto(root);
  assert.deepEqual(await skipped(a),['canvas','meridian']);
  await a.locator('[data-job="meridian"]').click();
  await a.getByRole('button',{name:'Restore to inbox',exact:true}).click();
  await b.locator('[data-job="meridian"]').waitFor();
  await promptSkip(b,'meridian');
  await b.locator('#feedback-reason').selectOption('location');
  await b.locator('.feedback-save').click();
  await a.getByRole('button',{name:'Undo',exact:true}).click();
  await a.getByText('This role changed in another tab. Review its latest decision.').waitFor();
  await a.reload();
  await a.locator('[data-job="meridian"]').click();
  assert.equal(await a.locator('.decision-note span').innerText(),await a.evaluate(()=>screenFeedback.label('location')));
  await b.goto(root+'/#inbox');
  await b.locator('[data-job="northstar"]').waitFor();
});
