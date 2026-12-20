// Error workflow: tell the backend which execution failed and why (signed like the success callback).
// The backend maps the execution ID back to the analysis it started.
const crypto = require('crypto');
const e = $input.first().json;
const execution = e.execution || {};
const error = execution.error || {};
const body = JSON.stringify({
  execution_id: execution.id != null ? String(execution.id) : null,
  status: 'failed',
  error: {
    message: String(error.message || 'n8n workflow execution failed').slice(0, 500),
    node: execution.lastNodeExecuted || (error.node && error.node.name) || null,
  },
});
const timestamp = String(Math.floor(Date.now() / 1000));
const signature = crypto.createHmac('sha256', String($env.N8N_CALLBACK_SECRET || '')).update(`${timestamp}.${body}`).digest('hex');
return [{ json: { body, timestamp, signature } }];
