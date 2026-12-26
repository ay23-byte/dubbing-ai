import supabase from './db-client.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'GET') {
      const { email } = req.query;
      let q = supabase.from('purchases').select('*').order('created_at', { ascending: false }).limit(50);
      if (email) q = q.eq('user_email', email);
      const { data, error } = await q;
      if (error) throw error;
      return res.status(200).json(data);
    }
    if (req.method === 'POST') {
      const b = req.body || {};
      if (!b.user_email || !b.item_name) return res.status(400).json({ error: 'user_email and item_name required' });
      const { data, error } = await supabase.from('purchases').insert({
        user_email: b.user_email,
        type: b.type || 'pack',
        item_name: b.item_name,
        amount: b.amount || 0,
        credits: b.credits || 0,
        status: b.status || 'completed'
      }).select().single();
      if (error) throw error;
      return res.status(201).json(data);
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('purchases API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
