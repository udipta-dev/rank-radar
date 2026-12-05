"""
Generate analyst-voice insights for 4 pages.

Provider: Groq (free tier, OpenAI-compatible) first, Gemini as fallback.
Gemini's prepaid credits ran out in Nov 2026 (HTTP 402) and blanked the site,
so the primary path is now the free Groq key; Gemini only runs if Groq fails
and its key is still set.

Runs after export_for_web.py / refresh writes web.json. Writes:
  insights.home / movements / trending / narratives   (plain text)
  insightsGeneratedAt.<key>                           (UTC stamp per note)
  news                                                (headlines fed to the AI)

Failure-safe: a failed call keeps the previous note; the run exits 1 only when
every call failed, so the workflow goes red instead of silently succeeding.
"""
from __future__ import annotations
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).parent.parent
WEB_JSON = ROOT / "data" / "web.json"

GROQ_KEY = os.environ.get("GROQ_API_KEY")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

API_KEY = os.environ.get("GEMINI_API_KEY")
ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent"
)
TIMEOUT = 45
RETRIES = 2

SYSTEM = """You are writing brief analyst notes for a personal crypto dashboard owned by a trader with 9 years of crypto experience. The audience is the trader himself, not the public.

Voice rules. These are absolute, no exceptions:
- 80 to 120 words of plain text. No markdown headers. No bullet lists. No numbered lists.
- NEVER use em dashes. Use periods, commas, or restructure the sentence.
- Forbidden words and phrases anywhere in the output: "however", "moreover", "furthermore", "additionally", "in conclusion", "in summary", "it is worth noting", "it's worth noting", "complex landscape", "evolving dynamics", "stakeholders", "robust", "leverage" as a verb, "ecosystem" used as filler, "navigate" as a verb, "delve".
- Punchy short sentences. Mix in the occasional longer one. Vary the rhythm.
- Mention specific coin symbols (BTC, HYPE, MORPHO, etc.) by name. Not generic categories.
- Use crypto-native terms freely. The reader knows what TGE, FDV, unlock cliff, float, dilution, narrative, beta, accumulation, rotation, nuke, rug, cope mean.
- Have a real opinion. Skip "on the one hand, on the other hand". Pick a side.
- Skip preamble. Do not say "Here is the analysis" or "Looking at the data".
- End with one specific actionable observation, not a wrap-up summary line.

Output plain text only. Ready to display as-is."""


def call_gemini(user_msg: str, label: str) -> str:
    """Returns the generated insight, or empty string on any failure."""
    if not API_KEY:
        print(f"  [{label}] no GEMINI_API_KEY, skipping")
        return ""
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
        "generationConfig": {
            "temperature": 0.75,
            "maxOutputTokens": 1024,
            "candidateCount": 1,
            # Disable internal "thinking" tokens — Gemini 2.5 spends part of the
            # output budget on reasoning by default which truncates the actual
            # response. For 80-120 word punchy notes we don't need reasoning.
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    url = f"{ENDPOINT}?key={API_KEY}"
    for attempt in range(1, RETRIES + 1):
        try:
            r = requests.post(url, json=body, timeout=TIMEOUT)
            if r.status_code != 200:
                print(f"  [{label}] HTTP {r.status_code}: {r.text[:200]}")
                if attempt < RETRIES and r.status_code >= 500:
                    time.sleep(3 * attempt)
                    continue
                return ""
            data = r.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            ).strip()
            if not text:
                print(f"  [{label}] empty response")
                return ""
            return text
        except Exception as e:
            print(f"  [{label}] attempt {attempt} failed: {e}")
            if attempt < RETRIES:
                time.sleep(3 * attempt)
    return ""


GROQ_RETRIES = 5


def _clean(text: str) -> str:
    """Enforce the no-em-dash voice rule in code (models occasionally ignore it)
    and normalise the non-breaking hyphens gpt-oss likes to emit."""
    text = re.sub(r"\s*—\s*", ", ", text)  # em dash only; en dash is used in ranges
    return text.replace("‑", "-").replace(" ", " ")


