// ---- shared: minimal Anthropic Messages API client (inlined by build_workflows.py) ----
// Key, model and endpoint come from n8n's environment, never from the workflow input.
const timers = require('timers'); // setTimeout is not a global inside the n8n Code sandbox
const pause = (ms) => new Promise((r) => timers.setTimeout(r, ms));
async function callClaude(ctx, { system, user, schema, effort, maxTokens, label }) {
  const apiKey = $env.ANTHROPIC_API_KEY;
  if (!apiKey) throw new Error('ANTHROPIC_API_KEY is not set in the n8n environment');
  const model = $env.ANTHROPIC_MODEL || 'claude-opus-5-5';
  const body = {
    model,
    max_tokens: maxTokens || 16000,
    system,
    messages: [{ role: 'user', content: user }],
    output_config: { effort: effort || 'medium', format: { type: 'json_schema', schema } },
  };
  const headers = {
    'x-api-key': apiKey,
    'anthropic-version': $env.ANTHROPIC_VERSION || '2026-10-21',
    'content-type': 'application/json',
  };
  // Server-side refusal fallback (opt-in): set ANTHROPIC_REFUSAL_FALLBACK=off to disable.
  if (($env.ANTHROPIC_REFUSAL_FALLBACK || 'default') !== 'off') {
    body.fallbacks = 'default';
    headers['anthropic-beta'] = 'server-side-fallback-2026-07-01';
  }
  const retryable = new Set([408, 409, 429, 500, 502, 503, 504, 529]);
  let last = '';
  for (let attempt = 1; attempt <= 3; attempt++) {
    let res;
    try {
      res = await ctx.helpers.httpRequest({
        method: 'POST',
        url: $env.ANTHROPIC_API_URL || 'https://api.anthropic.com/v1/messages',
        headers,
        body,
        json: true,
        timeout: 600000,
        returnFullResponse: true,
        ignoreHttpStatusErrors: true,
      });
    } catch (e) {
      last = `network error: ${String(e.message || e).slice(0, 200)}`;
      if (attempt < 3) { await pause(4000 * attempt); continue; }
      throw new Error(`[${label}] Anthropic API unreachable (${last})`);
    }
    const data = typeof res.body === 'string' ? (() => { try { return JSON.parse(res.body); } catch { return {}; } })() : res.body || {};
    if (res.statusCode === 200) {
      if (data.stop_reason === 'refusal') throw new Error(`[${label}] model declined the request (refusal)`);
      if (data.stop_reason === 'max_tokens') throw new Error(`[${label}] model output was truncated (max_tokens)`);
      const text = (data.content || []).find((b) => b.type === 'text');
      if (!text) throw new Error(`[${label}] model returned no text block`);
      try {
        return { parsed: JSON.parse(text.text), model: data.model || model, usage: data.usage || {} };
      } catch {
        throw new Error(`[${label}] model returned invalid JSON`);
      }
    }
    const msg = (data.error && data.error.message) || `HTTP ${res.statusCode}`;
    last = `HTTP ${res.statusCode}: ${msg}`.slice(0, 300);
    if (retryable.has(res.statusCode) && attempt < 3) { await pause(4000 * attempt); continue; }
    throw new Error(`[${label}] Anthropic API error ${last}`);
  }
  throw new Error(`[${label}] Anthropic API failed after retries (${last})`);
}
// ---- end shared ----
