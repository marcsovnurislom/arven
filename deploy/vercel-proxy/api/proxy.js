// ARVEN: read-only proxy for public market data (Vercel serverless, Hobby plan, region fra1).
// Binance USD-M (/fapi, /futures) and, since 2026-11-21, Kraken (/kraken/0/public/... -> api.kraken.com/0/public/...).
// Only GET requests to the public endpoints ARVEN uses are forwarded; no keys, no order endpoints.
// vercel.json rewrites /fapi/..., /futures/... and /kraken/... to /api/proxy?p=<path>, keeping the original query.

const ROUTES = [
  { upstream: "https://fapi.binance.com", strip: "", allowed: /^\/fapi\/v1\/(klines|fundingRate|time|ping|exchangeInfo|premiumIndex)$/ },
  { upstream: "https://fapi.binance.com", strip: "", allowed: /^\/futures\/data\/[A-Za-z]+$/ },
  { upstream: "https://api.kraken.com", strip: "/kraken", allowed: /^\/kraken\/0\/public\/(OHLC|Time)$/ },
];

module.exports = async (req, res) => {
  if (req.method !== "GET") { res.statusCode = 405; return res.end("method not allowed"); }
  const url = new URL(req.url, "http://local");
  const path = url.searchParams.get("p") || "";
  url.searchParams.delete("p");
  const route = ROUTES.find((r) => r.allowed.test(path));
  if (!route) { res.statusCode = 404; return res.end("not found"); }
  const qs = url.searchParams.toString();
  try {
    const upstream = await fetch(route.upstream + path.slice(route.strip.length) + (qs ? "?" + qs : ""), {
      headers: { accept: "application/json", "user-agent": "arven-proxy" },
    });
    res.statusCode = upstream.status;
    res.setHeader("content-type", upstream.headers.get("content-type") || "application/json");
    res.setHeader("cache-control", "no-store");
    res.end(Buffer.from(await upstream.arrayBuffer()));
  } catch (e) {
    res.statusCode = 502;
    res.end("upstream error: " + e.message);
  }
};