def _groq_wait(r) -> float:
    """Seconds to wait after a Groq 429, from x-ratelimit-reset-tokens
    (e.g. '51.495s' or '1m2.5s'), falling back to retry-after, capped at 65s."""
    raw = r.headers.get("x-ratelimit-reset-tokens", "")
    secs = 0.0
    m = re.fullmatch(r"(?:(\d+)m)?([\d.]+)s", raw.strip())
    if m:
        secs = int(m.group(1) or 0) * 60 + float(m.group(2))
    if secs <= 0:
        try:
            secs = float(r.headers.get("retry-after", 0))
        except ValueError:
            secs = 0.0
    return min(max(secs + 2, 10), 65)


def call_groq(user_msg: str, label: str) -> str:
    """Groq chat completion (OpenAI-compatible). Empty string on any failure."""
    if not GROQ_KEY:
        return ""
    body = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user_msg},
        ],
        # 0.4, not 0.75: at higher temps gpt-oss invented news causes that were
        # not in the headlines (e.g. an "Algorand upgrade") during testing.
        "temperature": 0.4,
        "max_completion_tokens": 1024,
        # gpt-oss is a reasoning model; low effort keeps the budget for the note.
        "reasoning_effort": "low",
    }
    headers = {"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"}
    attempts = GROQ_RETRIES
    for attempt in range(1, attempts + 1):
        try:
            r = requests.post(GROQ_ENDPOINT, json=body, headers=headers, timeout=TIMEOUT)
            if r.status_code == 429 and attempt < attempts:
                # Free tier is 8k tokens/min and each note is ~2k, so back-to-back
                # notes hit it. Groq's retry-after / "try again in 600ms" are too
                # optimistic for our request size; x-ratelimit-reset-tokens is the
                # real time until the token budget refills.
                wait = _groq_wait(r)
                print(f"  [{label}] groq rate-limited, waiting {wait:.0f}s "
                      f"(attempt {attempt}/{attempts})")
                time.sleep(wait)
                continue
            if r.status_code != 200:
                print(f"  [{label}] groq HTTP {r.status_code}: {r.text[:200]}")
                if attempt < attempts and r.status_code >= 500:
                    time.sleep(5 * attempt)
                    continue
                return ""
            text = (r.json()["choices"][0]["message"].get("content") or "").strip()
            if not text:
                print(f"  [{label}] groq empty response")
            return _clean(text)
        except Exception as e:
            print(f"  [{label}] groq attempt {attempt} failed: {e}")
            if attempt < RETRIES:
                time.sleep(3 * attempt)
    return ""


def call_llm(user_msg: str, label: str) -> str:
    """Groq first (free), Gemini as fallback."""
    text = call_groq(user_msg, label)
    if text:
        return text
    if API_KEY:
        if GROQ_KEY:
            print(f"  [{label}] falling back to Gemini")
        return call_gemini(user_msg, label)
    return ""


# --- news ----------------------------------------------------------------------


def _news_block(doc: dict, limit: int = 15) -> str | None:
    items = ((doc.get("news") or {}).get("items") or [])[:limit]
    if not items:
        return None
    lines = ["Recent market headlines (last 24h, newest first):"]
    lines += [f"  - [{n['source']}] {n['title']}" for n in items]
    return "\n".join(lines)


_NEWS_RULE = (
    " Use the headlines to explain WHY the market or a coin moved. Every cause, event, "
    "filing, upgrade or partnership you mention must appear in one of the headline "
    "lines above; you may name the outlet. Never invent, infer or embellish an event "
    "that is not listed. If no headline explains a coin's move, say plainly that the "
    "move has no news driver."
)


# --- per-page data slice builders ----------------------------------------------


def _coin_label(symbol: str, name_map: dict) -> str:
    n = name_map.get(symbol, "")
    return f"{symbol} ({n})" if n and n != symbol else symbol


