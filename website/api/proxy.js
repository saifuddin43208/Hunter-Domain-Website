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
  const backend = (process.env.BACKEND_BASE_URL || "").trim().replace(/\/+$/, "");
  const secret = (process.env.VERCEL_PROXY_SECRET || "").trim();
  if (!backend || !backend.startsWith("https://")) return res.status(503).json({ error: "The HTTPS backend URL has not been configured on Vercel." });
  if (secret.length < 32) return res.status(503).json({ error: "The website proxy has not been configured on Vercel." });

  const rawPath = Array.isArray(req.query.path) ? req.query.path.join("/") : String(req.query.path || "");
  const route = rawPath.replace(/^\/+/, "");
  if (route !== "health" && route !== "domain" && !route.startsWith("domain/") && route !== "api" && !route.startsWith("api/")) return res.status(404).json({ error: "Unknown proxy route." });

  const incomingUrl = new URL(req.url, "https://vercel.invalid");
  const target = backend + "/" + route + incomingUrl.search;
  const headers = {};
  for (const [name, value] of Object.entries(req.headers)) {
    if (value == null || ["host", "connection", "transfer-encoding"].includes(name.toLowerCase())) continue;
    headers[name] = Array.isArray(value) ? value.join(", ") : value;
  }
  headers["X-Hunter-Proxy-Secret"] = secret;
  headers["X-Forwarded-Host"] = req.headers.host || "";
  headers["X-Forwarded-Proto"] = "https";

  const options = { method: req.method, headers, redirect: "manual" };
  if (req.method !== "GET" && req.method !== "HEAD") { options.body = req; options.duplex = "half"; }

  try {
    const upstream = await fetch(target, options);
    res.statusCode = upstream.status;
    res.setHeader("Cache-Control", "no-store, max-age=0");
    const excluded = new Set(["connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length", "set-cookie"]);
    upstream.headers.forEach((value, name) => { if (!excluded.has(name.toLowerCase())) res.setHeader(name, value); });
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
