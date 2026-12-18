const { Readable } = require("node:stream");
const { pipeline } = require("node:stream/promises");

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

module.exports = async function handler(req, res) {
  const backendInput = (process.env.BACKEND_BASE_URL || "").trim();
  const secret = (process.env.VERCEL_PROXY_SECRET || "").trim();

  let backendOrigin;
  try {
    const backendUrl = new URL(backendInput);
    if (backendUrl.protocol !== "https:") throw new Error("HTTPS required");
    backendOrigin = backendUrl.origin; // Always reset to the backend origin; never duplicate a configured path prefix.
  } catch (_) {
    return res.status(503).json({ error: "Set BACKEND_BASE_URL to the HTTPS origin of the Wispbyte backend." });
  }
  if (secret.length < 32) return res.status(503).json({ error: "The website proxy has not been configured on Vercel." });

  const rawPath = Array.isArray(req.query.path) ? req.query.path.join("/") : String(req.query.path || "");
  const route = rawPath.replace(/^\/+/, "");
  if (route !== "health" && route !== "domain" && !route.startsWith("domain/") && route !== "api" && !route.startsWith("api/")) {
    return res.status(404).json({ error: "Unknown proxy route." });
  }

  // The `path` query parameter is an internal routing value, not a backend query.
  // Forward only the original endpoint's remaining query parameters (for example chunk offsets).
  const incomingUrl = new URL(req.url, "https://vercel.invalid");
  const targetUrl = new URL("/" + route, backendOrigin);
  incomingUrl.searchParams.forEach((value, key) => {
    if (key !== "path") targetUrl.searchParams.append(key, value);
  });

  const headers = {};
  for (const [name, value] of Object.entries(req.headers)) {
    if (value == null || ["host", "connection", "transfer-encoding"].includes(name.toLowerCase())) continue;
    headers[name] = Array.isArray(value) ? value.join(", ") : value;
  }
  headers["X-Hunter-Proxy-Secret"] = secret;
  headers["X-Forwarded-Host"] = req.headers.host || "";
  headers["X-Forwarded-Proto"] = "https";

  const options = { method: req.method, headers, redirect: "manual" };
  if (req.method !== "GET" && req.method !== "HEAD") {
    options.body = req;
    options.duplex = "half";
  }

  try {
    const upstream = await fetch(targetUrl, options);
    res.statusCode = upstream.status;
    res.setHeader("Cache-Control", "no-store, max-age=0");
    const excluded = new Set(["connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length", "set-cookie"]);
    upstream.headers.forEach((value, name) => {
      if (!excluded.has(name.toLowerCase())) res.setHeader(name, value);
    });
    const cookies = getSetCookies(upstream.headers);
    if (cookies.length) res.setHeader("Set-Cookie", cookies);
    if (req.method === "HEAD" || upstream.status === 204 || upstream.status === 304 || !upstream.body) return res.end();
    await pipeline(Readable.fromWeb(upstream.body), res);
  } catch (error) {
    console.error("Hunter Domain proxy error:", error && error.name ? error.name : "ProxyError");
    if (!res.headersSent) return res.status(502).json({ error: "The Hunter Domain backend could not be reached through the secure proxy." });
    res.end();
  }
};

module.exports.config = { api: { bodyParser: false } };