def _market_line(doc: dict) -> str | None:
    """One-line global market regime for prompt context, or None if no market
    data yet. Rank is relative, so this is the denominator the AI must read
    every rank move against."""
    m = doc.get("market") or {}
    mcap = m.get("totalMcapUsd")
    if not mcap:
        return None
    parts = [f"total crypto mcap ${mcap / 1e12:.2f}T"]
    for key, lbl in (("change24hPct", "24h"), ("change7dPct", "7d"), ("change30dPct", "30d")):
        v = m.get(key)
        if isinstance(v, (int, float)):
            parts.append(f"{v:+.1f}% {lbl}")
    btc = m.get("btcDominance")
    dom = f", BTC dominance {btc:.0f}%" if isinstance(btc, (int, float)) else ""
    return f"Market regime: {', '.join(parts)} ({m.get('regime', 'unknown')}){dom}."


# Shared interpretation rule. Rank is a *relative* measure (top-200 by mcap), so
# a rank climb means different things in different tapes.
_REL_STRENGTH_RULE = (
    "Rank is relative: in a risk-off tape a coin climbing rank fell LESS than its "
    "peers, which is genuine relative strength worth weighting heavily; in a risk-on "
    "rip a rank climb is partly just beta. Read every rank move against the market "
    "regime line above, and flag coins climbing against a falling market as the "
    "highest-conviction strength."
)


def build_home_msg(doc: dict) -> str:
    meta = doc["metadata"]
    bw = meta["bearWindow"]
    nm = doc.get("nameMap", {})
    momentum = doc.get("momentum", {})
    overhang = doc.get("tables", {}).get("overhangRisk", [])[:6]

    movers_d7 = sorted(
        [(s, m) for s, m in momentum.items() if m.get("d7") is not None],
        key=lambda kv: kv[1]["d7"],
        reverse=True,
    )
    climbers_7d = movers_d7[:8]
    decliners_7d = sorted(movers_d7, key=lambda kv: kv[1]["d7"])[:8]
    movers_d30 = sorted(
        [(s, m) for s, m in momentum.items() if m.get("d30") is not None],
        key=lambda kv: kv[1]["d30"],
        reverse=True,
    )
    climbers_30d = movers_d30[:6]

    lines = ["Page: market overview homepage.", ""]
    lines.append(f"Dataset: {meta['snapshotCount']} weekly snapshots, "
                 f"{meta['coinCount']} coins, range {meta['firstDate']} to {meta['lastDate']}.")
    lines.append(f"Auto-detected bear window: {bw['peak'][:10]} to {bw['trough'][:10]}, "
                 f"top-200 mcap fell {bw['drawdownPct']:.1f}%.")
    mkt = _market_line(doc)
    if mkt:
        lines.append(mkt)
    lines.append("")
    lines.append("Top 8 rank climbers last 7 days (current rank, 7d delta):")
    for sym, m in climbers_7d:
        lines.append(f"  {_coin_label(sym, nm)}: rank {m['currentRank']}, +{m['d7']}")
    lines.append("")
    lines.append("Top 8 rank decliners last 7 days:")
    for sym, m in decliners_7d:
        lines.append(f"  {_coin_label(sym, nm)}: rank {m['currentRank']}, {m['d7']}")
    lines.append("")
    lines.append("Top 6 climbers last 30 days:")
    for sym, m in climbers_30d:
        lines.append(f"  {_coin_label(sym, nm)}: rank {m['currentRank']}, +{m['d30']}")
    lines.append("")

    # Sustained CG-trending coins also climbing on BOTH 7d and 30d.
    # This is the strongest "real story" signal: persistent attention plus
    # structural rank lift in both timeframes = not a one-day pump, not a
    # hype spike that fades. count30d >= 30 means ~1 trending appearance
    # per day on average over the last month.
    trending_per = (doc.get("trending") or {}).get("perCoin") or {}
    sustained_risers = []
    for sym, m in momentum.items():
        d7 = m.get("d7")
        d30 = m.get("d30")
        if d7 is None or d30 is None or d7 <= 0 or d30 <= 0:
            continue
        tp = trending_per.get(sym)
        if not tp:
            continue
        c30 = tp.get("count30d", 0)
        if c30 < 30:
            continue
        sustained_risers.append((sym, m, c30, tp.get("count24h", 0)))
    sustained_risers.sort(key=lambda t: (-t[2], -(t[1]["d7"] + t[1]["d30"])))
    sustained_risers = sustained_risers[:6]
    if sustained_risers:
        lines.append("Sustained CG-trending AND climbing on both 7d and 30d "
                     "(persistence + rank lift, not a single-day pump):")
        for sym, m, c30, c24 in sustained_risers:
            lines.append(f"  {_coin_label(sym, nm)}: rank {m['currentRank']}, "
                         f"+{m['d7']} (7d), +{m['d30']} (30d), "
                         f"seen on CG trending in {c30} of the 30-min snapshots over 30d "
                         f"({c24} in the last 24h; these are appearance counts, not multipliers)")
        lines.append("")

    lines.append("Biggest float overhang (lowest MC/FDV, hard-capped only):")
    for r in overhang:
        mc_fdv = r.get("current_mc_fdv")
        if mc_fdv is not None:
            lines.append(f"  {r['symbol']}: float {mc_fdv*100:.1f}%, rank {r.get('end_rank','?')}")
    lines.append("")
    nb = _news_block(doc)
    if nb:
        lines += [nb, ""]
    lines.append("Question: What mattered in the last 24h to 7d across rank movement and float? "
                 "Pick the one or two real stories. Be specific. "
                 "If the 'Sustained CG-trending AND climbing' list above has entries, "
                 "lead with those — that intersection (persistent attention + rank lift "
                 "both short and long term) is the highest-conviction signal we surface. "
                 "Name those coins by symbol and say what their setup is. "
                 + _REL_STRENGTH_RULE + (_NEWS_RULE if nb else ""))
    return "\n".join(lines)


