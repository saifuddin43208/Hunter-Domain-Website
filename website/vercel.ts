import { deploymentEnv, routes, type VercelConfig } from "@vercel/config/v1";

// Configure BACKEND_BASE_URL as an HTTPS origin in Vercel's Project Settings.
// Configure the same 32+ character VERCEL_PROXY_SECRET on Vercel and Wispbyte.
// deploymentEnv keeps these values in Vercel's routing configuration; they are
// not embedded in website JavaScript or HTML.
const backend = deploymentEnv("BACKEND_BASE_URL");
const proxySecret = deploymentEnv("VERCEL_PROXY_SECRET");

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=()" },
  {
    key: "Content-Security-Policy-Report-Only",
    value: "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self' https://discord.com; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://cdn.discordapp.com; connect-src 'self' https://discord.com https://cdn.discordapp.com; font-src 'self' data:",
  },
];

export const config: VercelConfig = {
  trailingSlash: false,
  rewrites: [
    routes.rewrite("/sign-in", "/sign-in.html"),
    routes.rewrite("/admin", "/admin.html"),

    // The public site is a single-page application. Keep clean URLs while
    // serving its single HTML entry point.
    routes.rewrite("/home", "/index.html"),
    routes.rewrite("/reviews", "/index.html"),
    routes.rewrite("/statistics", "/index.html"),
    routes.rewrite("/statistics/:path*", "/index.html"),
    routes.rewrite("/downloads", "/index.html"),
    routes.rewrite("/links", "/index.html"),
    routes.rewrite("/documentation", "/index.html"),
    routes.rewrite("/documentation/:path*", "/index.html"),
    routes.rewrite("/profile", "/index.html"),

    // Pin the admin upload endpoints before the generic domain rewrite so
    // POST and PUT upload methods are preserved consistently.
    routes.rewrite("/domain/admin/download", `${backend}/domain/admin/download`, {
      requestHeaders: { "X-Hunter-Proxy-Secret": proxySecret },
    }),
    routes.rewrite("/domain/admin/download/complete", `${backend}/domain/admin/download/complete`, {
      requestHeaders: { "X-Hunter-Proxy-Secret": proxySecret },
    }),
    routes.rewrite("/domain/admin/download-upload/:path*", `${backend}/domain/admin/download-upload/:path*`, {
      requestHeaders: { "X-Hunter-Proxy-Secret": proxySecret },
    }),
    // Keep backend traffic on HTTPS and inject the private proxy header at
    // Vercel's edge. The aiohttp backend rejects direct /domain requests.
    routes.rewrite("/domain/:path*", `${backend}/domain/:path*`, {
      requestHeaders: { "X-Hunter-Proxy-Secret": proxySecret },
    }),
    routes.rewrite("/api/:path*", `${backend}/api/:path*`, {
      requestHeaders: { "X-Hunter-Proxy-Secret": proxySecret },
    }),
    routes.rewrite("/health", `${backend}/health`),
  ],
  headers: [
    routes.header("/(.*)", securityHeaders),
    routes.header("/assets/(.*)", [
      { key: "Cache-Control", value: "public, max-age=86400, stale-while-revalidate=604800" },
    ]),
  ],
};
