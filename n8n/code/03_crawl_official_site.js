// Polite, robots.txt-aware research of ONE company's official website.
// Mode: run once for each item (one item per company).
//
// 1. Fetch /robots.txt and obey Allow/Disallow for our user agent (RFC 9309 semantics).
// 2. Fetch the homepage, discover likely pricing / product / customers / about pages
//    on the same site, and fetch up to MAX_PAGES pages in total.
// 3. Keep plain text (no scripts/styles) with the URL and title, so every fact can be cited.
// No logins, no paywalls, no bypassing: anything not publicly fetchable is skipped and logged.

const { URL } = require('url'); // not globals inside the n8n Code sandbox
const timers = require('timers');

const USER_AGENT = 'CompetitiveAnalysisPoC/1.0 (research bot for a proof of concept; respects robots.txt)';
const UA_TOKEN = 'competitiveanalysispoc';
const MAX_PAGES = Number($env.RESEARCH_MAX_PAGES_PER_COMPANY || 5);
const MAX_CHARS_PER_PAGE = Number($env.RESEARCH_MAX_CHARS_PER_PAGE || 6000);
const TIMEOUT_MS = 15000;
const DELAY_MS = 600; // pause between requests to the same site

const company = $json.company;
const log = [];
const evidence = [];
const sleep = (ms) => new Promise((r) => timers.setTimeout(r, ms));

async function get(url) {
  try {
    const res = await this.helpers.httpRequest({
      method: 'GET',
      url,
      headers: { 'User-Agent': USER_AGENT, Accept: 'text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5' },
      timeout: TIMEOUT_MS,
      returnFullResponse: true,
      ignoreHttpStatusErrors: true,
      json: false,
    });
    const body = typeof res.body === 'string' ? res.body : Buffer.isBuffer(res.body) ? res.body.toString('utf8') : JSON.stringify(res.body ?? '');
    return { status: res.statusCode, headers: res.headers || {}, body };
  } catch (e) {
    return { status: 0, headers: {}, body: '', error: String(e.message || e).slice(0, 200) };
  }
}
const fetchUrl = get.bind(this);

// ---------- robots.txt ----------
function parseRobots(txt) {
  const groups = [];
  let cur = null;
  let lastWasAgent = false;
  for (const raw of txt.split(/\r?\n/)) {
    const line = raw.replace(/#.*/, '').trim();
    const idx = line.indexOf(':');
    if (!line || idx < 0) continue;
    const key = line.slice(0, idx).trim().toLowerCase();
    const val = line.slice(idx + 1).trim();
    if (key === 'user-agent') {
      if (!cur || !lastWasAgent) { cur = { agents: [], rules: [] }; groups.push(cur); }
      cur.agents.push(val.toLowerCase());
      lastWasAgent = true;
    } else {
      lastWasAgent = false;
      if (cur && (key === 'allow' || key === 'disallow')) cur.rules.push({ allow: key === 'allow', path: val });
    }
  }
  const specific = groups.filter((g) => g.agents.some((a) => a !== '*' && UA_TOKEN.includes(a)));
  const chosen = specific.length ? specific : groups.filter((g) => g.agents.includes('*'));
  return chosen.flatMap((g) => g.rules).filter((r) => r.path !== '');
}
function ruleRegex(p) {
  const anchored = p.endsWith('$');
  const body = (anchored ? p.slice(0, -1) : p).split('*').map((s) => s.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('.*');
  return new RegExp('^' + body + (anchored ? '$' : ''));
}
function robotsAllows(rules, url) {
  if (rules === 'deny-all') return false;
  const u = new URL(url);
  const path = u.pathname + u.search;
  let best = null;
  for (const r of rules) {
    if (ruleRegex(r.path).test(path) && (!best || r.path.length > best.path.length || (r.path.length === best.path.length && r.allow))) best = r;
  }
  return !best || best.allow;
}

// ---------- HTML helpers ----------
const decode = (s) => s
  .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
  .replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
  .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
  .replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)));