def build_movements_msg(doc: dict) -> str:
    tables = doc["tables"]
    nm = doc.get("nameMap", {})

    def fmt_rows(rows, key="rank_delta"):
        out = []
        for r in rows:
            stale = " [stale " + str(r.get("days_since_last_seen", "")) + "d]" \
                if r.get("is_stale") else ""
            out.append(
                f"  {_coin_label(r['symbol'], nm)}: {r['start_rank']} -> {r['end_rank']} "
                f"({r[key]:+d}){stale}"
            )
        return out

    lines = ["Page: rank movements (climbers and decliners).", ""]
    mkt = _market_line(doc)
    if mkt:
        lines.append(mkt)
        lines.append("")
    lines.append("Top 10 structural climbers, full 2-year window:")
    lines.extend(fmt_rows(tables.get("climbersOverall", [])[:10]))
    lines.append("")
    lines.append("Top 10 bear-period climbers (rank gained during the auto-detected bear):")
    lines.extend(fmt_rows(tables.get("climbersBear", [])[:10]))
    lines.append("")
    lines.append("Top 10 persistent decliners:")
    lines.extend(fmt_rows(tables.get("persistentDecliners", [])[:10]))
    lines.append("")
    nb = _news_block(doc)
    if nb:
        lines += [nb, ""]
    lines.append("Question: What patterns or narratives explain these moves? "
                 "Pick one or two stories worth telling. Mention specific coins by symbol. "
                 "Flag any stale coins (likely delisted or nuked) explicitly. "
                 + _REL_STRENGTH_RULE + (_NEWS_RULE if nb else ""))
    return "\n".join(lines)


