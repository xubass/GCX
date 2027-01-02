// Loaded by Codex's own sandboxed Node process. GCX never runs the test callback.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { execFileSync } = require('node:child_process');

function chromium() {
  for (const name of ['playwright', 'playwright-core']) {
    let entry;
    try {
      entry = require.resolve(name, { paths: [process.cwd()] });
    } catch (err) {
      if (err.code === 'MODULE_NOT_FOUND') continue;
      throw err;
    }
    return require(entry).chromium;
  }
  // Python Playwright ships the JS driver too. Only locate it with Python.
  // Initializing asyncio on Windows can hang in socketpair before launch.
  let driver;
  try {
    driver = execFileSync('python.exe', ['-I', '-B', '-X', 'utf8', '-c',
      'from pathlib import Path; import playwright; print(Path(playwright.__file__).parent / "driver" / "package")'],
      { encoding: 'utf8', timeout: 4000, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] }).trim();
  } catch {
    throw new Error('No local Node or Python Playwright driver available');
  }
  return require(driver).chromium;
}

module.exports = async function check(entry, test) {
  let browser;
  let stage = 'entry';
  const timer = setTimeout(() => {
    console.error('Browser check timed out during ' + stage);
    process.exit(1);
  }, 25000);
  try {
    assert.equal(typeof test, 'function', 'Provide a page test callback');
    const file = fs.realpathSync(entry);
    const rel = path.relative(fs.realpathSync('.'), file);
    assert(!path.isAbsolute(entry) && !path.isAbsolute(rel) && !rel.startsWith('..' + path.sep)
      && /\.html?$/i.test(file) && fs.statSync(file).isFile(), 'Expected a local HTML file under the working directory');
    stage = 'driver';
    const engine = chromium();
    stage = 'launch';
    browser = await engine.launch({ headless: true, timeout: 7000 });
    stage = 'page';
    const page = await browser.newPage({ offline: true, serviceWorkers: 'block', acceptDownloads: false,
      viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(pathToFileURL(file).href, { waitUntil: 'load' });
    stage = 'interaction';
    await test(page, assert);
    assert.equal(errors.length, 0, errors[0]);
    console.log('Chromium', browser.version(), 'offline check completed', page.viewportSize());
  } catch (err) {
    console.error('Browser check failed during ' + stage + ':', String(err.message || err).slice(0, 800));
    process.exitCode = 1;
  } finally {
    stage = 'close';
    try {
      if (browser) await browser.close();
    } finally {
      clearTimeout(timer);
    }
  }
};
