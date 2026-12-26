import supabase from './db-client.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, PUT, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'GET') {
      const email = req.query.email || 'demo@dubverse.ai';
      const { data, error } = await supabase.from('wallets').select('*').eq('email', email).limit(1);
      if (error) throw error;
      if (!data || data.length === 0) {
        const { data: created, error: cErr } = await supabase.from('wallets').insert({ email, credits_minutes: 25, plan_id: null }).select().single();
        if (cErr) throw cErr;
        return res.status(200).json(created);
      }
      return res.status(200).json(data[0]);
    }
    if (req.method === 'PUT') {
      const { email, delta, credits_minutes, plan_id } = req.body || {};
      if (!email) return res.status(400).json({ error: 'email required' });
      const { data: existing, error: fErr } = await supabase.from('wallets').select('*').eq('email', email).limit(1);
      if (fErr) throw fErr;
      if (!existing || existing.length === 0) return res.status(404).json({ error: 'wallet not found' });
      const current = existing[0];
      const patch = { updated_at: new Date().toISOString() };
      if (typeof delta === 'number') patch.credits_minutes = Math.max(0, Number(current.credits_minutes) + delta);
      if (typeof credits_minutes === 'number') patch.credits_minutes = credits_minutes;
      if (plan_id !== undefined) patch.plan_id = plan_id;
      const { data, error } = await supabase.from('wallets').update(patch).eq('email', email).select().single();
      if (error) throw error;
      return res.status(200).json(data);
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('wallet API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