def build_trending_msg(doc: dict) -> str:
    t = doc.get("trending", {})
    now_list = t.get("trendingNow", [])[:15]
    per_coin = t.get("perCoin", {})
    new_entrants = t.get("newEntrants", [])
    fades = t.get("fadeAlerts", [])
    snap_count = t.get("snapshotCount30d", 0)

    top_persist = sorted(
        per_coin.values(),
        key=lambda c: c.get("count7d", 0),
        reverse=True,
    )[:12]

    lines = [f"Page: CoinGecko trending coins. Captured every 30 min, "
             f"{snap_count} snapshots over last 30 days.", ""]
    lines.append("Top 15 trending right now (position #1 to #15):")
    for i, c in enumerate(now_list, 1):
        lines.append(f"  #{i} {c.get('symbol','')}: {c.get('name','')}")
    lines.append("")
    lines.append("Top 12 by 7-day persistence (snapshots appeared on list):")
    for c in top_persist:
        lines.append(f"  {c['symbol']}: {c.get('count7d',0)} of {snap_count} "
                     f"snapshots, best position #{c.get('bestPosition',0)+1}")
    lines.append("")
    if new_entrants:
        lines.append("New entrants in last 48h (not on list before):")
        lines.append("  " + ", ".join(new_entrants[:15]))
        lines.append("")
    if fades:
        lines.append("Fade alerts (was hot in prior 7d, dead in last 24h):")
        for f in fades[:8]:
            lines.append(f"  {f['symbol']}: prior {f['priorHits']} hits -> "
                         f"last 24h {f['recentHits']} hits")
        lines.append("")

    # CEX-side cross-source: CG trending + CMC trending only.
    # We deliberately exclude Farcaster and Reddit from this block. Farcaster
    # is a narrow corner of crypto-social and treating its cashtag silence
    # as "social silence" produced wrong calls (e.g. PENGU is loud on X but
    # quiet on FC). Twitter signal will be added later via burner X login;
    # until then the AI gets CEX-side data only.
    cross = doc.get("crossSource") or {}
    cross_per = cross.get("perCoin") or {}
    if cross_per:
        # rank by CG + CMC 24h combined, ignore social columns for the AI
        def cex_total(c):
            return c["cg"]["d1"] + c["cmc"]["d1"]

        ranked = sorted(cross_per.values(), key=lambda c: -cex_total(c))
        top_cex = [c for c in ranked if cex_total(c) >= 1][:12]
        lines.append("CEX-side trending presence (last 24h, CG + CMC only):")
        for c in top_cex:
            lines.append(
                f"  {c['symbol']}: CG {c['cg']['d1']}, CMC {c['cmc']['d1']}"
            )
        # CG vs CMC divergence — meaningful CEX-side manipulation tell
        cg_only = [
            c for c in ranked
            if c["cg"]["d1"] >= 5 and c["cmc"]["d1"] == 0
        ][:6]
        cmc_only = [
            c for c in ranked
            if c["cmc"]["d1"] >= 5 and c["cg"]["d1"] == 0
        ][:6]
        if cg_only:
            lines.append("")
            lines.append("Loud on CG but absent from CMC trending:")
            for c in cg_only:
                lines.append(f"  {c['symbol']}: CG {c['cg']['d1']}, CMC 0")
        if cmc_only:
            lines.append("")
            lines.append("Loud on CMC but absent from CG trending (often a CMC manipulation tell):")
            for c in cmc_only:
                lines.append(f"  {c['symbol']}: CMC {c['cmc']['d1']}, CG 0")
        lines.append("")

    nb = _news_block(doc)
    if nb:
        lines += [nb, ""]
    lines.append("Question: What's heating up vs what's rolling over on CEX trending lists? "
                 "Distinguish sustained attention from single-event pumps. "
                 "Use the CG persistence + CG vs CMC divergence data above. "
                 "If a coin is loud on CMC but absent from CG, flag it as a likely CEX-side "
                 "manipulation tell. Call out anything PENGU-like that has held CG attention "
                 "for months. CRITICAL CONSTRAINT: we currently do NOT have Twitter, "
                 "general 'social media' or 'social sentiment' data. Do not speak about "
                 "'social silence', 'social loudness', or 'X buzz' at all. Stay strictly "
                 "on CG and CMC trending evidence"
                 + (", plus the news headlines above for why a coin is trending."
                    + _NEWS_RULE if nb else "."))
    return "\n".join(lines)


