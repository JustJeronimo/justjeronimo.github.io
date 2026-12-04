// `b1` — Supabase Edge Function (project drawdown) for the Dutch B1 speaking app at justjeronimo.github.io/b1/.
// No sign-in: the page sends a passcode (stored in private.b1_settings) and the database counts a site-wide daily quota.
// Deploy with verify_jwt off. Uses the project's ANTHROPIC_API_KEY secret (shared with `ask`).
import { createClient } from 'npm:@supabase/supabase-js@2.49.4';

const ORIGINS = ['https://justjeronimo.github.io'];
const MODELS = ['claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-haiku-4-5'];
const MAX_PROMPT = 20000;

const cors = (origin: string) => ({
  'Access-Control-Allow-Origin': ORIGINS.includes(origin) ? origin : ORIGINS[0],
  'Access-Control-Allow-Headers': 'content-type',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Vary': 'Origin',
});

Deno.serve(async (req) => {
  const origin = req.headers.get('origin') || '';
  const out = (status: number, body: Record<string, unknown>) =>
    new Response(JSON.stringify(body), { status, headers: { ...cors(origin), 'Content-Type': 'application/json' } });
  if (req.method === 'OPTIONS') return new Response(null, { headers: cors(origin) });
  if (req.method !== 'POST' || !ORIGINS.includes(origin)) return out(403, { error: 'forbidden' });

  const key = Deno.env.get('ANTHROPIC_API_KEY');
  if (!key) return out(503, { error: 'not_configured' });

  let body: { prompt?: unknown; code?: unknown };
  try { body = await req.json(); } catch { return out(400, { error: 'bad_json' }); }
  const prompt = typeof body.prompt === 'string' ? body.prompt.trim() : '';
  const code = typeof body.code === 'string' ? body.code.trim().slice(0, 100) : '';
  if (!prompt || prompt.length > MAX_PROMPT) return out(400, { error: 'bad_prompt' });

  const sb = createClient(Deno.env.get('SUPABASE_URL')!, Deno.env.get('SUPABASE_ANON_KEY')!);
  const { data: slot, error } = await sb.rpc('b1_take_quota', { p_code: code });
  if (error) { console.error('b1: quota rpc', error.message); return out(500, { error: 'quota_check' }); }
  if (slot === 'bad_code') return out(401, { error: 'bad_code' });
  if (slot !== 'ok') return out(429, { error: 'quota' });

  const why: string[] = [];
  for (const model of MODELS) {
    try {
      const r = await fetch('https://api.anthropic.com/v1/messages', {
        method: 'POST',
        signal: AbortSignal.timeout(45_000),
        headers: { 'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json' },
        body: JSON.stringify({ model, max_tokens: 2000, messages: [{ role: 'user', content: prompt }] }),
      });
      if (r.ok) {
        const j = await r.json();
        const text = (j.content || []).filter((c: { type: string }) => c.type === 'text').map((c: { text: string }) => c.text).join('');
        return out(200, { text, model });
      }
      let err = { type: '', message: '' };
      try { err = (await r.json()).error || err; } catch { /* not json */ }
      console.error(`b1: ${model} → ${r.status} ${err.type}: ${err.message}`);
      const m = (err.message || '').toLowerCase();
      why.push(m.includes('credit') || m.includes('billing') ? 'credit' : r.status === 401 || r.status === 403 ? 'auth'
        : r.status === 429 ? 'rate' : r.status >= 500 ? 'busy' : r.status === 404 || m.includes('model') ? 'model' : 'bad_request');
      if (why.at(-1) === 'credit' || why.at(-1) === 'auth') break;
    } catch (e) {
      console.error(`b1: ${model} → network ${e instanceof Error ? e.message : e}`);
      why.push('network');
    }
  }
  const reason = ['credit', 'auth', 'rate', 'busy', 'network', 'model', 'bad_request'].find(r => why.includes(r)) || 'upstream';
  return out(502, { error: 'upstream', reason });
});
