// Meme price watcher: a free Cloudflare Worker (PAPER TRADING ONLY).
// Every 10 minutes it reads the open meme positions from the GitHub repo,
// checks their prices on DexScreener, and only when a held coin has moved
// far enough to hit an exit rule does it start the quick "exits" run on GitHub.
// The checks themselves run on Cloudflare, so they use no GitHub Actions minutes.
//
// Needs one secret, GH_TOKEN: a fine-grained GitHub token for
// KG350KG/smart-money-paper-trader only, with Actions: Read and write, Contents: Read-only.

const REPO = "KG350KG/smart-money-paper-trader";
// Keep in step with CFG in meme_trader.py
const TP1 = 2.0;        // take out the original $100 at 2x
const STOP = 0.50;      // stop at -50% before 2x
const TRAIL = 0.40;     // after 2x: exit 40% off the peak
const SOFT_TRAIL = 0.25; // after 2x: 25% off the peak may exit if sellers took over
const RUG_LIQ = 5000;   // liquidity below this counts as a rug

const gh = (env, path, init = {}) =>
  fetch(`https://api.github.com/repos/${REPO}${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${env.GH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "meme-watcher",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(init.headers || {}),
    },
  });

async function check(env, dispatch) {
  const r = await gh(env, "/contents/data/meme_state.json", {
    headers: { Accept: "application/vnd.github.raw+json" },
  });
  if (!r.ok) return { error: `GitHub state read failed: ${r.status}` };
  const st = await r.json();
  const held = Object.entries(st.open || {});
  if (!held.length) return { held: 0, action: "none" };

  const addrs = held.map(([a]) => a).slice(0, 30).join(",");
  const pr = await fetch(`https://api.dexscreener.com/tokens/v1/solana/${addrs}`);
  if (!pr.ok) return { error: `DexScreener failed: ${pr.status}` };
  const best = {};
  for (const p of await pr.json()) {
    const a = p.baseToken.address, liq = (p.liquidity || {}).usd || 0;
    if (!best[a] || liq > ((best[a].liquidity || {}).usd || 0)) best[a] = p;
  }

  const moves = [];
  for (const [addr, pos] of held) {
    const p = best[addr];
    if (!p || !p.priceUsd) { moves.push(`${pos.symbol}: no price`); continue; }
    const px = parseFloat(p.priceUsd), liq = (p.liquidity || {}).usd || 0;
    const mult = px / pos.entry_px, peak = Math.max(pos.peak_px || pos.entry_px, px);
    const off = 1 - px / peak;
    let why = null;
    if (liq < RUG_LIQ) why = `liquidity $${Math.round(liq)}`;
    else if (!pos.took_profit && mult >= TP1) why = `${mult.toFixed(2)}x (take profit)`;
    else if (!pos.took_profit && mult <= STOP) why = `${mult.toFixed(2)}x (stop)`;
    else if (pos.took_profit && off >= TRAIL) why = `${Math.round(off * 100)}% off peak`;
    else if (pos.took_profit && off >= SOFT_TRAIL) why = `${Math.round(off * 100)}% off peak (check sellers)`;
    if (why) moves.push(`${pos.symbol}: ${why}`);
  }
  const triggers = moves.filter((m) => !m.endsWith("no price"));
  if (!triggers.length) return { held: held.length, action: "none" };
  if (!dispatch) return { held: held.length, action: "would run exits", moves };

  // don't stack runs: skip if a meme run is already queued or running
  const runs = await (await gh(env, "/actions/workflows/meme-paper.yml/runs?per_page=3")).json();
  if ((runs.workflow_runs || []).some((x) => x.status !== "completed"))
    return { held: held.length, action: "run already in progress", moves };
  const d = await gh(env, "/actions/workflows/meme-paper.yml/dispatches", {
    method: "POST",
    body: JSON.stringify({ ref: "main", inputs: { mode: "exits" } }),
  });
  return { held: held.length, action: d.ok ? "started exits run" : `dispatch failed: ${d.status}`, moves };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(check(env, true).then((x) => console.log(JSON.stringify(x))));
  },
  // Opening the worker's URL shows what it sees right now, without starting anything.
  async fetch(request, env) {
    return Response.json(await check(env, false));
  },
};