def build_narratives_msg(doc: dict) -> str:
    cats = doc.get("trending", {}).get("categories", {})
    snap_count = cats.get("snapshotCount", 0)
    now_list = cats.get("latestNow", [])[:8]
    per_item = cats.get("perItem", {})

    top_persist = sorted(
        per_item.values(),
        key=lambda c: c.get("count7d", 0),
        reverse=True,
    )[:10]

    lines = [f"Page: CoinGecko trending narratives (categories). "
             f"{snap_count} snapshots over last 30 days.", ""]
    lines.append("Currently hot categories (right now):")
    for i, c in enumerate(now_list, 1):
        lines.append(f"  #{i} {c.get('name','')}")
    lines.append("")
    lines.append("Top 10 by 7-day persistence:")
    for c in top_persist:
        lines.append(f"  {c.get('name','?')}: {c.get('count7d',0)} of {snap_count} snapshots, "
                     f"30d count {c.get('count30d',0)}")
    lines.append("")
    lines.append("Question: Which narrative is gaining mindshare vs losing it? "
                 "Look for rotation. AI Agents losing to Prediction Markets, that kind of thing. "
                 "If we have less than 5 days of data, say so plainly and call out what looks "
                 "like the dominant narrative anyway.")
    return "\n".join(lines)


# --- main ---------------------------------------------------------------------


def main():
    if not WEB_JSON.exists():
        print(f"no web.json at {WEB_JSON}, aborting")
        return 1
    doc = json.loads(WEB_JSON.read_text())

    if not GROQ_KEY and not API_KEY:
        print("warning: no GROQ_API_KEY or GEMINI_API_KEY set, existing notes will be kept")
    print(f"provider: {'groq ' + GROQ_MODEL if GROQ_KEY else 'gemini'}"
          f"{' (gemini fallback)' if GROQ_KEY and API_KEY else ''}")

    # Fetch headlines once per run; keep the previous set if every feed fails.
    try:
        from fetch_news import fetch_headlines
        items = fetch_headlines(hours=24, limit=20)
    except Exception as e:
        print(f"news fetch failed: {e}")
        items = []
    if items:
        doc["news"] = {
            "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "items": items,
        }
    print(f"news: {len(items)} headlines"
          + ("" if items else " (keeping previous set)"))

    builders = [
        ("home", build_home_msg),
        ("movements", build_movements_msg),
        ("trending", build_trending_msg),
        ("narratives", build_narratives_msg),
    ]

    # INSIGHTS_ONLY lets an intraday refresh regenerate just the insights that
    # actually have fresh inputs. Trending captures update every 30 min, so
    # `home` (its sustained-risers block reads live trending counts) and
    # `trending` are worth refreshing intraday. `movements` and `narratives`
    # read once-a-day rank/sector tables, so regenerating them intraday would
    # only reword identical data. When the var is set we preserve the existing
    # text for the untouched insights. Empty/unset = regenerate all four.
    only_env = os.environ.get("INSIGHTS_ONLY", "").strip()
    only = {s.strip() for s in only_env.split(",") if s.strip()} if only_env else None

    # Always start from the existing notes + their timestamps. A failed call
    # (quota, billing, outage) must KEEP the last good note rather than blank it:
    # overwriting with "" is what wiped every summary off the site for a month
    # when the Gemini credits ran out (HTTP 402) in Nov 2026.
    insights = dict(doc.get("insights") or {})
    stamps = dict(doc.get("insightsGeneratedAt") or {})
    if only:
        print(f"INSIGHTS_ONLY active: regenerating {sorted(only)}, "
              f"preserving {sorted(set(l for l, _ in builders) - only)}")

    attempted = failed = 0
    for label, builder in builders:
        if only and label not in only:
            continue
        attempted += 1
        msg = builder(doc)
        text = call_llm(msg, label)
        if text:
            print(f"  [{label}] {len(text.split())} words")
            insights[label] = text
            stamps[label] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            failed += 1
            print(f"  [{label}] generation failed, keeping previous note "
                  f"(from {stamps.get(label, 'never')})")

    doc["insights"] = insights
    doc["insightsGeneratedAt"] = stamps
    WEB_JSON.write_text(json.dumps(doc, default=str))
    nonempty = sum(1 for v in insights.values() if v)
    print(f"wrote {WEB_JSON} with {nonempty}/4 insights populated")
    # Fail loudly when every call failed, so the run goes red and GitHub emails
    # you, instead of reporting success while nothing was generated.
    if attempted and failed == attempted:
        print(f"ERROR: all {attempted} insight calls failed; see HTTP errors above")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
