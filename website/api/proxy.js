const { Readable } = require("node:stream");
const { pipeline } = require("node:stream/promises");

// Methods the Hunter Domain backend actually serves. Anything else is refused
// here instead of being forwarded (never silently rewritten to another method).
const ALLOWED_METHODS = ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"];
const BODY_METHODS = new Set(["POST", "PUT", "DELETE"]);
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

// Request headers that must never be copied from the browser. The proxy sets
// its own secret and forwarding headers, and hop-by-hop headers are not forwarded.
const DROPPED_REQUEST_HEADERS = new Set([
  "host", "connection", "keep-alive", "proxy-connection", "te", "upgrade", "expect",
  "transfer-encoding", "x-hunter-proxy-secret", "x-forwarded-host", "x-forwarded-proto",
]);

function getSetCookies(headers) {
  if (typeof headers.getSetCookie === "function") {
    const values = headers.getSetCookie();
    if (Array.isArray(values) && values.length) return values;
  }
  const combined = headers.get("set-cookie");
  if (!combined) return [];
  // Older Node runtimes may combine Set-Cookie headers. Split only at a
  // comma that starts a new cookie pair; this does not split Expires dates.
  return combined.split(/,(?=\s*[^;,=\s]+=[^;,]*)/g).map(v => v.trim()).filter(Boolean);
}

// Only plain path characters are accepted in the internal `path` value. This
// blocks "..", encoded traversal (%2e%2e), "?"/"#" injection and backslashes.
function cleanRoute(rawPath) {
  const route = String(rawPath || "").replace(/^\/+/, "");
  if (!/^[A-Za-z0-9._~\-/]+$/.test(route)) return null;
  const segments = route.split("/");
  if (segments.some(part => part === "" || part === "." || part === "..")) return null;
  return route;
}

function sendJson(res, status, body, extraHeaders) {
  res.statusCode = status;
  res.setHeader("Cache-Control", "no-store, max-age=0");
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  for (const [name, value] of Object.entries(extraHeaders || {})) res.setHeader(name, value);
  res.end(JSON.stringify(body));
}

module.exports = async function handler(req, res) {
  // Deployment marker: confirms which Vercel proxy revision handled the request.
  res.setHeader("X-HD-Proxy-Revision", "hd-proxy-2026-12-20-r1");
  const method = String(req.method || "GET").toUpperCase();
  if (!ALLOWED_METHODS.includes(method)) {
    return sendJson(res, 405, { error: `The website proxy does not accept ${method}. Allowed methods: ${ALLOWED_METHODS.join(", ")}.` },
      { Allow: ALLOWED_METHODS.join(", ") });
  }

  const backendInput = (process.env.BACKEND_BASE_URL || "").trim();
  const secret = (process.env.VERCEL_PROXY_SECRET || "").trim();

  let backendOrigin;
  try {
    const backendUrl = new URL(backendInput);
    if (backendUrl.protocol !== "https:") throw new Error("HTTPS required");
    backendOrigin = backendUrl.origin; // Always reset to the backend origin; never duplicate a configured path prefix.
  } catch (_) {
    return sendJson(res, 503, { error: "Set BACKEND_BASE_URL to the HTTPS origin of the Wispbyte backend." });
  }
  if (secret.length < 32) return sendJson(res, 503, { error: "The website proxy has not been configured on Vercel." });

  const rawPath = Array.isArray(req.query.path) ? req.query.path.join("/") : String(req.query.path || "");
  const route = cleanRoute(rawPath);
  if (route === null) return sendJson(res, 400, { error: "Invalid proxy route." });
  if (route !== "health" && route !== "domain" && !route.startsWith("domain/") && route !== "api" && !route.startsWith("api/")) {
    return sendJson(res, 404, { error: "Unknown proxy route." });
  }

  // The `path` query parameter is an internal routing value, not a backend query.
  // Forward only the original endpoint's remaining query parameters (for example chunk offsets).
  const incomingUrl = new URL(req.url, "https://vercel.invalid");
  const targetUrl = new URL("/" + route, backendOrigin);
  incomingUrl.searchParams.forEach((value, key) => {
    if (key !== "path") targetUrl.searchParams.append(key, value);
  });

  // Lower-case keys only, so a client header can never be merged with ours.
  const headers = {};
  for (const [name, value] of Object.entries(req.headers)) {
    const key = name.toLowerCase();
    if (value == null || DROPPED_REQUEST_HEADERS.has(key)) continue;
    headers[key] = Array.isArray(value) ? value.join(", ") : value;
  }
  headers["x-hunter-proxy-secret"] = secret;
  headers["x-forwarded-host"] = req.headers.host || "";
  headers["x-forwarded-proto"] = "https";

  const options = { method, headers, redirect: "manual" };
  const declaredLength = req.headers["content-length"];
  const hasBody = BODY_METHODS.has(method) &&
    ((declaredLength !== undefined && declaredLength !== "0") || req.headers["transfer-encoding"] !== undefined);
  if (hasBody) {
    options.body = req;
    options.duplex = "half";
  } else {
    delete headers["content-length"];
    delete headers["content-type"];
  }

  try {
    const upstream = await fetch(targetUrl, options);
    const status = upstream.status;
    const diagnostic = { "X-HD-Proxy-Upstream-Status": String(status) };

    // A browser turns a redirected POST/PUT/DELETE into a GET, which the backend
    // then rejects with 405. Never hand a backend redirect to the browser for
    // those methods; report it instead. GET redirects (Discord sign-in) still pass.
    if (REDIRECT_STATUSES.has(status) && method !== "GET" && method !== "HEAD") {
      if (upstream.body) await upstream.body.cancel().catch(() => {});
      return sendJson(res, 502, {
        error: `The backend answered ${method} ${route} with a redirect (HTTP ${status}) instead of handling it. ` +
               "Check that BACKEND_BASE_URL is the exact HTTPS origin of the Wispbyte backend.",
      }, diagnostic);
    }

    const contentType = String(upstream.headers.get("content-type") || "").toLowerCase();
    if (status === 405 && !contentType.includes("application/json")) {
      // Preserve upstream evidence instead of guessing which deployment is stale.
      const upstreamText = (await upstream.text().catch(() => "")).slice(0, 500);
      const allow = upstream.headers.get("allow") || "";
      return sendJson(res, 405, {
        error: upstreamText || `The backend rejected ${method} for ${route}.`,
        upstream_status: status,
        route,
        method,
        allow: allow || null
      }, Object.assign({}, diagnostic, allow ? { Allow: allow } : {}));
    }

    res.statusCode = status;
    res.setHeader("Cache-Control", "no-store, max-age=0");
    const excluded = new Set(["connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length", "set-cookie"]);
    upstream.headers.forEach((value, name) => {
      if (!excluded.has(name.toLowerCase())) res.setHeader(name, value);
    });
    for (const [name, value] of Object.entries(diagnostic)) res.setHeader(name, value);
    const cookies = getSetCookies(upstream.headers);
    if (cookies.length) res.setHeader("Set-Cookie", cookies);
    if (method === "HEAD" || status === 204 || status === 304 || !upstream.body) return res.end();
    await pipeline(Readable.fromWeb(upstream.body), res);
  } catch (error) {
    console.error("Hunter Domain proxy error:", error && error.name ? error.name : "ProxyError");
    if (!res.headersSent) return sendJson(res, 502, { error: "The Hunter Domain backend could not be reached through the secure proxy." });
    res.end();
  }
};

module.exports.config = { api: { bodyParser: false } };
