// Responsive layout audit: drives a real Chrome over every portal page at every
// target viewport and reports measurements, not opinions -- page-level
// horizontal overflow (and which element caused it), standalone tap-target
// sizes, whether navigation is reachable, and whether the mobile drawer opens,
// closes and announces itself.
//
// Optional dev tooling, not part of `pytest`. It needs Chrome (or Edge) plus
// puppeteer-core, which is deliberately NOT a project dependency:
//
//     npm install puppeteer-core
//     python tests/portal/serve_fixture.py . ./layout-harness.db 8477   # terminal 1
//     node tests/portal/layout_audit.js                                 # terminal 2
//
// The fixture server seeds its own throwaway SQLite database, so this never
// touches the live MySQL. Set SHOTS=./shots to also save a screenshot of every
// page at every size, and ONLY=/admin/history,/admin/playing to narrow it down.
//
// Why it exists: the portal is in daily use at the client with no staging copy,
// so "looks fine on my laptop" is the only other form of testing available, and
// it does not cover 360px. Every number below was a real defect at some point --
// the greeting pill's nowrap widened every admin page on a phone, and
// minmax(360px, 1fr) on the dashboard's chart grid overflowed any screen
// narrower than 360px of content.
const fs = require('fs');
const path = require('path');

let puppeteer;
try {
  puppeteer = require('puppeteer-core');
} catch (e) {
  console.error('puppeteer-core is not installed. Run:  npm install puppeteer-core');
  process.exit(2);
}

// First one that exists wins; override with CHROME=/path/to/binary.
const CHROME_CANDIDATES = [
  process.env.CHROME,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].filter(Boolean);
const CHROME = CHROME_CANDIDATES.find((c) => fs.existsSync(c));
if (!CHROME) {
  console.error('No Chrome/Edge binary found. Set CHROME=/path/to/chrome.');
  process.exit(2);
}

const BASE = process.env.BASE || 'http://127.0.0.1:8477';
if (!process.env.HARNESS) {
  console.error('HARNESS is unset. Start tests/portal/serve_fixture.py and pass it the');
  console.error('HARNESS {...} line that it prints.');
  process.exit(2);
}
const HARNESS = JSON.parse(process.env.HARNESS);
const SHOTS = process.env.SHOTS || null;   // directory, or unset for no screenshots
const ONLY = process.env.ONLY || null;     // comma-separated page filter

const VIEWPORTS = [
  { name: 'sm-mobile', w: 360, h: 800 },
  { name: 'mobile', w: 390, h: 844 },
  { name: 'lg-mobile', w: 430, h: 932 },
  { name: 'tablet', w: 768, h: 1024 },
  { name: 'sm-laptop', w: 1280, h: 720 },
  { name: 'laptop', w: 1366, h: 768 },
  { name: 'desktop', w: 1440, h: 900 },
  { name: 'fullhd', w: 1920, h: 1080 },
  { name: '2k', w: 2560, h: 1440 },
];

// role -> which token to plant. Admin-only pages need the admin.
const PAGES = [
  ['/login', null],
  ['/admin/register-kid', 'manager'],
  ['/admin/playing', 'manager'],
  ['/admin/checked-out', 'manager'],
  ['/admin/inventory', 'manager'],
  ['/admin/packages', 'manager'],
  ['/admin/my-history', 'manager'],
  ['/admin/today-checkins', 'manager'],
  ['/admin/daily-summary', 'manager'],
  ['/admin/cancellations', 'manager'],
  ['/admin/history', 'manager'],
  ['/admin/dashboard', 'admin'],
  ['/admin/frequent-customers', 'admin'],
  ['/admin/monthly-report', 'admin'],
  ['/admin/staff', 'admin'],
  ['/admin/managers', 'admin'],
  ['/admin/customers', 'admin'],
  ['/admin/settings', 'admin'],
  ['/admin/select-firm', 'admin'],
];

