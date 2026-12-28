/**
 * HTTP primitives shared by every API route: CORS allow-list, security headers, a single error
 * envelope, and request-scoped identifiers. No handler may write headers or catch errors on its own
 * (that is how the old code ended up with `Access-Control-Allow-Origin: *` in twelve places).
 */

export class HttpError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.name = 'HttpError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export const badRequest = (message, details) => new HttpError(400, 'BAD_REQUEST', message, details);
export const unauthorized = (message = 'Authentication required') => new HttpError(401, 'UNAUTHORIZED', message);
export const forbidden = (message = 'Not allowed') => new HttpError(403, 'FORBIDDEN', message);
export const notFound = (message = 'Not found') => new HttpError(404, 'NOT_FOUND', message);
export const conflict = (message, details) => new HttpError(409, 'CONFLICT', message, details);
export const paymentRequired = (message = 'Payment required', details) =>
  new HttpError(402, 'PAYMENT_REQUIRED', message, details);
export const tooLarge = (message) => new HttpError(413, 'PAYLOAD_TOO_LARGE', message);
export const unprocessable = (message, details) => new HttpError(422, 'UNPROCESSABLE', message, details);
export const tooManyRequests = (message = 'Too many requests', details) =>
  new HttpError(429, 'RATE_LIMITED', message, details);
export const notConfigured = (feature) =>
  new HttpError(503, 'FEATURE_NOT_CONFIGURED', `${feature} is not configured on this deployment.`);

const BASE_HEADERS = {
  // API responses are never a document: forbid everything, and prevent sniffing/MIME confusion.
  'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'no-referrer',
  'Cross-Origin-Resource-Policy': 'same-origin',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
  'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
};

export function applyBaseHeaders(res) {
  for (const [name, value] of Object.entries(BASE_HEADERS)) res.setHeader(name, value);
}

/**
 * CORS is allow-listed (SEC-001). Unknown origins receive no CORS headers at all, which makes the
 * browser block the response regardless of the request's outcome.
 */
export function applyCors(req, res, allowedOrigins) {
  const origin = req.headers?.origin;
  res.setHeader('Vary', 'Origin');
  if (!origin) return false;
  if (!allowedOrigins.includes(origin)) return false;
  res.setHeader('Access-Control-Allow-Origin', origin);
  res.setHeader('Access-Control-Allow-Credentials', 'true');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Authorization, Content-Type, Idempotency-Key');
  res.setHeader('Access-Control-Max-Age', '600');
  return true;
}

export function sendJson(res, status, body, extraHeaders = {}) {
  const payload = JSON.stringify(body);
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Content-Length', Buffer.byteLength(payload));
  if (status >= 200 && status < 300) res.setHeader('Cache-Control', 'no-store');
  for (const [name, value] of Object.entries(extraHeaders)) res.setHeader(name, value);
  res.end(payload);
}

/** Raw body (Prometheus text, CSV, plain text). Same no-store and header rules as JSON. */
export function sendText(res, status, body, contentType = 'text/plain; charset=utf-8', extraHeaders = {}) {
  const payload = typeof body === 'string' ? body : Buffer.from(body);
  res.statusCode = status;
  res.setHeader('Content-Type', contentType);
  res.setHeader('Content-Length', Buffer.byteLength(payload));
  if (status >= 200 && status < 300) res.setHeader('Cache-Control', 'no-store');
  for (const [name, value] of Object.entries(extraHeaders)) res.setHeader(name, value);
  res.end(payload);
}

export function sendError(res, status, code, message, requestId, details) {
  sendJson(res, status, { error: { code, message, ...(details ? { details } : {}), requestId } });
}

const JSON_LIMIT_BYTES = 256 * 1024;

/**
 * Reads and parses a JSON body with a hard size cap. The platform's own body parsing is not relied
 * upon (behaviour differs between runtimes and previously let oversized payloads through).
 */
/**
 * Read the body as text, unchanged.
 *
 * Webhook signature verification is over the *exact* bytes the provider sent: re-serialising the parsed
 * object would change key order or spacing and make every genuine signature fail.
 */
export async function readRawText(req, limitBytes = JSON_LIMIT_BYTES) {
  if (typeof req.rawBody === 'string') return req.rawBody;
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limitBytes) throw tooLarge('Request body is too large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

export async function readJsonBody(req, limitBytes = JSON_LIMIT_BYTES) {
  if (req.body !== undefined && req.body !== null && typeof req.body === 'object') {
    // Already parsed by the platform adapter.
    const serialized = JSON.stringify(req.body);
    if (Buffer.byteLength(serialized) > limitBytes) throw tooLarge('Request body is too large');
    return req.body;
  }

  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limitBytes) throw tooLarge('Request body is too large');
    chunks.push(chunk);
  }
  if (size === 0) return {};
  const raw = Buffer.concat(chunks).toString('utf8');
  try {
    return JSON.parse(raw);
  } catch {
    throw badRequest('Request body must be valid JSON');
  }
}

/** Correlation id: honour an upstream proxy id when present, otherwise generate one. */
export function getRequestId(req) {
  const header = req.headers?.['x-request-id'];
  if (typeof header === 'string' && /^[\w.:-]{1,128}$/.test(header)) return header;
  return globalThis.crypto?.randomUUID?.() ?? `req_${Date.now().toString(36)}`;
}
