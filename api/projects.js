import supabase from './db-client.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'GET') {
      const { email, id, status } = req.query;
      if (id) {
        const { data, error } = await supabase.from('projects').select('*').eq('id', id).single();
        if (error) throw error;
        return res.status(200).json(data);
      }
      let q = supabase.from('projects').select('*').order('created_at', { ascending: false });
      if (email) q = q.eq('user_email', email);
      if (status) q = q.eq('status', status);
      const { data, error } = await q;
      if (error) throw error;
      return res.status(200).json(data);
    }
    if (req.method === 'POST') {
      const b = req.body || {};
      if (!b.title || !b.target_language || !b.video_url) return res.status(400).json({ error: 'title, target_language and video_url are required' });
      const { data, error } = await supabase.from('projects').insert({
        title: b.title,
        source_language: b.source_language || 'en',
        target_language: b.target_language,
        duration_seconds: b.duration_seconds || 30,
        credits_used: b.credits_used || 1,
        video_url: b.video_url,
        thumbnail_url: b.thumbnail_url || b.video_url,
        user_email: b.user_email || 'demo@dubverse.ai',
        voice_id: b.voice_id || null,
        original_transcript: b.original_transcript || '',
        translated_transcript: b.translated_transcript || '',
        status: 'queued',
        progress: 2,
        stage: 'Queued for transcription'
      }).select().single();
      if (error) throw error;
      return res.status(201).json(data);
    }
    if (req.method === 'PUT') {
      const b = req.body || {};
      if (!b.id) return res.status(400).json({ error: 'id required' });
      const patch = {};
      if (b.status !== undefined) patch.status = b.status;
      if (b.progress !== undefined) patch.progress = b.progress;
      if (b.stage !== undefined) patch.stage = b.stage;
      if (b.title !== undefined) patch.title = b.title;
      if (b.voice_id !== undefined) patch.voice_id = b.voice_id;
      if (b.translated_transcript !== undefined) patch.translated_transcript = b.translated_transcript;
      const { data, error } = await supabase.from('projects').update(patch).eq('id', b.id).select().single();
      if (error) throw error;
      return res.status(200).json(data);
    }
    if (req.method === 'DELETE') {
      const id = req.query.id || (req.body && req.body.id);
      if (!id) return res.status(400).json({ error: 'id required' });
      await supabase.from('subtitles').delete().eq('project_id', id);
      const { error } = await supabase.from('projects').delete().eq('id', id);
      if (error) throw error;
      return res.status(200).json({ ok: true });
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('projects API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
