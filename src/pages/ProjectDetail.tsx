import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { AlertTriangle, ArrowLeft, BadgeCheck, Check, Copy, Download, FileText, Loader2, Mic, Pencil, Settings2, Trash2, XCircle } from 'lucide-react';
import {
  api,
  workspaceApi,
  ApiError,
  type Project,
  type Subtitle,
  type Transcript,
  type Voice,
} from '../lib/api';
import { LANGUAGE_META } from '../lib/languages';
import { PIPELINE_STAGES, STATUS_LABEL, isTerminal, stageIndex } from '../lib/pipeline';
import { downloadFile, formatClock, generateSRT, generateVTT } from '../lib/subtitles';
import VideoPlayer, { type SubMode } from '../components/VideoPlayer';
import SourceUploadPanel from '../components/SourceUploadPanel';
import TranslationReviewPanel from '../components/TranslationReviewPanel';
import SubtitleTimeline from '../components/SubtitleTimeline';
import AudioComparison from '../components/AudioComparison';
import UploadDropzone from '../components/UploadDropzone';
import VerifiedExports from '../components/VerifiedExports';
import { api as studioApi, type TranslationSegment } from '../lib/api';

type Tab = 'transcript' | 'translation' | 'source' | 'timeline' | 'voice' | 'export';

const POLL_INTERVAL_MS = 5000;

