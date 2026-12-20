// Map interpretation citations to URLs (dropping unknown IDs), assemble the final report JSON,
// and sign the callback for the backend: HMAC-SHA256 over "<timestamp>.<body>".
const crypto = require('crypto');
const ctx = $input.first().json;
const s = ctx.synthesis;

const byId = new Map(ctx.evidence.map((e) => [e.id, e]));
let refsDropped = 0;
function refs(ids) {
  const out = [];
  for (const id of ids || []) {
    if (byId.has(id)) out.push(byId.get(id).url);
    else refsDropped++;
  }
  return [...new Set(out)];
}
const interp = (x) => ({ text: x.text, sources: refs(x.evidence_ids), type: 'interpretation' });
const names = new Set(ctx.profiles.map((p) => p.name));
const fixName = (n) => (names.has(n) ? n : [...names].find((x) => x.toLowerCase() === String(n).toLowerCase()) || n);

const report = {
  schema_version: '1.0',
  analysis_id: ctx.analysis_id,
  generated_at: new Date().toISOString(),
  model: [...new Set(ctx.models)].join(', ') || ($env.ANTHROPIC_MODEL || 'claude-opus-5-5'),
  subject: ctx.subject,
  competitors: ctx.competitors,
  priorities: ctx.priorities,
  executive_summary: interp(s.executive_summary),
  profiles: ctx.profiles.map((p) => ({
    ...p,
    dimensions: Object.fromEntries(Object.entries(p.dimensions).map(([k, d]) => [k, { status: d.status, claims: d.claims.map(({ text, sources }) => ({ text, sources })) }])),
  })),
  comparison_table: ctx.comparison_table,
  similarities: s.similarities.map(interp),
  differences: s.differences.map(interp),
  key_differentiators: s.key_differentiators.map((d) => ({ company: fixName(d.company), ...interp(d) })),
  strengths_weaknesses: s.strengths_weaknesses.map((w) => ({ company: fixName(w.company), strengths: w.strengths.map(interp), weaknesses: w.weaknesses.map(interp) })),
  market_gaps: s.market_gaps.map(interp),
  opportunities: s.opportunities.map(interp),
  threats: s.threats.map(interp),
  recommendations: s.recommendations
    .map((r) => ({ priority: r.priority, title: r.title, rationale: r.rationale, expected_impact: r.expected_impact, sources: refs(r.evidence_ids), type: 'interpretation' }))
    .sort((a, b) => a.priority - b.priority),
  sources: ctx.evidence.map((e) => ({ id: e.id, company: e.company, url: e.url, title: e.title, fetched_at: e.fetched_at, category: e.category, truncated: e.truncated })),
  research_log: ctx.research_log,
  limitations: [
    'Research covers only publicly reachable pages of each official website (homepage plus up to four linked pricing/product/customer/about pages), fetched at the time shown. Third-party reviews, news and paid databases were not used.',
    'Pages that need JavaScript to render, block automated access, or are disallowed by robots.txt were not read; see research_log. Anything not found is marked "Not publicly available", which does not mean it does not exist.',
    'Page text is truncated to a fixed length per page, so details further down long pages may be missed.',
    'Interpretation sections are AI-generated reasoning over the cited facts and should be reviewed by a person before decisions are made.',
  ],
  validation: { ...ctx.validation, interpretation_refs_dropped: refsDropped },
};

const body = JSON.stringify({ analysis_id: ctx.analysis_id, execution_id: $execution.id, status: 'completed', report });
const timestamp = String(Math.floor(Date.now() / 1000));
const signature = crypto.createHmac('sha256', String($env.N8N_CALLBACK_SECRET || '')).update(`${timestamp}.${body}`).digest('hex');
return [{ json: { body, timestamp, signature } }];
