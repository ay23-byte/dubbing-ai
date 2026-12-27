import { useState } from 'react';
import { Link, NavLink, useNavigate } from 'react-router-dom';
import { Clapperboard, Menu, Plus, X, Zap } from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import { useSession } from '../contexts/session-context';

const links = [
  { to: '/', label: 'Home' },
  { to: '/studio', label: 'Studio' },
  { to: '/settings', label: 'Settings' },
  { to: '/voices', label: 'Voices' },
  { to: '/pricing', label: 'Pricing' },
];

export default function Navbar() {
  const [open, setOpen] = useState(false);
  const { wallet, email } = useSession();
  const navigate = useNavigate();
  const credits = wallet ? Number(wallet.credits_minutes) : null;
  const balanceLabel = !email ? 'Sign in' : credits === null ? '…' : `${credits} min`;

  return (
    <header className='sticky top-0 z-50 border-b border-white/10 bg-[#07070f]/85 backdrop-blur-xl'>
      <div className='mx-auto flex h-16 max-w-7xl items-center justify-between px-4 sm:px-6'>
        <Link to='/' className='flex items-center gap-2.5'>
          <span className='flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 via-fuchsia-500 to-cyan-400 shadow-lg shadow-fuchsia-500/30'>
            <Clapperboard className='h-5 w-5 text-white' />
          </span>
          <span className='text-lg font-bold tracking-tight text-white'>DubVerse<span className='bg-gradient-to-r from-violet-400 to-cyan-300 bg-clip-text text-transparent'> AI</span></span>
        </Link>
        <nav className='hidden items-center gap-1 md:flex'>
          {links.map((l) => (
            <NavLink key={l.to} to={l.to} className={({ isActive }) => 'rounded-lg px-3.5 py-2 text-sm font-medium transition ' + (isActive ? 'bg-white/10 text-white' : 'text-slate-300 hover:bg-white/5 hover:text-white')}>{l.label}</NavLink>
          ))}
        </nav>
        <div className='hidden items-center gap-2.5 md:flex'>
          <button onClick={() => navigate('/pricing')} className='group flex items-center gap-2 rounded-full border border-white/10 bg-white/5 py-1.5 pl-3 pr-1.5 text-sm text-white transition hover:border-fuchsia-400/40 hover:bg-white/10'>
            <Zap className='h-4 w-4 text-amber-300' />
            <span className='font-semibold'>{balanceLabel}</span>
            <span className='flex h-6 w-6 items-center justify-center rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 transition group-hover:scale-110'><Plus className='h-3.5 w-3.5 text-white' /></span>
          </button>
          <button onClick={() => navigate('/studio')} className='rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 px-5 py-2 text-sm font-semibold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110'>Start dubbing</button>
        </div>
        <button onClick={() => setOpen(!open)} className='rounded-lg p-2 text-slate-300 hover:bg-white/10 md:hidden' aria-label='Menu'>
          {open ? <X className='h-6 w-6' /> : <Menu className='h-6 w-6' />}
        </button>
      </div>
      <AnimatePresence>
        {open && (
          <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} className='overflow-hidden border-t border-white/10 bg-[#0a0a18] md:hidden'>
            <div className='space-y-1 px-4 py-4'>
              {links.map((l) => (
                <NavLink key={l.to} to={l.to} onClick={() => setOpen(false)} className={({ isActive }) => 'block rounded-lg px-3 py-2.5 text-sm font-medium ' + (isActive ? 'bg-white/10 text-white' : 'text-slate-300')}>{l.label}</NavLink>
              ))}
              <button onClick={() => { setOpen(false); navigate('/studio'); }} className='mt-2 w-full rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-4 py-3 text-sm font-semibold text-white'>Open studio — {balanceLabel}</button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </header>
  );
}