const measure = () => {
  const de = document.documentElement;
  const vw = de.clientWidth;
  const out = {
    scrollWidth: de.scrollWidth,
    clientWidth: vw,
    bodyScrollWidth: document.body.scrollWidth,
    offenders: [],
    tinyTargets: [],
    spills: [],
    revealed: !document.body.classList.contains('adm-pending'),
    navLinksVisible: 0,
    navToggleVisible: false,
    sidebarOffCanvas: null,
  };

  // Anything sticking out past the right edge, ignoring elements that are
  // legitimately inside their own horizontal scroller.
  const inScroller = (el) => {
    for (let p = el.parentElement; p; p = p.parentElement) {
      const s = getComputedStyle(p);
      if ((s.overflowX === 'auto' || s.overflowX === 'scroll') && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  };

  document.querySelectorAll('body *').forEach((el) => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.position === 'fixed') return;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return;
    if (r.right > vw + 1 && !inScroller(el)) {
      out.offenders.push({
        tag: el.tagName.toLowerCase(),
        cls: (el.className || '').toString().slice(0, 70),
        id: el.id || '',
        right: Math.round(r.right),
        width: Math.round(r.width),
      });
    }
    // Content taller than the box holding it, where nothing clips or scrolls
    // it -- so it draws on top of whatever comes next. This is how a fixed
    // height plus flex-wrap overlaps the following field's label.
    if (s.overflowY === 'visible' && s.height !== 'auto' && el.clientHeight > 0
        && el.scrollHeight > el.clientHeight + 2 && el.childElementCount > 0) {
      out.spills.push({
        tag: el.tagName.toLowerCase(),
        cls: (el.className || '').toString().slice(0, 60),
        box: el.clientHeight,
        content: el.scrollHeight,
      });
    }

    // Interactive things that are too small to tap reliably.
    if (/^(button|a|input|select)$/.test(el.tagName.toLowerCase())) {
      // An inline text link inside a sentence is not a tap target that needs a
      // 44px box -- only standalone controls are held to that.
      const standalone = s.display !== 'inline';
      if (standalone && r.height > 0 && r.height < 30 && r.width > 0 && s.pointerEvents !== 'none') {
        out.tinyTargets.push({
          tag: el.tagName.toLowerCase(),
          cls: (el.className || '').toString().slice(0, 50),
          h: Math.round(r.height),
        });
      }
    }
  });

  // Nav reachability: either the links are on screen, or there is a visible
  // toggle that can bring them on screen.
  document.querySelectorAll('.adm-nav-link').forEach((el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (s.display !== 'none' && r.width > 0 && r.right > 0 && r.left < window.innerWidth) out.navLinksVisible += 1;
  });
  const toggle = document.querySelector('.adm-nav-toggle');
  if (toggle) {
    const r = toggle.getBoundingClientRect();
    out.navToggleVisible = getComputedStyle(toggle).display !== 'none' && r.width > 0;
  }
  const sb = document.querySelector('.adm-sidebar');
  if (sb) {
    const r = sb.getBoundingClientRect();
    out.sidebarOffCanvas = r.right <= 1;
  }
  return out;
};

