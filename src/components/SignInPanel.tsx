import { useState } from 'react';
import { AlertCircle, CheckCircle2, Loader2, Mail } from 'lucide-react';
import { useSession } from '../contexts/session-context';

/**
 * Passwordless e-mail sign-in. Identity is issued by Supabase Auth and every request carries the
 * resulting access token — the app never claims to be a user by name (SEC-002).
 */
export default function SignInPanel() {
  const { authConfigured, signIn } = useSession();
  const [email, setEmail] = useState('');
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);

  if (!authConfigured) {
    return (
      <div className='mt-6 flex items-start gap-3 rounded-2xl border border-white/10 bg-white/[0.03] p-4 text-sm text-slate-300'>
        <AlertCircle className='mt-0.5 h-4 w-4 shrink-0 text-amber-300' />
        <div>
          <p className='font-semibold text-white'>Authentication is not configured on this deployment.</p>
          <p className='mt-1 leading-relaxed text-slate-400'>
            Set <code className='rounded bg-black/40 px-1'>VITE_SUPABASE_URL</code> and{' '}
            <code className='rounded bg-black/40 px-1'>VITE_SUPABASE_ANON_KEY</code> to enable sign-in. Until then every
            private endpoint answers 401 by design.
          </p>
        </div>
      </div>
    );
  }

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!email.includes('@')) {
      setResult({ ok: false, message: 'Enter a valid e-mail address.' });
      return;
    }
    setPending(true);
    setResult(await signIn(email.trim()));
    setPending(false);
  };

  return (
    <form onSubmit={submit} className='mt-6 rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
      <p className='text-sm font-semibold text-white'>Sign in to your studio</p>
      <p className='mt-1 text-xs text-slate-400'>We send a one-time link — no passwords stored.</p>
      <div className='mt-3 flex flex-col gap-2 sm:flex-row'>
        <div className='relative flex-1'>
          <Mail className='absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500' />
          <input
            type='email'
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder='you@studio.com'
            autoComplete='email'
            className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60'
          />
        </div>
        <button
          type='submit'
          disabled={pending}
          className='flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-5 py-2.5 text-sm font-bold text-white transition hover:brightness-110 disabled:opacity-50'
        >
          {pending ? <Loader2 className='h-4 w-4 animate-spin' /> : null} Send link
        </button>
      </div>
      {result && (
        <p className={'mt-2 flex items-center gap-1.5 text-xs ' + (result.ok ? 'text-emerald-300' : 'text-rose-300')}>
          {result.ok ? <CheckCircle2 className='h-3.5 w-3.5' /> : <AlertCircle className='h-3.5 w-3.5' />}
          {result.message}
        </p>
      )}
    </form>
  );
}
