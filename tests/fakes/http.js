/**
 * TEST-ONLY request/response doubles. Nothing here is imported by production code (rule R2).
 */

/**
 * @param {object} [init]
 * @param {string} [init.method]
 * @param {Record<string, string>} [init.headers]
 * @param {unknown} [init.body]
 * @param {Record<string, string>} [init.query]
 */
export function makeRequest({ method = 'GET', headers = {}, body, query = {} } = {}) {
  const normalizedHeaders = Object.fromEntries(
    Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]),
  );

  // Vercel-style adapters hand the handler an already-consumed body for JSON requests; when a
  // string/buffer is supplied we expose it as an async iterable so the size-limited reader works.
  const stream = async function* streamBody() {
    if (typeof body === 'string') yield Buffer.from(body);
  };

  return {
    method,
    headers: normalizedHeaders,
    query,
    body: body !== undefined && typeof body === 'object' ? body : undefined,
    [Symbol.asyncIterator]: () => stream()[Symbol.asyncIterator](),
  };
}

/** @returns {any} a Vercel-style response double */
export function makeResponse() {
  const headers = {};
  let payload = '';
  return {
    statusCode: 200,
    headers,
    setHeader(name, value) {
      headers[String(name).toLowerCase()] = value;
    },
    getHeader(name) {
      return headers[String(name).toLowerCase()];
    },
    end(chunk) {
      if (chunk !== undefined) payload += chunk;
      this.finished = true;
    },
    get body() {
      return payload;
    },
    json() {
      return payload ? JSON.parse(payload) : undefined;
    },
  };
}

/**
 * @param {(request: any, response: any) => Promise<void> | void} route
 * @param {object} [init]
 * @param {string} [init.method]
 * @param {string} [init.token]
 * @param {string} [init.origin]
 * @param {unknown} [init.body]
 * @param {Record<string, string>} [init.query]
 * @param {Record<string, string>} [init.headers]
 * @returns {Promise<any>}
 */
export async function callRoute(route, { method = 'GET', token, origin, body, query, headers = {} } = {}) {
  const request = makeRequest({
    method,
    query,
    body,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(origin ? { origin } : {}),
      ...headers,
    },
  });
  const response = makeResponse();
  await route(request, response);
  return response;
}

export const jsonBody = (response) => response.json();
