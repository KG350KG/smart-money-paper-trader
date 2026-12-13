// Meme price watcher: a free Cloudflare Worker (PAPER TRADING ONLY).
// Every 10 minutes it reads the open meme, lotto and lotto_dip positions from the GitHub repo,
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

// Lotto account rules: keep in step with CFG in lotto_trader.py
const L_TP1 = 5.0, L_TP2 = 20.0, L_TRAIL = 0.60, L_RUG_LIQ = 1000;

async function readState(env, file) {
  const r = await gh(env, `/contents/data/${file}`, { headers: { Accept: "application/vnd.github.raw+json" } });
  if (r.status === 404) return {};
  if (!r.ok) throw new Error(`GitHub read ${file} failed: ${r.status}`);
  return r.json();
}

async function prices(addrs) {
  const best = {};
  for (let i = 0; i < addrs.length; i += 30) {
    const pr = await fetch(`https://api.dexscreener.com/tokens/v1/solana/${addrs.slice(i, i + 30).join(",")}`);
    if (!pr.ok) throw new Error(`DexScreener failed: ${pr.status}`);
    for (const p of await pr.json()) {
      const a = p.baseToken.address, liq = (p.liquidity || {}).usd || 0;
      if (!best[a] || liq > ((best[a].liquidity || {}).usd || 0)) best[a] = p;
    }
  }
  return best;
}

function memeRule(pos, mult, off, liq) {
  if (liq < RUG_LIQ) return `liquidity $${Math.round(liq)}`;
  if (!pos.took_profit && mult >= TP1) return `${mult.toFixed(2)}x (take profit)`;
  if (!pos.took_profit && mult <= STOP) return `${mult.toFixed(2)}x (stop)`;
  if (pos.took_profit && off >= TRAIL) return `${Math.round(off * 100)}% off peak`;
  if (pos.took_profit && off >= SOFT_TRAIL) return `${Math.round(off * 100)}% off peak (check sellers)`;
  return null;
}

function lottoRule(pos, mult, off, liq) {
  if (liq < L_RUG_LIQ) return `liquidity $${Math.round(liq)}`;
  if (!pos.tp1 && mult >= L_TP1) return `${mult.toFixed(1)}x (lotto 5x sell)`;
  if (pos.tp1 && !pos.tp2 && mult >= L_TP2) return `${mult.toFixed(1)}x (lotto 20x sell)`;
  if (pos.tp1 && off >= L_TRAIL) return `${Math.round(off * 100)}% off peak (lotto rider)`;
  return null;
}

async function check(env, dispatch) {
  let books;
  try {
    books = [["meme", await readState(env, "meme_state.json"), memeRule],
             ["lotto", await readState(env, "lotto_state.json"), lottoRule],
             ["lotto_dip", await readState(env, "lotto_dip_state.json"), lottoRule]];
  } catch (e) { return { error: String(e.message || e) }; }
  const held = books.flatMap(([name, st, rule]) => Object.entries(st.open || {}).map(([a, pos]) => [name, a, pos, rule]));
  if (!held.length) return { held: 0, action: "none" };
  let best;
  try { best = await prices([...new Set(held.map((h) => h[1]))]); } catch (e) { return { error: String(e.message || e) }; }

  const moves = [];
  for (const [name, addr, pos, rule] of held) {
    const p = best[addr];
    if (!p || !p.priceUsd) continue;
    const px = parseFloat(p.priceUsd), liq = (p.liquidity || {}).usd || 0;
    const mult = px / pos.entry_px, peak = Math.max(pos.peak_px || pos.entry_px, px);
    const why = rule(pos, mult, 1 - px / peak, liq);
    if (why) moves.push(`${name} ${pos.symbol}: ${why}`);
  }
  const counts = Object.fromEntries(books.map(([name]) => [name, held.filter((h) => h[0] === name).length]));
  if (!moves.length) return { held: counts, action: "none" };
  if (!dispatch) return { held: counts, action: "would run exits", moves };

  // don't stack runs: skip if a meme run is already queued or running
  const runs = await (await gh(env, "/actions/workflows/meme-paper.yml/runs?per_page=3")).json();
  if ((runs.workflow_runs || []).some((x) => x.status !== "completed"))
    return { held: counts, action: "run already in progress", moves };
  const d = await gh(env, "/actions/workflows/meme-paper.yml/dispatches", {
    method: "POST",
    body: JSON.stringify({ ref: "main", inputs: { mode: "exits" } }),
  });
  return { held: counts, action: d.ok ? "started exits run" : `dispatch failed: ${d.status}`, moves };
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