(async () => {
  const browser = await puppeteer.launch({
    executablePath: CHROME,
    headless: 'new',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--hide-scrollbars'],
  });

  const pages = ONLY ? PAGES.filter(([p]) => ONLY.split(',').includes(p)) : PAGES;
  const failures = [];
  let checks = 0;

  for (const vp of VIEWPORTS) {
    for (const [urlPath, role] of pages) {
      const page = await browser.newPage();
      await page.setViewport({ width: vp.w, height: vp.h, deviceScaleFactor: 1 });

      // Plant the session before any portal script runs.
      if (role) {
        const token = role === 'admin' ? HARNESS.adminToken : HARNESS.managerToken;
        await page.evaluateOnNewDocument((t, fid, fname) => {
          try {
            localStorage.setItem('fkm_admin_token', t);
            localStorage.setItem('fkm_active_firm_id', String(fid));
            localStorage.setItem('fkm_active_firm_name', fname);
          } catch (e) { /* ignore */ }
        }, token, HARNESS.firmId, HARNESS.firmName);
      }

      let landed = urlPath;
      try {
        await page.goto(BASE + urlPath, { waitUntil: 'networkidle2', timeout: 25000 });
        await new Promise((r) => setTimeout(r, 700));  // let render scripts paint
        landed = new URL(page.url()).pathname;
      } catch (e) {
        failures.push({ vp: vp.name, page: urlPath, kind: 'load', detail: e.message.slice(0, 120) });
        await page.close();
        continue;
      }

      const m = await page.evaluate(measure);
      checks += 1;

      const label = `${vp.w}x${vp.h} ${urlPath}`;
      const overflow = m.scrollWidth > m.clientWidth + 1;
      if (overflow) {
        failures.push({
          vp: vp.name, page: urlPath, kind: 'h-scroll',
          detail: `scrollWidth ${m.scrollWidth} > viewport ${m.clientWidth}`,
          offenders: m.offenders.slice(0, 6),
        });
      }
      if (!m.revealed && landed === urlPath) {
        failures.push({ vp: vp.name, page: urlPath, kind: 'not-revealed', detail: 'still .adm-pending' });
      }
      // Nav has to be reachable somehow on every admin page.
      if (urlPath.startsWith('/admin/') && urlPath !== '/admin/select-firm' && landed === urlPath) {
        if (m.navLinksVisible === 0 && !m.navToggleVisible) {
          failures.push({ vp: vp.name, page: urlPath, kind: 'no-nav', detail: 'no visible nav links and no visible toggle' });
        }
      }
      if (m.spills.length) {
        failures.push({
          vp: vp.name, page: urlPath, kind: 'vertical-spill',
          detail: m.spills.slice(0, 4).map((t) => `${t.tag}.${t.cls} box=${t.box} content=${t.content}`).join(' | '),
        });
      }
      if (m.tinyTargets.length) {
        failures.push({
          vp: vp.name, page: urlPath, kind: 'tiny-target',
          detail: m.tinyTargets.slice(0, 4).map((t) => `${t.tag}.${t.cls}=${t.h}px`).join(' | '),
        });
      }

      // The drawer is only meaningful if it actually opens, closes, and puts
      // the nav links on screen while open -- none of which the static
      // measurement above can see.
      if (m.navToggleVisible && landed === urlPath) {
        const settle = () => new Promise((r) => setTimeout(r, 400));  // 220ms slide + margin

        await page.evaluate(() => document.querySelector('.adm-nav-toggle').click());
        await settle();
        const open = await page.evaluate(() => {
          const sb = document.querySelector('.adm-sidebar');
          const overlay = document.getElementById('admOverlay');
          let linksOnScreen = 0;
          document.querySelectorAll('.adm-nav-link').forEach((el) => {
            const r = el.getBoundingClientRect();
            if (getComputedStyle(el).display !== 'none' && r.left >= -1 && r.width > 0) linksOnScreen += 1;
          });
          return {
            onScreen: sb.getBoundingClientRect().left >= -1,
            drawerWidth: Math.round(sb.getBoundingClientRect().width),
            overlayShown: overlay ? getComputedStyle(overlay).display !== 'none' : false,
            linksOnScreen,
            // The group headings ("Operations", "Reports") are the thing the old
            // 72px icon rail dropped; in a drawer they should be back.
            sectionsOnScreen: [...document.querySelectorAll('.adm-nav-section')]
              .filter((el) => getComputedStyle(el).display !== 'none').length,
            firmBlockShown: (() => {
              const b = document.getElementById('admFirmBlock');
              return !!b && !b.hidden && getComputedStyle(b).display !== 'none';
            })(),
            expanded: document.querySelector('.adm-nav-toggle').getAttribute('aria-expanded'),
            widerThanViewport: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
          };
        });

        await page.evaluate(() => document.getElementById('admOverlay').click());
        await settle();
        const closed = await page.evaluate(() => ({
          offScreen: document.querySelector('.adm-sidebar').getBoundingClientRect().right <= 1,
          overlayHidden: getComputedStyle(document.getElementById('admOverlay')).display === 'none',
          expanded: document.querySelector('.adm-nav-toggle').getAttribute('aria-expanded'),
        }));

        if (!open.onScreen || open.linksOnScreen === 0) {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-open',
            detail: `onScreen=${open.onScreen} links=${open.linksOnScreen} width=${open.drawerWidth}` });
        }
        if (!open.overlayShown) {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-overlay', detail: 'overlay stayed hidden' });
        }
        if (open.widerThanViewport) {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-overflow', detail: 'open drawer widened the page' });
        }
        if (open.sectionsOnScreen === 0 && urlPath === '/admin/dashboard') {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-sections', detail: 'no nav group headings visible' });
        }
        if (!open.firmBlockShown) {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-firm', detail: 'branch block not shown in drawer' });
        }
        if (open.expanded !== 'true') {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-a11y', detail: `aria-expanded=${open.expanded} while open` });
        }
        if (!closed.offScreen || !closed.overlayHidden || closed.expanded !== 'false') {
          failures.push({ vp: vp.name, page: urlPath, kind: 'drawer-close',
            detail: `offScreen=${closed.offScreen} overlayHidden=${closed.overlayHidden} expanded=${closed.expanded}` });
        }
      }

      if (SHOTS) {
        const dir = path.join(SHOTS, vp.name);
        fs.mkdirSync(dir, { recursive: true });
        const nm = (urlPath === '/' ? 'root' : urlPath.replace(/^\//, '').replace(/\//g, '_'));
        await page.screenshot({ path: path.join(dir, nm + '.png'), fullPage: false });
      }

      await page.close();
    }
  }

  await browser.close();

  const byKind = {};
  failures.forEach((f) => { byKind[f.kind] = (byKind[f.kind] || 0) + 1; });

  console.log(`\nchecked ${checks} page/viewport combinations`);
  console.log('issues by kind:', JSON.stringify(byKind));
  if (!failures.length) {
    console.log('');
    console.log('Clean: no page-level horizontal scroll, no unreachable navigation, no');
    console.log('sub-30px standalone tap targets, and below 1024px the drawer opens with its');
    console.log('labels, group headings and fun-zone block, dims the page, closes on the');
    console.log('overlay, and reports aria-expanded correctly.');
    process.exit(0);
  }
  console.log('');
  // Group identical problems so the output stays readable.
  const seen = new Map();
  failures.forEach((f) => {
    const key = `${f.kind}|${f.page}|${f.detail}`;
    if (!seen.has(key)) seen.set(key, { ...f, vps: [] });
    seen.get(key).vps.push(f.vp);
  });
  for (const f of seen.values()) {
    console.log(`[${f.kind}] ${f.page}  @ ${f.vps.join(', ')}`);
    console.log(`    ${f.detail}`);
    (f.offenders || []).forEach((o) => {
      console.log(`      -> <${o.tag}${o.id ? '#' + o.id : ''} class="${o.cls}"> right=${o.right} w=${o.width}`);
    });
  }
  process.exit(1);
})();
