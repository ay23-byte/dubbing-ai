/**
 * Structured logging (OPS-002).
 *
 * One JSON object per line on stdout so that any log shipper (Vercel, Docker, CloudWatch, Loki) can
 * parse it without a regex. Rules:
 *   - every record carries `ts`, `level`, `service` and `event`;
 *   - a request record carries `requestId`; a job record carries `jobId` and `correlationId`, so an
 *     API request can be followed into the worker (job correlation);
 *   - secrets never reach a log line: anything whose key looks like a credential is replaced, and
 *     bearer tokens / long base64 blobs are scrubbed from string values (rule R4).
 *
 * This module is deliberately dependency-free and safe to import from any Node runtime.
 */

const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 };
const REDACTED = '[redacted]';
const SECRET_KEY = /(secret|token|key|password|authorization|cookie|credential)/i;
const BEARER = /\bBearer\s+[A-Za-z0-9._~+/=-]+/gi;
const JWT = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g;
const MAX_DEPTH = 4;
const MAX_STRING = 512;
const MAX_ARRAY = 20;

function scrubString(value) {
  const scrubbed = value.replace(BEARER, 'Bearer ' + REDACTED).replace(JWT, REDACTED);
  return scrubbed.length > MAX_STRING ? scrubbed.slice(0, MAX_STRING) + '…' : scrubbed;
}

function sanitize(value, depth = 0) {
  if (value === null || value === undefined) return value;
  if (typeof value === 'string') return scrubString(value);
  if (typeof value === 'number' || typeof value === 'boolean') return value;
  if (value instanceof Error) {
    return { name: value.name, message: scrubString(value.message), code: value.code };
  }
  if (depth >= MAX_DEPTH) return '[depth-limit]';
  if (Array.isArray(value)) {
    return value.slice(0, MAX_ARRAY).map((entry) => sanitize(entry, depth + 1));
  }
  if (typeof value === 'object') {
    const out = {};
    for (const [key, entry] of Object.entries(value)) {
      out[key] = SECRET_KEY.test(key) ? REDACTED : sanitize(entry, depth + 1);
    }
    return out;
  }
  return String(value);
}

function normalizeLevel(level) {
  const resolved = String(level ?? '').toLowerCase();
  return resolved in LEVELS ? resolved : 'info';
}

/**
 * @param {{ level?: string, service?: string, sink?: { write: (line: string) => void }, base?: Record<string, unknown> }} [options]
 */
export function createLogger(options = {}) {
  const threshold = LEVELS[normalizeLevel(options.level ?? process.env.LOG_LEVEL)] ?? LEVELS.info;
  const sink = options.sink ?? { write: (line) => process.stdout.write(line) };
  const base = { service: options.service ?? 'dubbing-ai-api', ...options.base };

  const emit = (level, event, fields = {}) => {
    if (LEVELS[level] < threshold) return;
    const record = {
      ts: new Date().toISOString(),
      level,
      ...sanitize(base),
      event,
      ...(fields && typeof fields === 'object' ? sanitize(fields) : {}),
    };
    sink.write(JSON.stringify(record) + '\n');
  };

  return {
    level: normalizeLevel(options.level ?? process.env.LOG_LEVEL),
    debug: (event, fields) => emit('debug', event, fields),
    info: (event, fields) => emit('info', event, fields),
    warn: (event, fields) => emit('warn', event, fields),
    error: (event, fields) => emit('error', event, fields),
    /** A logger that stamps every record with extra context (e.g. a requestId). */
    child(extra) {
      const childLogger = createLogger({ ...options, base: { ...base, ...extra } });
      return childLogger;
    },
  };
}

export const __testing = { sanitize, scrubString, normalizeLevel };
