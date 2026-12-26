import supabase from './db-client.js';

export const config = { api: { bodyParser: { sizeLimit: '12mb' } } };

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  if (req.method === 'OPTIONS') return res.status(204).end();
  try {
    if (req.method === 'POST') {
      const { fileName, fileBase64, contentType } = req.body || {};
      if (!fileName || !fileBase64) return res.status(400).json({ error: 'fileName and fileBase64 required' });
      const buffer = Buffer.from(fileBase64, 'base64');
      if (buffer.length > 11 * 1024 * 1024) return res.status(400).json({ error: 'File too large. Keep uploads under 11MB, or paste a video URL instead.' });
      const safeName = Date.now() + '-' + String(fileName).replace(/[^a-zA-Z0-9._-]/g, '_');
      const { error } = await supabase.storage.from('videos').upload(safeName, buffer, { contentType: contentType || 'video/mp4', upsert: true });
      if (error) throw error;
      const { data: urlData } = supabase.storage.from('videos').getPublicUrl(safeName);
      return res.status(200).json({ url: urlData.publicUrl, fileName: safeName });
    }
    return res.status(405).json({ error: 'Method not allowed' });
  } catch (err) {
    console.error('upload API error:', err);
    return res.status(500).json({ error: err.message });
  }
}
