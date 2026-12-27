import { Link } from 'react-router-dom';
import { Clapperboard, Instagram, Twitter, Youtube, ShieldCheck } from 'lucide-react';
import { LANGUAGE_META } from '../lib/languages';

export default function Footer() {
  const flags = Object.values(LANGUAGE_META).slice(1, 9).map((l) => l.flag);
  return (
    <footer className='border-t border-white/10 bg-[#05050c]'>
      <div className='mx-auto max-w-7xl px-4 py-14 sm:px-6'>
        <div className='grid gap-10 md:grid-cols-4'>
          <div className='md:col-span-2'>
            <div className='flex items-center gap-2.5'>
              <span className='flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 via-fuchsia-500 to-cyan-400'><Clapperboard className='h-5 w-5 text-white' /></span>
              <span className='text-lg font-bold text-white'>DubVerse<span className='bg-gradient-to-r from-violet-400 to-cyan-300 bg-clip-text text-transparent'> AI</span></span>
            </div>
            <p className='mt-4 max-w-sm text-sm leading-relaxed text-slate-400'>Turn one English video into Hindi, Japanese, Spanish and 9 more languages with licensed AI voices and perfectly synced subtitles.</p>
            <div className='mt-4 flex flex-wrap gap-2 text-xl'>{flags.map((f, i) => <span key={i} className='rounded-lg bg-white/5 px-2 py-1'>{f}</span>)}</div>
            <div className='mt-5 flex gap-2'>
              <a href='https://youtube.com' target='_blank' rel='noreferrer' className='flex h-9 w-9 items-center justify-center rounded-lg bg-white/5 text-slate-400 transition hover:bg-white/10 hover:text-white'><Youtube className='h-4 w-4' /></a>
              <a href='https://x.com' target='_blank' rel='noreferrer' className='flex h-9 w-9 items-center justify-center rounded-lg bg-white/5 text-slate-400 transition hover:bg-white/10 hover:text-white'><Twitter className='h-4 w-4' /></a>
              <a href='https://instagram.com' target='_blank' rel='noreferrer' className='flex h-9 w-9 items-center justify-center rounded-lg bg-white/5 text-slate-400 transition hover:bg-white/10 hover:text-white'><Instagram className='h-4 w-4' /></a>
            </div>
          </div>
          <div>
            <h4 className='text-sm font-semibold uppercase tracking-wider text-slate-500'>Product</h4>
            <ul className='mt-4 space-y-2.5 text-sm'>
              <li><Link to='/studio' className='text-slate-300 transition hover:text-white'>Dubbing studio</Link></li>
              <li><Link to='/voices' className='text-slate-300 transition hover:text-white'>Voice library</Link></li>
              <li><Link to='/pricing' className='text-slate-300 transition hover:text-white'>Plans and credits</Link></li>
              <li><Link to='/' className='text-slate-300 transition hover:text-white'>How it works</Link></li>
            </ul>
          </div>
          <div>
            <h4 className='text-sm font-semibold uppercase tracking-wider text-slate-500'>Trust and safety</h4>
            <ul className='mt-4 space-y-2.5 text-sm'>
              <li><Link to='/voices' className='text-slate-300 transition hover:text-white'>Licensed voice marketplace</Link></li>
              <li><Link to='/pricing' className='text-slate-300 transition hover:text-white'>Fair per-minute pricing</Link></li>
              <li><Link to='/studio' className='text-slate-300 transition hover:text-white'>Subtitle accuracy</Link></li>
            </ul>
            <div className='mt-5 flex items-start gap-2 rounded-xl border border-emerald-400/20 bg-emerald-400/5 p-3 text-xs leading-relaxed text-emerald-200/90'>
              <ShieldCheck className='mt-0.5 h-4 w-4 shrink-0' />
              Cloned voices require a recorded, revocable consent record. Rendered files carry a synthetic-media tag in their metadata.
            </div>
          </div>
        </div>
        <div className='mt-12 flex flex-col items-center justify-between gap-3 border-t border-white/10 pt-6 text-xs text-slate-500 sm:flex-row'>
          <span>© 2026 DubVerse AI. Your voice, in every language.</span>
          <span>Payments run through a hosted checkout. 1 credit = 1 dubbed minute, billed on measured duration.</span>
        </div>
      </div>
    </footer>
  );
}
