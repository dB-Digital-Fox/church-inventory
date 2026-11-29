// Regenerate the README screenshots:
//   DATA_DIR=/tmp/demo python scripts/seed_demo.py
//   DATA_DIR=/tmp/demo SCHEDULER=0 gunicorn -b 127.0.0.1:8123 wsgi:app &
//   node scripts/screenshots.js http://127.0.0.1:8123 docs/screenshots
const { chromium } = require('playwright');

const [base = 'http://127.0.0.1:8123', out = 'docs/screenshots'] = process.argv.slice(2);

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 1, colorScheme: 'light' });
  const p = await ctx.newPage();
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });

  await p.goto(base + '/login');
  await p.fill('input[name=username]', 'admin');
  await p.fill('input[name=password]', 'demo password 1');
  await Promise.all([p.waitForNavigation(), p.click('button.primary')]);

  const shot = async (url, name, opts = {}) => {
    await p.goto(base + url, { waitUntil: 'networkidle' });
    // full-page captures would repeat the sticky header in the middle of the image
    if (opts.full) await p.addStyleTag({ content: '.topbar { position: static !important; }' });
    if (opts.before) await opts.before(p);
    await p.waitForLoadState('networkidle');
    await p.screenshot({ path: `${out}/${name}.png`, fullPage: opts.full ?? false, clip: opts.clip });
    console.log('saved', name);
  };
  const first = async (sel) => (await p.locator(sel).first().getAttribute('href'));

  await shot('/', 'dashboard', { full: true });
  await shot('/items/', 'inventory');
  await p.goto(base + '/items/?q=Projector');
  const itemUrl = await first('table a[href^="/items/"]');
  await shot(itemUrl, 'item', { full: true, before: async pg => { await pg.click('details.history summary'); } });
  await p.goto(base + '/events/');
  await shot('/events/', 'events');
  await p.goto(base + '/events/?q=Advent+concert');
  const evUrl = await first('table a[href^="/events/"]');
  await shot(evUrl, 'event', { full: true });
  await shot('/reservations/', 'reservations');
  // clash warning while booking
  await shot('/reservations/new', 'reservation-clash', { full: true, before: async pg => {
    const v = await pg.locator('select[name=item_id] option', { hasText: 'Projector' }).getAttribute('value');
    await pg.selectOption('select[name=item_id]', v);
    const concert = await pg.locator('select[name=event_id] option', { hasText: 'Advent concert' }).textContent();
    const day = concert.trim().split(' ')[0].split('.').reverse().join('-');
    await pg.fill('input[name=start_at]', `${day}T16:00`);
    await pg.fill('input[name=end_at]', `${day}T19:00`);
    await pg.locator('input[name=end_at]').dispatchEvent('change');
    await pg.waitForSelector('#availability p');
    await pg.locator('textarea[name=purpose]').fill('Film night for the youth group');
    await pg.locator('h1').click();
  } });
  await shot('/items/?kind=space', 'rooms');
  await shot('/maintenance/', 'maintenance', { full: true });
  await p.goto(base + '/reports/');
  await shot('/reports/assets', 'assets-report', { full: true });
  await shot('/rosters/', 'rosters', { full: true });
  await p.goto(base + '/events/?q=2nd+Sunday');
  const sundayUrl = await first('table a[href^="/events/"]');
  await shot(sundayUrl, 'event-roster', { full: true });
  await p.goto(base + '/events/?q=Youth+worship');
  const worshipUrl = await first('table a[href^="/events/"]');
  await p.goto(base + worshipUrl, { waitUntil: 'networkidle' });
  await p.locator('#sound').screenshot({ path: `${out}/event-sound.png` });
  console.log('saved event-sound');
  await shot('/sound/1/equipment?category=Audio+%26+video', 'sound-equipment', { full: true });
  await p.goto(base + '/items/import/', { waitUntil: 'networkidle' });
  await shot('/items/import/', 'import', { full: true });
  await p.setInputFiles('input[name=file]', 'examples/import/06-invoice.xlsx');
  await Promise.all([p.waitForNavigation(), p.click('form.card button.primary')]);
  await p.addStyleTag({ content: '.topbar { position: static !important; }' });
  await p.screenshot({ path: `${out}/import-preview.png`, fullPage: true });
  console.log('saved import-preview');
  await shot('/reports/', 'reports');
  await shot('/reports/events', 'event-summary', { full: true });
  await shot('/audit/', 'audit-log');
  await shot('/people/', 'people');
  await p.goto(base + '/profile', { waitUntil: 'networkidle' });
  await p.locator('details summary', { hasText: 'How to add it' }).click();
  await p.locator('section.card', { has: p.locator('h2', { hasText: 'Calendar' }) }).screenshot({ path: `${out}/calendar.png` });
  console.log('saved calendar');
  await p.goto(base + '/items/');
  await shot('/items/labels?' + (await p.locator('input[name=id]').evaluateAll(els => els.slice(0, 6).map(e => 'id=' + e.value).join('&'))), 'qr-labels', { clip: { x: 0, y: 0, width: 1280, height: 380 } });

  // Slovak + mobile
  const sk = await ctx.newPage();
  await sk.goto(base + '/items/');
  await sk.locator('.sidebar .langbutton').click();
  await sk.waitForLoadState('networkidle');
  await sk.screenshot({ path: `${out}/inventory-sk.png` });
  console.log('saved inventory-sk');
  await sk.locator('.sidebar .langbutton').click();
  await sk.waitForLoadState('networkidle');
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: 'dark' });
  await mobile.addCookies(await ctx.cookies());
  const m = await mobile.newPage();
  await m.goto(base + '/', { waitUntil: 'networkidle' });
  await m.screenshot({ path: `${out}/mobile-dark.png` });
  console.log('saved mobile-dark');
  const ml = await mobile.newPage();
  await ml.goto(base + '/m/?item=3', { waitUntil: 'networkidle' });
  await ml.waitForSelector('#checkform:not([hidden])');
  await ml.fill('#checkform textarea[name=note]', 'Two chairs wobbly, set aside');
  await ml.evaluate(() => window.scrollTo(0, 0));
  await ml.screenshot({ path: `${out}/mobile-quick-check.png` });
  console.log('saved mobile-quick-check');
  const mm = await mobile.newPage();
  await mm.goto(base + '/', { waitUntil: 'networkidle' });
  await mm.locator('.tabbar label').click();
  await mm.waitForTimeout(400);
  await mm.screenshot({ path: `${out}/mobile-menu.png` });
  console.log('saved mobile-menu');
  const darkDesk = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 1, colorScheme: 'dark' });
  await darkDesk.addCookies(await ctx.cookies());
  const dd = await darkDesk.newPage();
  await dd.goto(base + '/', { waitUntil: 'networkidle' });
  await dd.screenshot({ path: `${out}/dashboard-dark.png` });
  console.log('saved dashboard-dark');
  // public gallery, as a visitor without an account sees it
  const anon = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 1, colorScheme: 'light' });
  const a = await anon.newPage();
  await a.goto(base + '/gallery/', { waitUntil: 'networkidle' });
  await a.screenshot({ path: `${out}/gallery-public.png` });
  console.log('saved gallery-public');

  await browser.close();
  if (errors.length) { console.error('Browser errors:', errors); process.exit(1); }
})();
