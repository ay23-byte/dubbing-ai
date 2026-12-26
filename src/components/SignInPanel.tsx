import { useState } from 'react';
import { AlertCircle, CheckCircle2, KeyRound, Loader2, Mail, UserPlus } from 'lucide-react';
import { pendingAuthAction } from '../lib/auth';
import { useSession } from '../contexts/session-context';

type Mode = 'signin' | 'signup' | 'reset' | 'recovery';

/**
 * Authentication panel (SEC-002): password sign-in, registration with e-mail verification, magic
 * link, password reset and the recovery landing.
 *
 * Everything here delegates to Supabase Auth. The panel never decides who the user is — it only
 * collects credentials and reports the provider's answer, which is why no "demo user" path exists.
 */
export default function SignInPanel() {
  const { authConfigured, signIn, signInWithPassword, register, requestPasswordReset, updatePassword } = useSession();
  const [mode, setMode] = useState<Mode>(() => (pendingAuthAction() === 'recovery' ? 'recovery' : 'signin'));
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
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
    setResult(null);

    if (mode !== 'recovery' && !email.includes('@')) {
      setResult({ ok: false, message: 'Enter a valid e-mail address.' });
      return;
    }

    setPending(true);
    try {
      if (mode === 'signup') setResult(await register(email.trim(), password, name.trim() || undefined));
      else if (mode === 'signin') {
        setResult(password ? await signInWithPassword(email.trim(), password) : await signIn(email.trim()));
      } else if (mode === 'reset') setResult(await requestPasswordReset(email.trim()));
      else setResult(await updatePassword(password));
    } finally {
      setPending(false);
    }
  };

  const titles: Record<Mode, { title: string; hint: string; action: string }> = {
    signin: { title: 'Sign in to your studio', hint: 'Password, or leave it empty for a one-time link.', action: 'Sign in' },
    signup: { title: 'Create your account', hint: 'We e-mail a verification link before your first dub.', action: 'Create account' },
    reset: { title: 'Reset your password', hint: 'We send a link that expires in 10 minutes.', action: 'Send reset link' },
    recovery: { title: 'Choose a new password', hint: 'You are here from a recovery link.', action: 'Update password' },
  };

  return (
    <form onSubmit={submit} className='mt-6 rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
      <div className='flex flex-wrap items-center justify-between gap-2'>
        <div>
          <p className='text-sm font-semibold text-white'>{titles[mode].title}</p>
          <p className='mt-1 text-xs text-slate-400'>{titles[mode].hint}</p>
        </div>
        {mode !== 'recovery' && (
          <div className='flex gap-1 rounded-xl bg-black/30 p-1 text-xs'>
            <button
              type='button'
              onClick={() => setMode('signin')}
              className={`rounded-lg px-2.5 py-1 font-semibold transition ${mode === 'signin' ? 'bg-white/10 text-white' : 'text-slate-400 hover:text-white'}`}
            >
              Sign in
            </button>
            <button
              type='button'
              onClick={() => setMode('signup')}
              className={`rounded-lg px-2.5 py-1 font-semibold transition ${mode === 'signup' ? 'bg-white/10 text-white' : 'text-slate-400 hover:text-white'}`}
            >
              Register
            </button>
          </div>
        )}
      </div>

      <div className='mt-3 flex flex-col gap-2'>
        {mode === 'signup' && (
          <input
            type='text'
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder='Your name (optional)'
            autoComplete='name'
            className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-2.5 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60'
          />
        )}

        {mode !== 'recovery' && (
          <div className='relative'>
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
        )}

        {mode !== 'reset' && (
          <div className='relative'>
            <KeyRound className='absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500' />
            <input
              type='password'
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={mode === 'signin' ? 'Password (optional for a magic link)' : 'Password (min 8 characters)'}
              autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
              className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60'
            />
          </div>
        )}

        <div className='flex flex-col gap-2 sm:flex-row'>
          <button
            type='submit'
            disabled={pending}
            className='flex flex-1 items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-5 py-2.5 text-sm font-bold text-white transition hover:brightness-110 disabled:opacity-50'
          >
            {pending ? (
              <Loader2 className='h-4 w-4 animate-spin' />
            ) : mode === 'signup' ? (
              <UserPlus className='h-4 w-4' />
            ) : (
              <Mail className='h-4 w-4' />
            )}
            {titles[mode].action}
          </button>
          {mode === 'signin' && (
            <button
              type='button'
              onClick={() => setMode('reset')}
              className='rounded-xl border border-white/10 px-4 py-2.5 text-xs font-semibold text-slate-300 transition hover:border-white/25 hover:text-white'
            >
              Forgot password?
            </button>
          )}
        </div>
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
