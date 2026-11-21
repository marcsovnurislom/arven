// ARVEN: read-only proxy for Binance USD-M public market data (Cloudflare Worker, free plan).
// Only GET requests to the public endpoints ARVEN uses are forwarded; no keys, no order endpoints.
// After deploying, set in config/default.yaml:  rest_base_url: https://<your-worker>.workers.dev

const UPSTREAM = "https://fapi.binance.com";
const ALLOWED = [
  /^\/fapi\/v1\/(klines|fundingRate|time|ping|exchangeInfo|premiumIndex)$/,
  /^\/futures\/data\/[A-Za-z]+$/,
];

export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (request.method !== "GET") return new Response("method not allowed", { status: 405 });
    if (!ALLOWED.some((re) => re.test(url.pathname))) return new Response("not found", { status: 404 });
    const upstream = await fetch(UPSTREAM + url.pathname + url.search, {
      headers: { "accept": "application/json", "user-agent": "arven-proxy" },
    });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
    });
  },
};
