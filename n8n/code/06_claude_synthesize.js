// LLM pass 2: strategic interpretation for the customer, grounded in the validated facts.
// Mode: run once for all items (single item). Output items are labelled "interpretation".
//@include _claude_client.js

const ctx = $input.first().json;

const item = {
  type: 'object',
  properties: { text: { type: 'string' }, evidence_ids: { type: 'array', items: { type: 'string' } } },
  required: ['text', 'evidence_ids'],
  additionalProperties: false,
};
const list = { type: 'array', items: item };
const companyItem = {
  type: 'object',
  properties: { company: { type: 'string' }, text: { type: 'string' }, evidence_ids: { type: 'array', items: { type: 'string' } } },
  required: ['company', 'text', 'evidence_ids'],
  additionalProperties: false,
};
const schema = {
  type: 'object',
  properties: {
    executive_summary: item,
    similarities: list,
    differences: list,
    key_differentiators: { type: 'array', items: companyItem },
    strengths_weaknesses: {
      type: 'array',
      items: {
        type: 'object',
        properties: { company: { type: 'string' }, strengths: list, weaknesses: list },
        required: ['company', 'strengths', 'weaknesses'],
        additionalProperties: false,
      },
    },
    market_gaps: list,
    opportunities: list,
    threats: list,
    recommendations: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          priority: { type: 'integer' },
          title: { type: 'string' },
          rationale: { type: 'string' },
          expected_impact: { type: 'string' },
          evidence_ids: { type: 'array', items: { type: 'string' } },
        },
        required: ['priority', 'title', 'rationale', 'expected_impact', 'evidence_ids'],
        additionalProperties: false,
      },
    },
  },
  required: ['executive_summary', 'similarities', 'differences', 'key_differentiators', 'strengths_weaknesses', 'market_gaps', 'opportunities', 'threats', 'recommendations'],
  additionalProperties: false,
};

// Facts only (already validated), compact, with their evidence IDs.
const facts = ctx.profiles.map((p) => ({
  company: p.name,
  role: p.role === 'subject' ? 'OUR CUSTOMER' : 'competitor',
  summary: p.summary.text,
  dimensions: Object.fromEntries(
    Object.entries(p.dimensions).map(([k, d]) => [k, d.status === 'available' ? d.claims.map((c) => `${c.text} [${c.evidence_ids.join(',')}]`) : 'UNAVAILABLE (not found on public pages)'])
  ),
}));

const priorities = ctx.priorities.length ? ctx.priorities.join(', ') : 'none specified (balanced view)';
const system = [
  `You are a senior strategy consultant writing a competitive analysis for ${ctx.subject.name}, your client.`,
  'You receive verified facts extracted from the three companies\' official websites. Each fact ends with its evidence IDs in brackets.',
  'Your job is interpretation: explain what the comparison MEANS for the client and what they should do. Do not just restate the facts.',
  'Rules:',
  '- Ground every point in the facts and cite the evidence IDs of the facts it builds on. Use only IDs that appear in the facts.',
  '- Do not introduce new facts (prices, features, customer names, numbers) that are not in the facts provided.',
  '- Where data is UNAVAILABLE, treat it as unknown. You may point out that it is not public (e.g. sales-led pricing), but do not speculate about the value.',
  '- Be specific to these three companies; avoid generic advice that would fit any business.',
  `- Weight the analysis toward the client\'s priorities: ${priorities}.`,
  '- strengths_weaknesses: one entry per company (all three), 2-4 strengths and 2-4 weaknesses each, written relative to the other two.',
  '- key_differentiators: what genuinely sets each company apart (at least one per company).',
  '- market_gaps: needs that none of the three appears to address well, based on what is and is not visible.',
  '- opportunities and threats are for the client. 3-5 each.',
  '- recommendations: 4-6 concrete actions for the client, priority 1 = most important. Each needs a rationale tied to the comparison and an expected impact.',
  '- executive_summary: 4-6 sentences a busy executive can act on.',
  '- Company names in your output must match exactly: ' + ctx.profiles.map((p) => `"${p.name}"`).join(', ') + '.',
].join('\n');
const user = `Client: ${ctx.subject.name}${ctx.subject.description ? ` (client's own description: ${ctx.subject.description})` : ''}\nCompetitors: ${ctx.competitors.map((c) => c.name).join(' and ')}\n\nVerified facts (JSON):\n${JSON.stringify(facts, null, 1)}`;

const out = await callClaude(this, { system, user, schema, effort: 'high', maxTokens: 16000, label: 'synthesize' });
return [{ json: { ...ctx, synthesis: out.parsed, models: [...ctx.models, out.model] } }];
