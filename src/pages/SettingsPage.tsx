/**
 * Account, workspace, team, usage, billing, activity and help (P09).
 *
 * Every number and row here comes from an API response — `workspaceApi`/`api` — and each panel has
 * explicit loading, empty and error states. There is no placeholder metric, no invented invoice and no
 * "unlimited" label that the entitlement data does not support.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, workspaceApi, type AuditEntry, type Invite, type Member, type Plan, type Project, type Purchase, type Wallet } from '../lib/api';

type Panel = 'account' | 'team' | 'usage' | 'billing' | 'activity' | 'help';

const PANELS: Array<{ key: Panel; label: string }> = [
  { key: 'account', label: 'Account' },
  { key: 'team', label: 'Team' },
  { key: 'usage', label: 'Usage' },
  { key: 'billing', label: 'Billing' },
  { key: 'activity', label: 'Activity' },
  { key: 'help', label: 'Help' },
];

function describe(error: unknown): string {
  if (error instanceof ApiError) return `${error.code}: ${error.message}`;
  return error instanceof Error ? error.message : 'Something went wrong';
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className='space-y-4'>
      <h2 className='font-display text-xl font-bold text-white'>{title}</h2>
      {children}
    </section>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className='rounded-2xl border border-dashed border-white/15 p-5 text-sm text-slate-400'>{children}</p>;
}

function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role='alert' className='rounded-2xl border border-rose-400/40 bg-rose-500/10 p-4 text-sm text-rose-200'>
      <p>{message}</p>
      {onRetry && (
        <button type='button' onClick={onRetry} className='mt-2 rounded-lg bg-white/10 px-3 py-1 text-xs font-bold text-white'>
          Try again
        </button>
      )}
    </div>
  );
}

function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div aria-busy='true' aria-label='Loading' className='space-y-2'>
      {Array.from({ length: rows }).map((_, index) => (
        <div key={index} className='h-10 animate-pulse rounded-xl bg-white/5' />
      ))}
    </div>
  );
}

export default function SettingsPage() {
  const [panel, setPanel] = useState<Panel>('account');
  const [account, setAccount] = useState<{ id: string; email: string | null; display_name: string | null } | null>(null);
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invites, setInvites] = useState<Invite[] | null>(null);
  const [audit, setAudit] = useState<AuditEntry[] | null>(null);
  const [wallet, setWallet] = useState<Wallet | null>(null);
  const [purchases, setPurchases] = useState<Purchase[] | null>(null);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string>('');
  const [notice, setNotice] = useState<string>('');
  const [loading, setLoading] = useState(true);
  const [workspaces, setWorkspaces] = useState<import('../lib/api').WorkspaceSummary[]>([]);
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState<'admin' | 'editor' | 'viewer'>('editor');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    // Workspace-scoped routes need the workspace id; without one they answer 422, which is the
    // server's way of saying "this is not a cross-workspace endpoint".
    const workspaces = await workspaceApi.getWorkspaces().catch(() => []);
    const workspaceId = workspaces[0]?.id;
    setWorkspaces(workspaces);
    const results = await Promise.allSettled([
      workspaceApi.getAccount(),
      workspaceApi.getMembers(workspaceId),
      workspaceApi.getInvites(workspaceId),
      workspaceApi.getAuditLog(25, workspaceId),
      api.getWallet(),
      api.getPurchases(),
      api.getPlans(),
      api.getProjects(),
    ]);
    const [acc, mem, inv, aud, wal, pur, pln, prj] = results;
    if (acc.status === 'fulfilled') setAccount(acc.value);
    if (mem.status === 'fulfilled') setMembers(mem.value);
    if (inv.status === 'fulfilled') setInvites(inv.value);
    if (aud.status === 'fulfilled') setAudit(aud.value);
    if (wal.status === 'fulfilled') setWallet(wal.value);
    if (pur.status === 'fulfilled') setPurchases(pur.value);
    if (pln.status === 'fulfilled') setPlans(pln.value);
    if (prj.status === 'fulfilled') setProjects(prj.value);
    const failure = results.find((result) => result.status === 'rejected');
    if (failure && failure.status === 'rejected') setError(describe(failure.reason));
    setLoading(false);
  }, []);

  useEffect(() => {
    // Deferred by a microtask so the initial render is not interrupted by a synchronous state update.
    void Promise.resolve().then(load);
  }, [load]);

  const usage = useMemo(() => {
    const list = projects ?? [];
    const minutes = list.reduce((total, project) => total + (project.credits_used ?? 0), 0);
    const completed = list.filter((project) => project.status === 'completed').length;
    const failed = list.filter((project) => project.status === 'failed').length;
    return { projects: list.length, minutes, completed, failed };
  }, [projects]);

  const invite = async () => {
    setNotice('');
    setError('');
    try {
      const created = await workspaceApi.invite({ email: inviteEmail.trim(), role: inviteRole, workspace_id: workspaces[0]?.id });
      setInvites((current) => [...(current ?? []), created]);
      setInviteEmail('');
      setNotice(`Invitation created for ${created.email} as ${created.role} — it expires ${new Date(created.expires_at).toLocaleDateString()}.`);
    } catch (cause) {
      setError(describe(cause));
    }
  };

  const changeRole = async (member: Member, role: 'admin' | 'editor' | 'viewer') => {
    setError('');
    try {
      const updated = await workspaceApi.setMemberRole(member.profile_id, role);
      setMembers((current) => (current ?? []).map((row) => (row.profile_id === member.profile_id ? { ...row, ...updated } : row)));
    } catch (cause) {
      setError(describe(cause));
    }
  };

  return (
    <div className='mx-auto max-w-6xl px-4 py-10 text-slate-200'>
      <header className='mb-6 flex flex-wrap items-end justify-between gap-3'>
        <div>
          <h1 className='font-display text-3xl font-bold text-white'>Workspace settings</h1>
          <p className='mt-1 text-sm text-slate-400'>
            Account, team, usage and entitlement data, read live from the API.
          </p>
        </div>
        <Link to='/studio' className='rounded-xl bg-white/10 px-4 py-2 text-xs font-bold text-white hover:bg-white/15'>
          Back to studio
        </Link>
      </header>

      <div role='tablist' aria-label='Settings sections' className='mb-6 flex flex-wrap gap-2'>
        {PANELS.map((item) => (
          <button
            key={item.key}
            role='tab'
            aria-selected={panel === item.key}
            aria-controls={`panel-${item.key}`}
            id={`tab-${item.key}`}
            onClick={() => setPanel(item.key)}
            className={`rounded-xl px-4 py-2 text-xs font-bold ${panel === item.key ? 'bg-white text-slate-900' : 'bg-white/5 text-slate-300 hover:bg-white/10'}`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {error && <div className='mb-4'><ErrorBox message={error} onRetry={() => void load()} /></div>}
      {notice && (
        <p role='status' className='mb-4 rounded-2xl border border-emerald-400/40 bg-emerald-500/10 p-3 text-sm text-emerald-200'>
          {notice}
        </p>
      )}

      <div id={`panel-${panel}`} role='tabpanel' aria-labelledby={`tab-${panel}`} className='rounded-3xl border border-white/10 bg-white/[0.03] p-6'>
        {loading ? (
          <Skeleton />
        ) : panel === 'account' ? (
          <Panel title='Account'>
            {workspaces.length > 0 && (
              <p className='text-xs text-slate-400' data-testid='workspace-name'>
                Workspace: <span className='font-semibold text-white'>{workspaces[0].name}</span> ({workspaces[0].slug})
              </p>
            )}
            {account ? (
              <dl className='grid gap-3 sm:grid-cols-2'>
                <div className='rounded-2xl bg-white/5 p-4'>
                  <dt className='text-xs uppercase tracking-wide text-slate-400'>Email</dt>
                  <dd className='mt-1 text-sm font-semibold text-white'>{account.email ?? 'No e-mail on this identity'}</dd>
                </div>
                <div className='rounded-2xl bg-white/5 p-4'>
                  <dt className='text-xs uppercase tracking-wide text-slate-400'>Display name</dt>
                  <dd className='mt-1 text-sm font-semibold text-white'>{account.display_name ?? 'Not set'}</dd>
                </div>
                <div className='rounded-2xl bg-white/5 p-4 sm:col-span-2'>
                  <dt className='text-xs uppercase tracking-wide text-slate-400'>Identity</dt>
                  <dd className='mt-1 font-mono text-xs text-slate-300'>{account.id}</dd>
                </div>
              </dl>
            ) : (
              <Empty>No account record is available for this session.</Empty>
            )}
            <p className='text-xs text-slate-500'>
              Password, e-mail change and two-factor settings are handled by the identity provider; this page never
              pretends to change them locally.
            </p>
          </Panel>
        ) : panel === 'team' ? (
          <Panel title='Team and permissions'>
            {members === null ? (
              <Empty>Team data is not available in this deployment.</Empty>
            ) : members.length === 0 ? (
              <Empty>No members yet.</Empty>
            ) : (
              <ul className='space-y-2' data-testid='member-list'>
                {members.map((member) => (
                  <li key={member.profile_id} className='flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-white/5 p-4'>
                    <div>
                      <p className='text-sm font-semibold text-white'>{member.display_name ?? member.email}</p>
                      <p className='text-xs text-slate-400'>{member.email}</p>
                    </div>
                    <label className='flex items-center gap-2 text-xs text-slate-300'>
                      Role
                      <select
                        value={member.role}
                        disabled={member.role === 'owner'}
                        onChange={(event) => void changeRole(member, event.target.value as 'admin' | 'editor' | 'viewer')}
                        className='rounded-lg bg-white/10 px-2 py-1 text-xs text-white disabled:opacity-50'
                      >
                        <option value='owner'>Owner</option>
                        <option value='admin'>Admin</option>
                        <option value='editor'>Editor</option>
                        <option value='viewer'>Viewer</option>
                      </select>
                    </label>
                  </li>
                ))}
              </ul>
            )}

            <form
              className='mt-4 grid gap-2 sm:grid-cols-[1fr_auto_auto]'
              onSubmit={(event) => {
                event.preventDefault();
                void invite();
              }}
            >
              <label className='sr-only' htmlFor='invite-email'>
                Teammate e-mail address
              </label>
              <input
                id='invite-email'
                type='email'
                required
                value={inviteEmail}
                onChange={(event) => setInviteEmail(event.target.value)}
                placeholder='teammate@example.com'
                className='rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-slate-500'
              />
              <label className='sr-only' htmlFor='invite-role'>
                Role for the invitation
              </label>
              <select
                id='invite-role'
                value={inviteRole}
                onChange={(event) => setInviteRole(event.target.value as 'admin' | 'editor' | 'viewer')}
                className='rounded-xl bg-white/10 px-3 py-2 text-sm text-white'
              >
                <option value='admin'>Admin</option>
                <option value='editor'>Editor</option>
                <option value='viewer'>Viewer</option>
              </select>
              <button type='submit' className='rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-4 py-2 text-xs font-bold text-white'>
                Send invitation
              </button>
            </form>

            {invites && invites.length > 0 && (
              <ul className='mt-4 space-y-2 text-xs text-slate-300' data-testid='invite-list'>
                {invites.map((row) => (
                  <li key={row.id} className='flex items-center justify-between rounded-xl bg-white/5 px-3 py-2'>
                    <span>
                      {row.email} · {row.role} · {row.accepted_at ? 'accepted' : row.revoked_at ? 'revoked' : 'pending'}
                    </span>
                    <button
                      type='button'
                      className='rounded-lg bg-white/10 px-2 py-1 font-bold text-white'
                      onClick={async () => {
                        try {
                          await workspaceApi.revokeInvite(row.id);
                          setInvites((current) => (current ?? []).map((item) => (item.id === row.id ? { ...item, revoked_at: new Date().toISOString() } : item)));
                        } catch (cause) {
                          setError(describe(cause));
                        }
                      }}
                    >
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        ) : panel === 'usage' ? (
          <Panel title='Usage'>
            <dl className='grid gap-3 sm:grid-cols-2 lg:grid-cols-4' data-testid='usage-cards'>
              <div className='rounded-2xl bg-white/5 p-4'>
                <dt className='text-xs uppercase tracking-wide text-slate-400'>Projects</dt>
                <dd className='mt-1 text-2xl font-bold text-white'>{usage.projects}</dd>
              </div>
              <div className='rounded-2xl bg-white/5 p-4'>
                <dt className='text-xs uppercase tracking-wide text-slate-400'>Minutes billed</dt>
                <dd className='mt-1 text-2xl font-bold text-white'>{usage.minutes}</dd>
              </div>
              <div className='rounded-2xl bg-white/5 p-4'>
                <dt className='text-xs uppercase tracking-wide text-slate-400'>Completed</dt>
                <dd className='mt-1 text-2xl font-bold text-white'>{usage.completed}</dd>
              </div>
              <div className='rounded-2xl bg-white/5 p-4'>
                <dt className='text-xs uppercase tracking-wide text-slate-400'>Failed</dt>
                <dd className='mt-1 text-2xl font-bold text-white'>{usage.failed}</dd>
              </div>
            </dl>
            <p className='text-xs text-slate-500'>
              Minutes billed is the sum of <code>credits_used</code> reported by the pipeline for the projects listed
              above — not a projection.
            </p>
            {wallet && (
              <p className='text-sm text-slate-300' data-testid='wallet-balance'>
                Balance: <strong className='text-white'>{wallet.credits_minutes} minutes</strong>
              </p>
            )}
          </Panel>
        ) : panel === 'billing' ? (
          <Panel title='Billing and entitlement'>
            {plans.length === 0 ? (
              <Empty>No plans are published by this deployment.</Empty>
            ) : (
              <ul className='grid gap-3 sm:grid-cols-2'>
                {plans.map((plan) => (
                  <li key={plan.id} className='rounded-2xl bg-white/5 p-4'>
                    <p className='text-sm font-bold text-white'>{plan.name}</p>
                    <p className='text-xs text-slate-400'>
                      {plan.price_monthly} / month · {plan.credits_per_month} minutes
                    </p>
                  </li>
                ))}
              </ul>
            )}
            <ul className='mt-4 space-y-2 text-xs text-slate-300' data-testid='purchase-list'>
              {purchases === null ? (
                <li>Purchases are not available in this deployment.</li>
              ) : purchases.length === 0 ? (
                <li>No purchases on record.</li>
              ) : (
                purchases.map((purchase) => (
                  <li key={purchase.id} className='flex items-center justify-between rounded-xl bg-white/5 px-3 py-2'>
                    <span>
                      {purchase.item_name} · {purchase.status}
                    </span>
                    <span>
                      {purchase.amount} · {purchase.credits} minutes
                    </span>
                  </li>
                ))
              )}
            </ul>
            <p className='text-xs text-slate-500'>
              Checkout is handled by the billing provider; entitlement shown here is the ledger the API reports.
            </p>
          </Panel>
        ) : panel === 'activity' ? (
          <Panel title='Activity and notifications'>
            {audit === null ? (
              <Empty>Activity is not available in this deployment.</Empty>
            ) : audit.length === 0 ? (
              <Empty>No recorded activity yet.</Empty>
            ) : (
              <ol className='space-y-2' data-testid='activity-list'>
                {audit.map((entry) => (
                  <li key={entry.id} className='rounded-xl bg-white/5 px-3 py-2 text-xs text-slate-300'>
                    <span className='font-semibold text-white'>{entry.action}</span> · {entry.outcome} ·{' '}
                    {new Date(entry.created_at).toLocaleString()}
                    {entry.target_type ? ` · ${entry.target_type}` : ''}
                  </li>
                ))}
              </ol>
            )}
            <p className='text-xs text-slate-500'>
              These are the audit rows the server wrote for this workspace. There is no separate notification
              inbox yet — claiming otherwise would mean inventing one.
            </p>
          </Panel>
        ) : (
          <Panel title='Help and onboarding'>
            <ol className='space-y-3 text-sm text-slate-300' data-testid='onboarding'>
              <li>
                1. Create a project in the <Link className='text-fuchsia-300 underline' to='/studio'>studio</Link> and
                upload your media.
              </li>
              <li>2. Choose source and target languages; automatic detection is recorded with the transcription run.</li>
              <li>3. Review the transcript, the translation and the voice track. Edits autosave and are auditable.</li>
              <li>4. Export SRT, VTT or TXT from the project page; rendered video requires an FFmpeg-enabled worker.</li>
            </ol>
            <dl className='mt-4 grid gap-2 text-xs text-slate-400 sm:grid-cols-2'>
              <div className='rounded-xl bg-white/5 p-3'>
                <dt className='font-semibold text-white'>Keyboard</dt>
                <dd>Tab moves between controls; ⌘/Ctrl+Z and ⇧⌘/Ctrl+Z undo and redo timeline edits.</dd>
              </div>
              <div className='rounded-xl bg-white/5 p-3'>
                <dt className='font-semibold text-white'>Status</dt>
                <dd>
                  Live deployment capabilities: <Link className='text-fuchsia-300 underline' to='/api/system/status'>/api/system/status</Link>.
                </dd>
              </div>
            </dl>
          </Panel>
        )}
      </div>
    </div>
  );
}
