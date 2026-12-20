// Verify the backend's HMAC signature and validate the request shape.
// Runs once per webhook call. Output decides the HTTP response (202 / 400 / 401).
// Only the signature is sent, never the secret, so n8n's stored execution data holds no secret.
const crypto = require('crypto');
const { URL } = require('url'); // not a global inside the n8n Code sandbox
const input = $input.first().json;
const headers = input.headers || {};

const secret = String($env.N8N_WEBHOOK_SECRET || '');
const ts = String(headers['x-signature-timestamp'] || '');
const provided = String(headers['x-signature'] || '');
const fresh = /^\d+$/.test(ts) && Math.abs(Date.now() / 1000 - Number(ts)) <= 300;
const expected = crypto.createHmac('sha256', secret).update(`${ts}.${JSON.stringify(input.body)}`).digest('hex');
const authorized =
  secret.length >= 32 &&
  fresh &&
  provided.length === expected.length &&
  crypto.timingSafeEqual(Buffer.from(provided), Buffer.from(expected));

if (!authorized) {
  return [{ json: { accepted: false, http_status: 401, response: { error: 'unauthorized' } } }];
}

const b = input.body || {};
const errors = [];
const isUrl = (u) => { try { const x = new URL(u); return ['http:', 'https:'].includes(x.protocol); } catch { return false; } };
if (!b.analysis_id) errors.push('analysis_id is required');
if (!b.company || !b.company.name || !isUrl(b.company.website)) errors.push('company.name and a valid company.website are required');
if (!Array.isArray(b.competitors) || b.competitors.length !== 2) errors.push('exactly two competitors are required');
else b.competitors.forEach((c, i) => { if (!c || !c.name || !isUrl(c.website)) errors.push(`competitors[${i}] needs name and a valid website`); });

if (errors.length) {
  return [{ json: { accepted: false, http_status: 400, response: { error: 'invalid_request', details: errors } } }];
}

return [{
  json: {
    accepted: true,
    http_status: 202,
    response: { accepted: true, analysis_id: b.analysis_id, execution_id: $execution.id },
    request: {
      analysis_id: String(b.analysis_id),
      company: { name: b.company.name, website: b.company.website, description: b.company.description || null },
      competitors: b.competitors.map((c) => ({ name: c.name, website: c.website })),
      priorities: Array.isArray(b.priorities) ? b.priorities : [],
    },
  },
}];