function pageTitle(html) {
  const m = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  return m ? decode(m[1]).replace(/\s+/g, ' ').trim().slice(0, 200) : null;
}
function metaDescription(html) {
  const m = html.match(/<meta[^>]+name=["']description["'][^>]*>/i) || html.match(/<meta[^>]+property=["']og:description["'][^>]*>/i);
  const c = m && m[0].match(/content=["']([^"']*)["']/i);
  return c ? decode(c[1]).trim() : '';
}
function htmlToText(html) {
  let s = html
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<(script|style|noscript|svg|template|iframe|head)[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<(br|\/p|\/div|\/li|\/h[1-6]|\/tr|\/section|\/article|\/td|\/th)[^>]*>/gi, '\n')
    .replace(/<[^>]+>/g, ' ');
  s = decode(s).replace(/[ \t\f\v]+/g, ' ').replace(/\s*\n\s*/g, '\n').replace(/\n{2,}/g, '\n');
  return s.trim();
}
const CATEGORIES = [
  { name: 'pricing', re: /(pricing|plans|price|subscribe|editions)/i, score: 10 },
  { name: 'product', re: /(features?|product|platform|solutions?|capabilit|how-it-works|tour)/i, score: 8 },
  { name: 'customers', re: /(customers?|case-stud|stories|testimonials)/i, score: 6 },
  { name: 'about', re: /(about|company|why-|mission)/i, score: 5 },
  { name: 'enterprise', re: /(enterprise|compare|vs-|alternatives?|industries|use-cases?)/i, score: 4 },
];
const SKIP = /(login|log-in|signin|sign-in|signup|sign-up|register|account|careers|jobs|legal|privacy|terms|cookie|gdpr|status\.|support\.|help\.|docs\.|\/docs\/|\/blog\/.+|\.pdf$|\.(png|jpe?g|gif|svg|webp|zip|mp4)$|mailto:|tel:|javascript:)/i;
function discoverLinks(html, baseUrl) {
  const base = new URL(baseUrl);
  const root = base.hostname.replace(/^www\./, '');
  const found = new Map();
  const re = /<a\b[^>]*href=["']([^"'#]+)["'][^>]*>([\s\S]*?)<\/a>/gi;
  let m;
  while ((m = re.exec(html))) {
    let u;
    try { u = new URL(decode(m[1]), base); } catch { continue; }
    if (!['http:', 'https:'].includes(u.protocol)) continue;
    const host = u.hostname.replace(/^www\./, '');
    if (host !== root) continue; // same site only
    u.hash = '';
    u.search = '';
    const href = u.toString();
    if (SKIP.test(href) || href === base.toString()) continue;
    const text = htmlToText(m[2]).toLowerCase();
    const hay = u.pathname.toLowerCase() + ' ' + text;
    for (const c of CATEGORIES) {
      if (c.re.test(hay)) {
        const depthPenalty = u.pathname.split('/').filter(Boolean).length;
        const score = c.score - depthPenalty;
        const prev = found.get(href);
        if (!prev || prev.score < score) found.set(href, { url: href, category: c.name, score });
        break;
      }
    }
  }
  // Best link per category first, then the rest by score.
  const all = [...found.values()].sort((a, b) => b.score - a.score);
  const picked = [];
  const seenCat = new Set();
  for (const l of all) if (!seenCat.has(l.category)) { picked.push(l); seenCat.add(l.category); }
  for (const l of all) if (!picked.includes(l)) picked.push(l);
  return picked;
}

// ---------- crawl ----------
const home = new URL(company.website);
const origin = home.origin;

let rules = [];
const robots = await fetchUrl(origin + '/robots.txt');
if (robots.status >= 200 && robots.status < 300) {
  rules = parseRobots(robots.body);
  log.push({ url: origin + '/robots.txt', outcome: 'fetched', detail: `${rules.length} rules apply to us` });
} else if (robots.status >= 400 && robots.status < 500) {
  log.push({ url: origin + '/robots.txt', outcome: 'not_found', detail: `HTTP ${robots.status}: no restrictions published` });
} else {
  rules = 'deny-all'; // RFC 9309: server errors / unreachable robots.txt => assume full disallow
  log.push({ url: origin + '/robots.txt', outcome: 'unreachable', detail: robots.error || `HTTP ${robots.status}; not crawling this site` });
}

const queue = [{ url: home.toString(), category: 'homepage' }];
const visited = new Set();
let discovered = false;

while (queue.length && evidence.length < MAX_PAGES) {
  const { url, category } = queue.shift();
  if (visited.has(url)) continue;
  visited.add(url);
  if (!robotsAllows(rules, url)) {
    log.push({ url, outcome: 'blocked_by_robots', detail: 'Disallowed by robots.txt; not fetched' });
    continue;
  }
  if (visited.size > 1) await sleep(DELAY_MS);
  const res = await fetchUrl(url);
  const ctype = String(res.headers['content-type'] || '');
  if (res.status === 401 || res.status === 403) {
    log.push({ url, outcome: 'access_denied', detail: `HTTP ${res.status}; not bypassed` });
    continue;
  }
  if (res.status < 200 || res.status >= 300) {
    log.push({ url, outcome: 'error', detail: res.error || `HTTP ${res.status}` });
    continue;
  }
  if (ctype && !/html|text\/plain/i.test(ctype)) {
    log.push({ url, outcome: 'skipped', detail: `content-type ${ctype}` });
    continue;
  }
  const meta = metaDescription(res.body);
  let text = htmlToText(res.body);
  if (meta && !text.includes(meta)) text = meta + '\n' + text;
  if (text.length > 0) {
    evidence.push({
      id: `${company.prefix}${evidence.length + 1}`,
      company: company.name,
      url,
      category,
      title: pageTitle(res.body),
      fetched_at: new Date().toISOString(),
      text: text.slice(0, MAX_CHARS_PER_PAGE),
      truncated: text.length > MAX_CHARS_PER_PAGE,
    });
    log.push({ url, outcome: 'fetched', detail: `${Math.min(text.length, MAX_CHARS_PER_PAGE)} characters kept${text.length < 200 ? ' (very little text: the page may need JavaScript to render)' : ''}` });
  }
  if (!discovered) {
    discovered = true;
    for (const l of discoverLinks(res.body, url)) queue.push({ url: l.url, category: l.category });
  }
}

return {
  json: {
    analysis_id: $json.analysis_id,
    priorities: $json.priorities,
    company,
    evidence,
    research_log: log.map((l) => ({ company: company.name, ...l })),
  },
};
