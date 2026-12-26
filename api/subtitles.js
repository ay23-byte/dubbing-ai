import supabase from './db-client.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'GET') {
      const { project_id } = req.query;
      if (!project_id) return res.status(400).json({ error: 'project_id required' });
      const { data, error } = await supabase.from('subtitles').select('*').eq('project_id', project_id).order('sequence', { ascending: true });
      if (error) throw error;
      return res.status(200).json(data);
    }
    if (req.method === 'POST') {
      const b = req.body || {};
      if (Array.isArray(b.subtitles) && b.subtitles.length > 0) {
        const { data, error } = await supabase.from('subtitles').insert(b.subtitles).select();
        if (error) throw error;
        return res.status(201).json(data);
      }
      if (!b.project_id) return res.status(400).json({ error: 'project_id required' });
      const { data, error } = await supabase.from('subtitles').insert({ project_id: b.project_id, start_time: b.start_time, end_time: b.end_time, source_text: b.source_text, translated_text: b.translated_text, sequence: b.sequence }).select().single();
      if (error) throw error;
      return res.status(201).json(data);
    }
    if (req.method === 'PUT') {
      const b = req.body || {};
      if (!b.id) return res.status(400).json({ error: 'id required' });
      const patch = {};
      if (b.translated_text !== undefined) patch.translated_text = b.translated_text;
      if (b.source_text !== undefined) patch.source_text = b.source_text;
      if (b.start_time !== undefined) patch.start_time = b.start_time;
      if (b.end_time !== undefined) patch.end_time = b.end_time;
      const { data, error } = await supabase.from('subtitles').update(patch).eq('id', b.id).select().single();
      if (error) throw error;
      return res.status(200).json(data);
    }
    if (req.method === 'DELETE') {
      const { id, project_id } = req.query;
      if (project_id) {
        const { error } = await supabase.from('subtitles').delete().eq('project_id', project_id);
        if (error) throw error;
        return res.status(200).json({ ok: true });
      }
      if (!id) return res.status(400).json({ error: 'id or project_id required' });
      const { error } = await supabase.from('subtitles').delete().eq('id', id);
      if (error) throw error;
      return res.status(200).json({ ok: true });
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('subtitles API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