export default function ProjectDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<Project | null>(null);
  const [subs, setSubs] = useState<Subtitle[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [mode, setMode] = useState<SubMode>('dubbed');
  const [tab, setTab] = useState<Tab>('transcript');
  const [editing, setEditing] = useState<number | null>(null);
  const [editText, setEditText] = useState('');
  const [saving, setSaving] = useState(false);
  const [copied, setCopied] = useState(false);
  const [voiceError, setVoiceError] = useState('');
  const [transcript, setTranscript] = useState<Transcript | null>(null);
  const [transcriptNotice, setTranscriptNotice] = useState('');
  const [editingSegment, setEditingSegment] = useState<number | null>(null);
  const [segmentText, setSegmentText] = useState('');
  // Phase 09: the timeline tab edits stored translation segments and follows the player clock.
  const [segments, setSegments] = useState<TranslationSegment[]>([]);
  const [position, setPosition] = useState(0);
  const [segmentsError, setSegmentsError] = useState('');
  const [newSourceAsset, setNewSourceAsset] = useState<string | null>(null);
  const [queueNotice, setQueueNotice] = useState('');
  const [queueBusy, setQueueBusy] = useState(false);

  useEffect(() => {
    if (!id) return undefined;
    let cancelled = false;
    Promise.all([api.getProject(id), api.getSubtitles(id), api.getVoices(), api.getTranscript(id)])
      .then(([loadedProject, subtitles, catalogue, loadedTranscript]) => {
        if (cancelled) return;
        setProject(loadedProject);
        setSubs(subtitles);
        setVoices(catalogue);
        setTranscript(loadedTranscript);
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(cause instanceof ApiError ? cause.message : 'Could not load project');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  const meta = project ? LANGUAGE_META[project.target_language] : null;
  const voice = useMemo(() => voices.find((candidate) => candidate.id === project?.voice_id) ?? null, [voices, project]);
  const sameLangVoices = useMemo(
    () => (project ? voices.filter((candidate) => candidate.language_code === project.target_language) : []),
    [voices, project],
  );
  const status = project?.status ?? 'queued';
  const done = status === 'completed';
  const failed = status === 'failed';
  const active = !isTerminal(status);
  const currentStage = project ? stageIndex(project.stage) : -1;

  // The worker owns progress. This only re-reads it.
  useEffect(() => {
    if (!id || !active) return undefined;
    const timer = window.setInterval(() => {
      api
        .getProject(id)
        .then((fresh) => {
          setProject(fresh);
          if (fresh.status === 'completed') api.getSubtitles(id).then(setSubs).catch(() => undefined);
        })
        .catch(() => undefined);
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [id, active]);

  // Track the real video clock so the timeline playhead matches what the user hears.
  useEffect(() => {
    const video = document.querySelector('video');
    if (!video) return undefined;
    const onTime = () => setPosition(video.currentTime);
    video.addEventListener('timeupdate', onTime);
    return () => video.removeEventListener('timeupdate', onTime);
  }, [loading]);

  useEffect(() => {
    if (!project || tab !== 'timeline') return undefined;
    let cancelled = false;
    studioApi
      .getTranslations(project.id, project.target_language, false)
      .then((translation) => {
        if (cancelled) return;
        setSegments(translation.segments ?? []);
        setSegmentsError('');
      })
      .catch((cause: unknown) => {
        if (cancelled) return;
        setSegments([]);
        setSegmentsError(
          cause instanceof ApiError ? `${cause.code}: ${cause.message}` : 'Could not load translated segments',
        );
      });
    return () => {
      cancelled = true;
    };
  }, [project, tab]);

  const saveSubtitle = async (subtitle: Subtitle) => {
    if (!editText.trim()) return;
    setSaving(true);
    try {
      const updated = await api.updateSubtitle({ id: subtitle.id, translated_text: editText.trim() });
      setSubs((previous) => previous.map((cue) => (cue.id === subtitle.id ? updated : cue)));
      setEditing(null);
    } catch (cause) {
      window.alert(cause instanceof ApiError ? cause.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  const saveSegment = async (segmentId: number) => {
    if (!project || !segmentText.trim()) return;
    setSaving(true);
    try {
      const result = await api.editTranscriptSegment({
        project_id: project.id,
        segment_id: segmentId,
        text: segmentText.trim(),
      });
      setTranscript((previous) =>
        previous
          ? {
              ...previous,
              segments: previous.segments.map((segment) =>
                segment.id === segmentId ? result.segment : segment,
              ),
              has_edits: previous.has_edits || result.changed,
            }
          : previous,
      );
      setEditingSegment(null);
    } catch (cause) {
      window.alert(cause instanceof ApiError ? cause.message : 'Could not save the correction');
    } finally {
      setSaving(false);
    }
  };

  const reTranscribe = async () => {
    if (!project) return;
    setTranscriptNotice('');
    try {
      const response = await api.regenerateTranscript({ project_id: project.id, diarize: true });
      setTranscriptNotice(response.message);
    } catch (cause) {
      setTranscriptNotice(
        cause instanceof ApiError
          ? cause.code === 'FEATURE_NOT_CONFIGURED'
            ? 'This deployment has no speech-recognition provider configured, so nothing was queued. A transcript is never simulated.'
            : cause.message
          : 'Could not request a re-transcription',
      );
    }
  };

  const changeVoice = async (voiceId: number | null) => {
    if (!project) return;
    setVoiceError('');
    try {
      setProject(await api.updateProject({ id: project.id, voice_id: voiceId }));
    } catch (cause) {
      setVoiceError(cause instanceof ApiError ? cause.message : 'Voice change failed');
    }
  };

  const remove = async () => {
    if (!project || !window.confirm('Delete this dub and its subtitles?')) return;
    try {
      await api.deleteProject(project.id);
      navigate('/studio');
    } catch (cause) {
      window.alert(cause instanceof ApiError ? cause.message : 'Delete failed');
    }
  };

  const doExport = (kind: 'srt' | 'vtt' | 'txt') => {
    if (!project) return;
    const base = project.title.toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 40) + '-' + project.target_language;
    if (kind === 'srt') downloadFile(base + '.srt', generateSRT(subs), 'text/srt');
    if (kind === 'vtt') downloadFile(base + '.vtt', generateVTT(subs), 'text/vtt');
    if (kind === 'txt') downloadFile(base + '.txt', subs.map((cue) => '[' + formatClock(cue.start_time) + '] ' + cue.translated_text).join('\n'), 'text/plain');
  };

  const copyTranscript = async () => {
    try {
      await navigator.clipboard.writeText(subs.map((cue) => cue.translated_text).join(' '));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      /* clipboard unavailable — nothing to report */
    }
  };

  if (loading) {
    return (
      <div className='flex min-h-[60vh] flex-col items-center justify-center bg-[#07070f]'>
        <Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' />
        <p className='mt-3 text-sm text-slate-400'>Loading project…</p>
      </div>
    );
  }

  if (error || !project) {
    return (
      <div className='mx-auto max-w-3xl px-4 py-20 text-center'>
        <p className='rounded-2xl border border-rose-400/30 bg-rose-400/10 p-6 text-sm text-rose-200'>{error || 'Project not found'}</p>
        <Link to='/studio' className='mt-4 inline-block text-sm font-semibold text-fuchsia-300'>Back to studio</Link>
      </div>
    );
  }

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-8 sm:px-6'>
        <div className='flex flex-wrap items-center justify-between gap-3'>
          <button onClick={() => navigate('/studio')} className='flex items-center gap-1.5 text-sm font-semibold text-slate-300 transition hover:text-white'><ArrowLeft className='h-4 w-4' /> All dubs</button>
          <div className='flex items-center gap-2'>
            <div className='flex rounded-xl bg-white/5 p-1 text-xs font-bold'>
              {(['dubbed', 'original', 'bilingual', 'off'] as SubMode[]).map((option) => (
                <button key={option} onClick={() => setMode(option)} className={'rounded-lg px-3 py-1.5 capitalize transition ' + (mode === option ? 'bg-white text-slate-900' : 'text-slate-400 hover:text-white')}>{option === 'off' ? 'No CC' : option}</button>
              ))}
            </div>
            <button onClick={remove} aria-label='Delete project' className='flex h-9 w-9 items-center justify-center rounded-xl bg-white/5 text-slate-400 transition hover:bg-rose-500/20 hover:text-rose-300'><Trash2 className='h-4 w-4' /></button>
          </div>
        </div>

        <div className='mt-4 flex flex-wrap items-center gap-3'>
          <h1 className='font-display text-2xl font-bold text-white sm:text-3xl'>{project.title}</h1>
          <span className={'flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-bold ' + (done ? 'bg-emerald-400/15 text-emerald-300' : failed ? 'bg-rose-400/15 text-rose-300' : 'bg-amber-300/15 text-amber-200')}>
            {done ? <Check className='h-3.5 w-3.5' /> : failed ? <XCircle className='h-3.5 w-3.5' /> : null}
            {STATUS_LABEL[status as keyof typeof STATUS_LABEL] ?? status}
            {project.stage ? ` · ${project.stage}` : ''}
          </span>
        </div>
        <p className='mt-1.5 text-sm text-slate-400'>
          🇺🇸 English → {meta?.flag} {meta?.name} · {project.duration_seconds > 0 ? formatClock(project.duration_seconds) : 'duration pending ingest'} · {Number(project.credits_used)} credits · {voice ? 'voiced by ' + voice.name : 'auto-matched licensed voice'}
        </p>

        <div className='mt-6 grid gap-5 lg:grid-cols-5'>
          <div className='space-y-5 lg:col-span-3'>
            <p className='text-xs font-semibold text-slate-400'>Original upload preview — open rendered exports for dubbed media.</p>
            <VideoPlayer src={project.video_url} subtitles={subs} mode={mode} />

            <div className='rounded-3xl border border-white/10 bg-[#0c0c1a] p-5 sm:p-6'>
              <h3 className='flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-slate-400'><Settings2 className='h-4 w-4' /> Rendering pipeline</h3>
              <div className='mt-4 space-y-0'>
                {PIPELINE_STAGES.map((stage, index) => {
                  const reached = done || index < currentStage || (index === currentStage && project.progress >= 100);
                  const current = active && index === currentStage;
                  return (
                    <div key={stage.key} className='flex gap-3.5'>
                      <div className='flex flex-col items-center'>
                        <span className={'flex h-7 w-7 items-center justify-center rounded-full text-xs font-bold ' + (reached ? 'bg-emerald-400 text-slate-900' : current ? 'bg-fuchsia-500 text-white' : 'bg-white/10 text-slate-500')}>{reached ? <Check className='h-4 w-4' /> : index + 1}</span>
                        {index < PIPELINE_STAGES.length - 1 && <span className={'my-1 w-0.5 flex-1 rounded ' + (reached ? 'bg-emerald-400/60' : 'bg-white/10')} style={{ minHeight: 18 }} />}
                      </div>
                      <div className='pb-5'>
                        <p className={'text-sm font-semibold ' + (reached || current ? 'text-white' : 'text-slate-500')}>{stage.label}</p>
                        <p className='mt-0.5 text-xs text-slate-500'>{stage.description}</p>
                      </div>
                    </div>
                  );
                })}
              </div>
              {active && (
                <div>
                  <div className='h-2 overflow-hidden rounded-full bg-white/10'><div className='h-full rounded-full bg-gradient-to-r from-violet-500 via-fuchsia-500 to-cyan-400 transition-all' style={{ width: Math.max(0, Math.min(100, project.progress)) + '%' }} /></div>
                  <p className='mt-1.5 text-[11px] text-slate-500'>Progress reported by the worker: {project.progress}%</p>
                </div>
              )}
              {failed && (
                <div className='flex items-start gap-2 rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200'>
                  <AlertTriangle className='mt-0.5 h-4 w-4 shrink-0' />
                  <span>
                    This job failed{project.error_code ? ` (${project.error_code})` : ''}. No minutes were charged for the failed stage.
                    {project.error_message ? ` ${project.error_message}` : ''}
                  </span>
                </div>
              )}
              {status === 'queued' && (
                <p className='rounded-xl bg-white/5 px-3 py-2 text-[11px] text-slate-400'>Queued. A worker picks this up when the dubbing engine is running; nothing progresses while it is unconfigured.</p>
              )}
            </div>
          </div>

          <div className='lg:col-span-2'>
            <div className='overflow-hidden rounded-3xl border border-white/10 bg-[#0c0c1a]'>
              <div className='grid grid-cols-5 border-b border-white/10 text-center text-xs font-bold'>
                {([['transcript', 'Transcript'], ['translation', 'Translation'], ['timeline', 'Timeline'], ['source', 'Source'], ['voice', 'Voice'], ['export', 'Export']] as [Tab, string][]).map(([key, label]) => (
                  <button key={key} onClick={() => setTab(key)} className={'py-3.5 transition ' + (tab === key ? 'bg-white/10 text-white' : 'text-slate-500 hover:text-slate-300')}>{label}</button>
                ))}
              </div>
              <div className='max-h-[640px] overflow-y-auto p-4'>
                {tab === 'timeline' && project && (
                  <div className='space-y-5'>
                    <AudioComparison
                      originalSrc={project.video_url}
                      dubbedSrc={null}
                      dubbedLanguage={project.target_language}
                      onOriginalSeek={(seconds) => {
                        const video = document.querySelector('video');
                        if (video) video.currentTime = seconds;
                      }}
                    />
                    {segmentsError && (
                      <p role='alert' className='rounded-xl border border-rose-400/40 bg-rose-500/10 p-3 text-xs text-rose-200'>
                        {segmentsError}
                      </p>
                    )}
                    <SubtitleTimeline
                      projectId={project.id}
                      language={project.target_language}
                      segments={segments}
                      position={position}
                      canEdit
                      onChanged={setSegments}
                      onSeek={(seconds) => {
                        const video = document.querySelector('video');
                        if (video) video.currentTime = seconds;
                      }}
                    />
                  </div>
                )}
                {tab === 'source' && project && (
                  <div className='space-y-3'>
                    <UploadDropzone projectId={project.id} onUploaded={(_session, assetId) => {
                      setNewSourceAsset(assetId); setQueueNotice('Source uploaded. Start the dub when ready.');
                    }} />
                    {newSourceAsset && <button type='button' disabled={queueBusy} onClick={async () => {
                      setQueueBusy(true);
                      try {
                        await workspaceApi.startPrivateDub(project.id, newSourceAsset);
                        setQueueNotice('Dubbing job queued.');
                        setProject(await api.getProject(project.id));
                        setNewSourceAsset(null);
                      } catch (cause) { setQueueNotice(cause instanceof Error ? cause.message : 'Could not queue the dub.'); }
                      finally { setQueueBusy(false); }
                    }} className='rounded-xl bg-fuchsia-600 p-3 text-sm font-bold text-white'>Start dubbing</button>}
                    {queueNotice && <p role='status' className='text-sm text-slate-300'>{queueNotice}</p>}
                  </div>
                )}
                {tab === 'transcript' && (
                  <div className='space-y-2.5'>
                    <div className='mb-1 flex items-center justify-between gap-2 rounded-2xl border border-white/10 bg-white/[0.03] px-3 py-2'>
                      <div className='min-w-0'>
                        <p className='text-[11px] font-bold uppercase tracking-wider text-slate-500'>Recognised by</p>
                        <p className='truncate text-xs text-slate-300'>
                          {transcript?.latest_run
                            ? `${transcript.latest_run.provider ?? 'engine'} · ${transcript.latest_run.model ?? 'model'} · ${transcript.latest_run.language ?? 'unknown language'}` +
                              (transcript.latest_run.chunks > 1 ? ` · ${transcript.latest_run.chunks} chunks` : '') +
                              (transcript.latest_run.realtime_factor ? ` · ${transcript.latest_run.realtime_factor.toFixed(2)}× realtime` : '')
                            : 'No transcription run yet'}
                        </p>
                      </div>
                      <button onClick={reTranscribe} className='shrink-0 rounded-lg bg-white/10 px-2.5 py-1.5 text-[11px] font-bold text-white transition hover:bg-white/15'>Re-transcribe</button>
                    </div>
                    {transcriptNotice && (
                      <p className='rounded-xl border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-[11px] text-amber-200'>{transcriptNotice}</p>
                    )}
                    {transcript?.latest_run?.status === 'failed' && (
                      <p className='rounded-xl border border-rose-400/25 bg-rose-400/10 px-3 py-2 text-[11px] text-rose-200'>
                        The last transcription run failed{transcript.latest_run.error_code ? ` (${transcript.latest_run.error_code})` : ''}.{' '}
                        {transcript.latest_run.error_message ?? ''}
                      </p>
                    )}
                    {transcript?.latest_run?.status === 'empty' && (
                      <p className='rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-[11px] text-slate-400'>
                        The audio contained no speech above the noise floor, so there is nothing to transcribe. No text is invented for silence.
                      </p>
                    )}
                    {(transcript?.segments.length ?? 0) === 0 && (
                      <p className='px-1 py-6 text-center text-xs leading-relaxed text-slate-500'>
                        No transcript yet. Segments appear here only when speech recognition has actually run on this project’s audio.
                      </p>
                    )}
                    {(transcript?.segments ?? []).map((segment) => (
                      <div key={segment.id} className='rounded-2xl border border-white/10 bg-white/[0.03] p-3.5'>
                        <div className='flex items-center justify-between gap-2'>
                          <span className='rounded-md bg-fuchsia-500/15 px-2 py-0.5 font-mono text-[11px] font-bold text-fuchsia-200'>
                            {formatClock(segment.start_ms / 1000)} → {formatClock(segment.end_ms / 1000)}
                          </span>
                          <div className='flex items-center gap-1.5'>
                            {segment.speaker_label && (
                              <span className='rounded-md bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-bold text-cyan-200'>{segment.speaker_label}</span>
                            )}
                            {segment.source === 'edited' && (
                              <span className='rounded-md bg-amber-400/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-200'>edited</span>
                            )}
                            {editingSegment === segment.id ? (
                              <button onClick={() => saveSegment(segment.id)} disabled={saving} className='flex items-center gap-1 rounded-lg bg-emerald-400 px-2.5 py-1 text-[11px] font-bold text-slate-900 disabled:opacity-50'>
                                {saving ? <Loader2 className='h-3 w-3 animate-spin' /> : <Check className='h-3 w-3' />} Save
                              </button>
                            ) : (
                              <button
                                onClick={() => {
                                  setEditingSegment(segment.id);
                                  setSegmentText(segment.text);
                                }}
                                aria-label='Correct this line'
                                className='rounded-lg p-1.5 text-slate-500 transition hover:bg-white/10 hover:text-white'
                              >
                                <Pencil className='h-3.5 w-3.5' />
                              </button>
                            )}
                          </div>
                        </div>
                        {editingSegment === segment.id ? (
                          <textarea value={segmentText} onChange={(event) => setSegmentText(event.target.value)} rows={2} dir='auto' className='mt-2 w-full rounded-xl border border-fuchsia-400/50 bg-black/40 px-3 py-2 text-sm text-white outline-none' />
                        ) : (
                          <p dir='auto' className='mt-1.5 text-sm font-medium leading-relaxed text-white'>{segment.text}</p>
                        )}
                        <p className='mt-1 text-[10px] text-slate-500'>
                          {segment.asr_provider ?? 'asr'}
                          {segment.confidence !== null ? ` · confidence ${(segment.confidence * 100).toFixed(0)}%` : ''}
                          {segment.edit_count > 0 ? ` · ${segment.edit_count} correction${segment.edit_count === 1 ? '' : 's'}` : ''}
                        </p>
                      </div>
                    ))}
                  </div>
                )}

                {/* Translated cues, once translation has run. These are separate rows from the
                    transcript: the transcript is what was recognised, a cue is what was produced. */}
                {tab === 'transcript' && subs.length > 0 && (
                  <div className='mt-4 space-y-2.5 border-t border-white/10 pt-4'>
                    {subs.length === 0 ? (
                      <p className='px-1 py-6 text-center text-xs leading-relaxed text-slate-500'>
                        No subtitle cues yet. The pipeline writes them after the transcription stage, so this stays empty until that stage has run.
                      </p>
                    ) : (
                      <>
                        <p className='px-1 text-xs text-slate-500'>Translated cues — edit any line and save it; exports use your latest text.</p>
                        {subs.map((cue) => (
                          <div key={cue.id} className='rounded-2xl border border-white/10 bg-white/[0.03] p-3.5'>
                            <div className='flex items-center justify-between'>
                              <span className='rounded-md bg-fuchsia-500/15 px-2 py-0.5 font-mono text-[11px] font-bold text-fuchsia-200'>{formatClock(cue.start_time)} → {formatClock(cue.end_time)}</span>
                              {editing === cue.id ? (
                                <button onClick={() => saveSubtitle(cue)} disabled={saving} className='flex items-center gap-1 rounded-lg bg-emerald-400 px-2.5 py-1 text-[11px] font-bold text-slate-900 disabled:opacity-50'>{saving ? <Loader2 className='h-3 w-3 animate-spin' /> : <Check className='h-3 w-3' />} Save</button>
                              ) : (
                                <button onClick={() => { setEditing(cue.id); setEditText(cue.translated_text); }} aria-label='Edit subtitle' className='rounded-lg p-1.5 text-slate-500 transition hover:bg-white/10 hover:text-white'><Pencil className='h-3.5 w-3.5' /></button>
                              )}
                            </div>
                            <p className='mt-2 text-xs leading-relaxed text-slate-500'>{cue.source_text}</p>
                            {editing === cue.id ? (
                              <textarea value={editText} onChange={(event) => setEditText(event.target.value)} rows={2} dir='auto' className='mt-2 w-full rounded-xl border border-fuchsia-400/50 bg-black/40 px-3 py-2 text-sm text-white outline-none' />
                            ) : (
                              <p dir='auto' className='mt-1.5 text-sm font-medium leading-relaxed text-white'>{cue.translated_text}</p>
                            )}
                          </div>
                        ))}
                      </>
                    )}
                  </div>
                )}

                {tab === 'translation' && project && (
                  <TranslationReviewPanel projectId={project.id} language={project.target_language} />
                )}

                {tab === 'source' && project && (
                  <SourceUploadPanel
                    projectId={project.id}
                    onUploaded={() => setTranscriptNotice('Source uploaded. Request a transcription to produce a transcript from it.')}
                  />
                )}

                {tab === 'voice' && (
                  <div className='space-y-4'>
                    <div className='rounded-2xl border border-fuchsia-400/25 bg-fuchsia-500/10 p-4'>
                      <p className='flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-fuchsia-300'><Mic className='h-3.5 w-3.5' /> Current voice</p>
                      {voice ? (
                        <div className='mt-2.5 flex items-center gap-3'>
                          <span className={'flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br text-sm font-bold text-white ' + voice.color}>{voice.name.split(' ').map((word) => word[0]).slice(0, 2).join('')}</span>
                          <div><p className='flex items-center gap-1.5 text-sm font-bold text-white'>{voice.name} <BadgeCheck className='h-4 w-4 text-cyan-300' /></p><p className='text-xs text-slate-400'>{voice.accent} · licensed for commercial dubbing</p></div>
                        </div>
                      ) : (
                        <p className='mt-2 text-sm font-semibold text-white'>Auto-matched licensed voice <span className='text-xs font-normal text-slate-400'>· chosen per target language, not a clone of the speaker</span></p>
                      )}
                    </div>

                    {voiceError && <p className='rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200'>{voiceError}</p>}

                    <div>
                      <p className='mb-2 text-xs font-bold uppercase tracking-wider text-slate-500'>Change voice</p>
                      <p className='mb-2 text-[11px] leading-relaxed text-slate-500'>A voice change applies to the stored project record. Re-rendering with the new voice is a separate job, so a finished dub keeps its original audio until you re-create it.</p>
                      <div className='space-y-2'>
                        <button onClick={() => changeVoice(null)} className={'w-full rounded-xl border px-3.5 py-2.5 text-left text-sm font-semibold transition ' + (voice === null ? 'border-fuchsia-400/60 bg-fuchsia-500/10 text-white' : 'border-white/10 text-slate-300 hover:bg-white/5')}>Auto-matched licensed voice</button>
                        {sameLangVoices.map((candidate) => (
                          <button key={candidate.id} onClick={() => changeVoice(candidate.id)} className={'flex w-full items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left transition ' + (voice?.id === candidate.id ? 'border-fuchsia-400/60 bg-fuchsia-500/10' : 'border-white/10 hover:bg-white/5')}>
                            <span className={'flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br text-xs font-bold text-white ' + candidate.color}>{candidate.name.split(' ').map((word) => word[0]).slice(0, 2).join('')}</span>
                            <span className='min-w-0'><span className='block truncate text-sm font-semibold text-white'>{candidate.name}</span><span className='block text-xs text-slate-400'>{candidate.accent}</span></span>
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                )}

                {tab === 'export' && (
                  <div className='space-y-3'>
                    <p className='px-1 text-xs text-slate-500'>Generated locally from the cue timings the pipeline measured.</p>
                    <button onClick={() => doExport('srt')} disabled={subs.length === 0} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40 disabled:opacity-40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-fuchsia-500'><Download className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Subtitles (.srt)</span><span className='block text-xs text-slate-400'>YouTube, Vimeo, players — {subs.length} cues</span></span></button>
                    <button onClick={() => doExport('vtt')} disabled={subs.length === 0} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40 disabled:opacity-40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-cyan-500 to-blue-500'><Download className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Captions (.vtt)</span><span className='block text-xs text-slate-400'>HTML5 video and web players</span></span></button>
                    <button onClick={() => doExport('txt')} disabled={subs.length === 0} className='flex w-full items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-4 text-left transition hover:border-fuchsia-400/40 disabled:opacity-40'><span className='flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-amber-400 to-orange-500'><FileText className='h-5 w-5 text-white' /></span><span><span className='block text-sm font-bold text-white'>Transcript (.txt)</span><span className='block text-xs text-slate-400'>Timestamped {meta?.name ?? project.target_language} script</span></span></button>
                    <button onClick={copyTranscript} disabled={subs.length === 0} className='flex w-full items-center justify-center gap-2 rounded-2xl bg-white/10 py-3 text-sm font-bold text-white transition hover:bg-white/15 disabled:opacity-40'>{copied ? <><Check className='h-4 w-4 text-emerald-300' /> Copied!</> : <><Copy className='h-4 w-4' /> Copy full transcript</>}</button>
                    <VerifiedExports key={project.id} projectId={project.id} />
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
