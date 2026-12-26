import supabase from './db-client.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'GET') {
      const { language_code, gender, category, search } = req.query;
      let q = supabase.from('voices').select('*').order('uses_count', { ascending: false });
      if (language_code) q = q.eq('language_code', language_code);
      if (gender) q = q.eq('gender', gender);
      if (category) q = q.eq('category', category);
      if (search) q = q.ilike('name', '%' + search + '%');
      const { data, error } = await q;
      if (error) throw error;
      return res.status(200).json(data);
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('voices API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
