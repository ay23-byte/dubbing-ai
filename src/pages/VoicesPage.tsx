import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BadgeCheck, Loader2, Search, ShieldCheck } from 'lucide-react';
import { api, type Language, type Voice } from '../lib/api';
import VoiceCard from '../components/VoiceCard';

const GENDERS = ['all', 'female', 'male'];
const CATS = ['all', 'Creator', 'Narration', 'Entertainment', 'Education'];

export default function VoicesPage() {
  const navigate = useNavigate();
  const [voices, setVoices] = useState<Voice[]>([]);
  const [langs, setLangs] = useState<Language[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [lang, setLang] = useState('all');
  const [gender, setGender] = useState('all');
  const [cat, setCat] = useState('all');

  useEffect(() => {
    Promise.all([api.getVoices(), api.getLanguages()])
      .then(([v, l]) => { setVoices(v); setLangs(l); })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);

  const filtered = useMemo(() => voices.filter((v) => {
    if (lang !== 'all' && v.language_code !== lang) return false;
    if (gender !== 'all' && v.gender !== gender) return false;
    if (cat !== 'all' && v.category !== cat) return false;
    if (search && !v.name.toLowerCase().includes(search.toLowerCase()) && !v.accent.toLowerCase().includes(search.toLowerCase())) return false;
    return true;
  }), [voices, lang, gender, cat, search]);

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-10 sm:px-6'>
        <h1 className='font-display text-3xl font-bold text-white sm:text-4xl'>Licensed AI voice library</h1>
        <p className='mt-1.5 max-w-2xl text-sm text-slate-400 sm:text-[15px]'>Every voice carries a licence record, and any personalised clone requires recorded consent. Previews play through your browser until the voice provider is configured.</p>

        <div className='mt-6 flex flex-col gap-3 rounded-3xl border border-emerald-400/20 bg-emerald-400/[0.06] p-5 sm:flex-row sm:items-center'>
          <span className='flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-emerald-400 to-cyan-500'><ShieldCheck className='h-6 w-6 text-white' /></span>
          <div className='flex-1'>
            <p className='flex items-center gap-1.5 text-sm font-bold text-white'>Licensed voices <BadgeCheck className='h-4 w-4 text-cyan-300' /></p>
            <p className='mt-0.5 text-[13px] leading-relaxed text-slate-300'>Voices are licensed for commercial dubbing and catalogue entries expose their licence and consent status. Personalised cloning is gated behind a recorded consent artefact. Instant previews use your browser voice engine; final dubs render with the configured voice provider.</p>
          </div>
        </div>

        <div className='mt-6 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4'>
          <div className='relative sm:col-span-2 lg:col-span-1'>
            <Search className='absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500' />
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder='Search voices or accents…' className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
          </div>
          <select value={lang} onChange={(e) => setLang(e.target.value)} className='rounded-xl border border-white/10 bg-[#12122a] px-4 py-2.5 text-sm font-medium text-white outline-none focus:border-fuchsia-400/60'>
            <option value='all'>All languages</option>
            {langs.map((l) => <option key={l.code} value={l.code}>{l.flag} {l.name}</option>)}
          </select>
          <select value={gender} onChange={(e) => setGender(e.target.value)} className='rounded-xl border border-white/10 bg-[#12122a] px-4 py-2.5 text-sm font-medium text-white outline-none focus:border-fuchsia-400/60'>
            {GENDERS.map((g) => <option key={g} value={g}>{g === 'all' ? 'All genders' : g[0].toUpperCase() + g.slice(1)}</option>)}
          </select>
          <select value={cat} onChange={(e) => setCat(e.target.value)} className='rounded-xl border border-white/10 bg-[#12122a] px-4 py-2.5 text-sm font-medium text-white outline-none focus:border-fuchsia-400/60'>
            {CATS.map((c) => <option key={c} value={c}>{c === 'all' ? 'All styles' : c}</option>)}
          </select>
        </div>

        {loading ? (
          <div className='flex flex-col items-center py-20'><Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /><p className='mt-3 text-sm text-slate-400'>Loading voices…</p></div>
        ) : filtered.length === 0 ? (
          <div className='mt-6 rounded-3xl border border-dashed border-white/15 p-14 text-center text-sm text-slate-400'>No voices match those filters. Try clearing one.</div>
        ) : (
          <div className='mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-3'>
            {filtered.map((v) => <VoiceCard key={v.id} voice={v} onUse={(vv) => navigate('/studio?voice=' + vv.id)} />)}
          </div>
        )}
      </div>
    </div>
  );
}
