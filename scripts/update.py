#!/usr/bin/env python3
"""
Geopolitics & Military Intelligence Dashboard — Update Pipeline
===============================================================
Multi-model fallback chain:
  1. Google: gemma-4-31b-it → gemma-4-4b-it → gemini-3.8-flash → gemini-3.5-flash-lite
  2. Groq:   llama-3.3-70b-versatile → llama-3.1-8b-instant

4-stage pipeline:
  1. Ingest      → Fetch RSS feeds, deduplicate, update source health
  2. Audit       → Evaluate expired PENDING forecasts
  3. Recalibrate → Refine analytical rules from post-mortems
  4. Synthesize  → Generate Top-10 events + new forecasts per horizon

Forecast horizons:  1-day (+1d) | 1-week (+7d) | 1-month (+30d)

IMMUTABILITY RULE:
  Once written as PENDING, a forecast is NEVER modified or replaced.
  Stage 2 (Audit) is the ONLY place that sets status → EVALUATED.
  Stage 4 only APPENDS new forecasts for horizons that need them.

Usage:
  python scripts/update.py              # Full run
  python scripts/update.py --dry-run    # RSS only, no AI calls
"""

import argparse
import json
import os
import re
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests

socket.setdefaulttimeout(10)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "public" / "data"

SOURCES_PATH     = DATA_DIR / "sources.json"
FEED_PATH        = DATA_DIR / "current_feed.json"
FORECASTS_PATH   = DATA_DIR / "forecasts.json"
CALIBRATION_PATH = DATA_DIR / "calibration_rules.json"

NOW = datetime.now(timezone.utc)

# ---------------------------------------------------------------------------
# Model configuration — tried in order, first success wins
# ---------------------------------------------------------------------------
GOOGLE_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemma-4-31b-it",
]

GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]

# How many PENDING forecasts per horizon to maintain (at least 3 per category)
TARGET_PER_HORIZON = 3

HORIZONS = {
    "1-day":   1,
    "1-week":  7,
    "1-month": 30,
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_json(path: Path, default=None):
    if not path.exists():
        return default if default is not None else {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def extract_json(text: str) -> dict:
    """Strip markdown fences and extract the first {...} block."""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*\n?", "", cleaned)
    cleaned = re.sub(r"\n?\s*```$", "", cleaned)
    start = cleaned.find("{")
    end   = cleaned.rfind("}")
    if start != -1 and end != -1:
        cleaned = cleaned[start:end + 1]
    return json.loads(cleaned)


# ---------------------------------------------------------------------------
# AI call with model fallback chain
# ---------------------------------------------------------------------------

def call_google(client, model: str, prompt: str) -> dict:
    from google.genai import types
    full = prompt + "\n\nRespond ONLY with valid raw JSON. No markdown fences."
    resp = client.models.generate_content(
        model=model,
        contents=full,
        config=types.GenerateContentConfig(temperature=0.3),
    )
    return extract_json(resp.text)


def call_groq(groq_key: str, model: str, prompt: str) -> dict:
    resp = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": "You are a geopolitical intelligence engine. Always respond with valid raw JSON only."},
                {"role": "user",   "content": prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.3,
        },
        timeout=45,
    )
    resp.raise_for_status()
    return extract_json(resp.json()["choices"][0]["message"]["content"])


def call_ai(prompt: str, google_client, groq_key: str) -> dict:
    """
    Try every Google model first, then every Groq model.
    Raises RuntimeError only if ALL options are exhausted.
    """
    if google_client:
        for model in GOOGLE_MODELS:
            try:
                print(f"  [AI] Google / {model}…")
                return call_google(google_client, model, prompt)
            except Exception as exc:
                print(f"  [WARN] {model}: {str(exc)[:120]}")

    if groq_key:
        for model in GROQ_MODELS:
            try:
                print(f"  [AI] Groq / {model}…")
                return call_groq(groq_key, model, prompt)
            except Exception as exc:
                print(f"  [WARN] Groq {model}: {str(exc)[:120]}")

    raise RuntimeError("All AI models (Google + Groq) failed.")


# ===========================================================================
# Stage 1 — Ingest RSS Feeds
# ===========================================================================

def stage_ingest(sources: list) -> list:
    print("\n╔══ Stage 1: Ingest RSS Feeds ══╗")
    cutoff  = NOW - timedelta(hours=48)
    articles = []
    seen_urls: set = set()

    for src in sources:
        url = src.get("url", "")
        if not url:
            continue
        try:
            resp = requests.get(url, timeout=15, headers={
                "User-Agent": "GeopoliticsDashboard/2.0 (RSS Aggregator)"
            })
            feed = feedparser.parse(resp.content)

            if not feed.entries and getattr(feed, "bozo", False):
                raise ValueError(f"Feed parse error: {feed.bozo_exception}")

            count = 0
            for entry in feed.entries:
                pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if pub_parsed:
                    try:
                        dt = datetime(*pub_parsed[:6], tzinfo=timezone.utc)
                    except (ValueError, TypeError):
                        dt = NOW
                    if dt < cutoff:
                        continue
                else:
                    dt = NOW

                link    = (entry.get("link") or "").strip()
                title   = (entry.get("title") or "").strip()
                summary = (entry.get("summary") or entry.get("description") or "")[:400].strip()

                if not link or not title or link in seen_urls:
                    continue

                seen_urls.add(link)
                count += 1
                articles.append({
                    "source_id":   src.get("id", src.get("name")),
                    "source_name": src.get("name"),
                    "title":       title,
                    "summary":     summary,
                    "url":         link,
                    "published":   dt.isoformat(),
                })

            src["status"]        = "OK"
            src["article_count"] = count
            src["last_polled"]   = NOW.isoformat()
            print(f"  ✓ {src['name']}: {count} articles")

        except Exception as exc:
            src["status"]        = "ERROR"
            src["article_count"] = 0
            src["last_polled"]   = NOW.isoformat()
            print(f"  ✗ {src['name']}: {str(exc)[:100]}")

    print(f"  ─ {len(articles)} unique articles from {len(sources)} feeds")
    return articles


# ===========================================================================
# Stage 2 — Audit Expired Forecasts
# ===========================================================================

def stage_audit(forecasts: list, articles: list, google_client, groq_key: str, dry_run: bool) -> list:
    """
    Evaluate PENDING forecasts whose evaluation_date <= today.
    Mutates forecasts in-place. This is the ONLY place status changes.
    """
    print("\n╔══ Stage 2: Audit Expired Forecasts ══╗")
    today = NOW.date()

    pending_expired = [
        f for f in forecasts
        if f.get("status") == "PENDING"
        and datetime.fromisoformat(f["evaluation_date"]).date() <= today
    ]

    if not pending_expired:
        print("  (no expired PENDING forecasts)")
        return []

    print(f"  {len(pending_expired)} forecasts due for evaluation")

    if dry_run:
        for fc in pending_expired:
            fc["status"]         = "EVALUATED"
            fc["actual_outcome"] = 0
            fc["brier_score"]    = round(fc["confidence_score"] ** 2, 4)
            fc["post_mortem"]    = "[DRY RUN] Evaluation skipped — no AI keys."
        return pending_expired

    article_digest = json.dumps(articles[:45], indent=2)

    prompt = (
        "You are a strict geopolitical intelligence auditor. Compare each expired forecast "
        "against the ingested news articles. Set actual_outcome=1 if the prediction occurred, "
        "0 if it did not. Provide a concise 2-3 sentence post_mortem citing evidence.\n\n"
        'Return JSON: {"evaluations": [{"forecast_id": "...", "actual_outcome": 0, "post_mortem": "..."}]}\n\n'
        f"EXPIRED FORECASTS:\n{json.dumps(pending_expired, indent=2)}\n\n"
        f"RECENT NEWS ARTICLES:\n{article_digest}"
    )

    try:
        result = call_ai(prompt, google_client, groq_key)
        eval_map = {e["forecast_id"]: e for e in result.get("evaluations", [])}

        for fc in forecasts:
            fid = fc.get("forecast_id")
            if fid in eval_map:
                outcome          = int(eval_map[fid].get("actual_outcome", 0))
                fc["actual_outcome"] = outcome
                fc["brier_score"]    = round((fc["confidence_score"] - outcome) ** 2, 4)
                fc["post_mortem"]    = eval_map[fid].get("post_mortem", "No analysis.")
                fc["status"]         = "EVALUATED"
                print(f"  ✓ {fid}: outcome={outcome}, brier={fc['brier_score']:.4f}")

        return [f for f in pending_expired if f.get("status") == "EVALUATED"]

    except Exception as exc:
        print(f"  ✗ Audit AI error: {exc}")
        return []


# ===========================================================================
# Stage 3 — Recalibrate Rules
# ===========================================================================

def _normalize_rules(rules: list) -> list:
    out = []
    for i, r in enumerate(rules, 1):
        if isinstance(r, dict):
            out.append({
                "rule_id":      r.get("rule_id", f"R-{i:03d}"),
                "category":     r.get("category", "ANALYTICAL"),
                "rule":         r.get("rule", ""),
                "learned_from": r.get("learned_from", "Historical forecast audit"),
                "active":       r.get("active", True),
            })
        else:
            out.append({"rule_id": f"R-{i:03d}", "category": "ANALYTICAL",
                        "rule": str(r), "learned_from": "Historical audit", "active": True})
    return out


def stage_recalibrate(evaluated: list, calibration: dict, forecasts: list,
                      google_client, groq_key: str, dry_run: bool) -> dict:
    print("\n╔══ Stage 3: Recalibrate ══╗")

    # Always recompute metrics from live ledger
    all_eval = [f for f in forecasts
                if f.get("status") == "EVALUATED" and f.get("brier_score") is not None]
    if all_eval:
        brier_scores = [f["brier_score"] for f in all_eval]
        correct = sum(
            1 for f in all_eval
            if (f["confidence_score"] >= 0.5 and f["actual_outcome"] == 1)
            or (f["confidence_score"] <  0.5 and f["actual_outcome"] == 0)
        )
        calibration["rolling_brier_score"] = round(sum(brier_scores) / len(brier_scores), 4)
        calibration["accuracy_percentage"] = round(100 * correct / len(all_eval), 1)
        calibration["total_evaluated"]     = len(all_eval)
        print(f"  Metrics → accuracy={calibration['accuracy_percentage']}%, "
              f"brier={calibration['rolling_brier_score']}")

    if not evaluated:
        print("  (no new evaluations — skipping rule update)")
        calibration["last_updated"] = NOW.isoformat()
        return calibration

    if dry_run:
        print("  [DRY RUN] Skipping rule refinement.")
        calibration["last_updated"] = NOW.isoformat()
        return calibration

    post_mortems = [
        f"{f['forecast_id']} [{f.get('horizon','?')}] conf={f['confidence_score']} "
        f"outcome={f['actual_outcome']} brier={f['brier_score']}: {f.get('post_mortem','')}"
        for f in evaluated
    ]

    prompt = (
        "Update these geopolitical forecasting calibration rules based on new post-mortem lessons. "
        "Return 5-8 concise, specific rules that correct past analytical biases.\n\n"
        'Return JSON: {"rules": [{"rule_id": "R-001", "category": "...", "rule": "...", "learned_from": "...", "active": true}]}\n\n'
        f"CURRENT RULES:\n{json.dumps(calibration.get('rules', []), indent=2)}\n\n"
        f"NEW POST-MORTEMS:\n{json.dumps(post_mortems, indent=2)}"
    )

    try:
        result = call_ai(prompt, google_client, groq_key)
        new_rules = _normalize_rules(result.get("rules", []))
        if new_rules:
            calibration["rules"] = new_rules
            print(f"  → Updated to {len(new_rules)} rules")
    except Exception as exc:
        print(f"  ✗ Recalibration AI error: {exc}")

    calibration["last_updated"] = NOW.isoformat()
    return calibration


# ===========================================================================
# Stage 4 — Synthesize & Forecast
# ===========================================================================

def _pending_by_horizon(forecasts: list) -> dict:
    counts = {h: 0 for h in HORIZONS}
    for f in forecasts:
        if f.get("status") == "PENDING" and f.get("horizon") in counts:
            counts[f["horizon"]] += 1
    return counts


def _rebuild_metrics(feed: dict, calibration: dict, forecasts: list):
    all_eval = [f for f in forecasts
                if f.get("status") == "EVALUATED" and f.get("brier_score") is not None]
    feed["accuracy_metrics"] = {
        "rolling_accuracy_pct": calibration.get("accuracy_percentage", 0),
        "mean_brier_score":     calibration.get("rolling_brier_score", 0),
        "total_evaluated":      len(all_eval),
        "evaluation_window":    "90 days",
    }


def stage_synthesize(articles: list, calibration: dict, forecasts: list,
                     google_client, groq_key: str, dry_run: bool) -> tuple:
    print("\n╔══ Stage 4: Synthesize & Forecast ══╗")

    feed = load_json(FEED_PATH, {})

    # Always rebuild active_forecasts from live ledger (immutability guarantee)
    feed["active_forecasts"] = [f for f in forecasts if f.get("status") == "PENDING"]
    feed["last_updated"]     = NOW.isoformat()
    _rebuild_metrics(feed, calibration, forecasts)

    if dry_run:
        print("  [DRY RUN] Skipping synthesis — preserving existing top_events.")
        return feed, forecasts

    if not articles:
        print("  ⚠ No articles — skipping synthesis.")
        return feed, forecasts

    # Determine which horizons need new forecasts to maintain TARGET_PER_HORIZON
    pending_counts     = _pending_by_horizon(forecasts)
    needed_per_horizon = {h: max(0, TARGET_PER_HORIZON - pending_counts[h]) for h in HORIZONS}
    total_needed       = sum(needed_per_horizon.values())
    print(f"  Pending per horizon: {pending_counts}")
    print(f"  Needed per horizon:  {needed_per_horizon} (total: {total_needed})")

    if total_needed > 0:
        req_lines = [
            f'  - {count} forecast(s) for horizon "{h}" (evaluation_date: {(NOW + timedelta(days=HORIZONS[h])).strftime("%Y-%m-%d")})'
            for h, count in needed_per_horizon.items() if count > 0
        ]
        forecast_instruction = (
            f"Generate exactly {total_needed} new forecast(s) distributed across these categories:\n"
            + "\n".join(req_lines) + "\n"
            'Each forecast must specify distinct target regions and events. Do not duplicate predictions across forecasts.\n'
            'Each forecast must include a "horizon" field ("1-day", "1-week", or "1-month").\n'
            "1-day: tactical/imminent military or diplomatic events (+24h).\n"
            "1-week: operational moves, parliamentary votes, planned summits, or supply shifts (+7d).\n"
            "1-month: strategic posture changes, treaties, election outcomes, or major doctrine shifts (+30d)."
        )
    else:
        forecast_instruction = (
            f"No new forecasts needed this run — all horizons have at least {TARGET_PER_HORIZON} pending forecasts. "
            "Return new_forecasts as an empty array []."
        )

    today_str = NOW.strftime("%Y-%m-%d")

    prompt = (
        f"You are a senior defense and geopolitical intelligence analyst. Today is {today_str}.\n\n"
        "CALIBRATION RULES (apply to avoid past biases):\n"
        f"{json.dumps(calibration.get('rules', []), indent=2)}\n\n"
        "====================================================================\n"
        "PART A — TOP EVENTS  (confirmed events from the last 48 hours)\n"
        "====================================================================\n"
        "Summarise the 10 most strategically significant events that have ALREADY OCCURRED "
        "in the past 48 hours according to the ingested articles. "
        "These are FACTS, not predictions.\n"
        "Schema per entry:\n"
        '  {"rank": 1, "title": "...", "region": "...", '
        '"threat_level": "CRITICAL|HIGH|ELEVATED|MODERATE|LOW", '
        '"synthesis": "3-5 sentence factual brief of confirmed events", '
        '"source_urls": ["https://..."]}\n'
        "Rules: cluster duplicate stories covering the same event into one entry. Include exactly 10.\n\n"
        "====================================================================\n"
        "PART B — FORECASTS  (events that have NOT YET occurred)\n"
        "====================================================================\n"
        f"{forecast_instruction}\n\n"
        "Schema per forecast entry:\n"
        '  {"horizon": "1-day|1-week|1-month", "target_region": "...", '
        '"prediction": "...", "rationale": "...", '
        '"metric": "...", "confidence_score": 0.60}\n\n'
        "FORECAST HARD RULES — violating any rule makes the forecast INVALID:\n"
        f"  1. TODAY is {today_str}. The 'prediction' field MUST describe an event that "
        f"has NOT yet occurred as of {today_str}. Use future tense only.\n"
        "  2. Do NOT restate, paraphrase, or reframe any headline already reported "
        "in the articles below. If an article confirms it happened, it is NOT a forecast.\n"
        "  3. Do NOT use past tense ('has', 'occurred', 'happened', 'confirmed', 'was') "
        "in the 'prediction' field.\n"
        "  4. Ground each forecast in TRENDS and MOMENTUM visible in the articles — "
        "reason about what comes NEXT, not what just happened.\n"
        "  5. 'rationale' (2–3 sentences): state 'Given [observed trend X], [Y outcome] "
        "is expected because [causal mechanism Z].'\n"
        "  6. 'metric': a binary, independently verifiable pass/fail criterion "
        "checkable on the evaluation_date (e.g. 'Reuters or AP will confirm X by YYYY-MM-DD').\n"
        "  7. Confidence: 0.50–0.75 for most predictions; >0.80 only if near-certain.\n\n"
        "Return JSON with exactly two top-level keys: top_events (array of 10) "
        "and new_forecasts (array).\n\n"
        f"INGESTED ARTICLES — confirmed past events, last 48 h as of {today_str}:\n"
        f"{json.dumps(articles[:55], indent=2)}"
    )

    try:
        result = call_ai(prompt, google_client, groq_key)

        # Top events
        raw_events = result.get("top_events") or result.get("top_occurrences") or []
        top_10 = []
        for idx, evt in enumerate(raw_events[:10], 1):
            raw_urls = evt.get("source_urls") or evt.get("sources") or []
            clean_urls = [
                u["url"] if isinstance(u, dict) and "url" in u else str(u)
                for u in raw_urls if u
            ]
            top_10.append({
                "rank":        evt.get("rank", idx),
                "title":       evt.get("title", "Untitled Event"),
                "region":      evt.get("region", "Global"),
                "threat_level": evt.get("threat_level", "MODERATE"),
                "synthesis":   evt.get("synthesis") or evt.get("summary") or "",
                "source_urls": clean_urls,
            })

        feed["top_events"] = top_10

        # New forecasts — appended up to needed count per horizon
        fc_counter = len(forecasts)
        new_count  = 0
        added_by_horizon = {h: 0 for h in HORIZONS}

        for nf in result.get("new_forecasts", []):
            h = nf.get("horizon", "")
            if h not in HORIZONS:
                print(f"  ⚠ Skipping unexpected horizon '{h}' from AI")
                continue
            if added_by_horizon[h] >= needed_per_horizon.get(h, 0):
                continue
            fc_counter += 1
            fc = {
                "forecast_id":      f"FC-{NOW.strftime('%Y%m%d')}-{fc_counter:03d}",
                "created_at":       NOW.isoformat(),
                "horizon":          h,
                "evaluation_date":  (NOW + timedelta(days=HORIZONS[h])).strftime("%Y-%m-%d"),
                "target_region":    nf.get("target_region", "Global"),
                "prediction":       nf.get("prediction", ""),
                "rationale":        nf.get("rationale", ""),
                "metric":           nf.get("metric", ""),
                "confidence_score": min(max(float(nf.get("confidence_score", 0.5)), 0.0), 1.0),
                "status":           "PENDING",
                "actual_outcome":   None,
                "brier_score":      None,
                "post_mortem":      None,
            }
            forecasts.append(fc)
            added_by_horizon[h] += 1
            new_count += 1

        # Rebuild active_forecasts from full ledger after appending
        feed["active_forecasts"] = [f for f in forecasts if f.get("status") == "PENDING"]
        _rebuild_metrics(feed, calibration, forecasts)

        print(f"  → {len(top_10)} events synthesized, {new_count} new forecasts appended")

    except Exception as exc:
        print(f"  ✗ Synthesis AI error: {exc}")

    return feed, forecasts


# ===========================================================================
# Main
# ===========================================================================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="RSS ingestion only; skip all AI calls")
    args = parser.parse_args()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key   = os.environ.get("GROQ_API_KEY",   "").strip()
    dry_run    = args.dry_run or (not gemini_key and not groq_key)

    print("═" * 60)
    if dry_run:
        print("  ⚠  DRY RUN — no AI keys set; RSS ingestion only")
    else:
        active = []
        if gemini_key: active.append(f"Google ({', '.join(GOOGLE_MODELS[:2])}…)")
        if groq_key:   active.append(f"Groq ({', '.join(GROQ_MODELS)})")
        print(f"  🔑 AI chain: {' → '.join(active)}")
    print("═" * 60)

    # Init Google client
    google_client = None
    if gemini_key and not dry_run:
        try:
            from google import genai
            from google.genai import types
            google_client = genai.Client(
                api_key=gemini_key,
                http_options=types.HttpOptions(api_version="v1beta"),
            )
        except ImportError:
            print("  ✗ google-genai not installed — falling back to Groq only")

    # Load data
    sources     = load_json(SOURCES_PATH, [])
    forecasts   = load_json(FORECASTS_PATH, [])
    calibration = load_json(CALIBRATION_PATH, {
        "rules": [], "rolling_brier_score": 0.25,
        "accuracy_percentage": 75.0, "total_evaluated": 0
    })
    calibration["rules"] = _normalize_rules(calibration.get("rules", []))

    # Pipeline
    articles = stage_ingest(sources)
    save_json(SOURCES_PATH, sources)

    evaluated = stage_audit(forecasts, articles, google_client, groq_key, dry_run)

    calibration = stage_recalibrate(evaluated, calibration, forecasts, google_client, groq_key, dry_run)
    save_json(CALIBRATION_PATH, calibration)

    feed, forecasts = stage_synthesize(articles, calibration, forecasts, google_client, groq_key, dry_run)
    save_json(FEED_PATH, feed)
    save_json(FORECASTS_PATH, forecasts)

    pending_all  = [f for f in forecasts if f.get("status") == "PENDING"]
    eval_all     = [f for f in forecasts if f.get("status") == "EVALUATED"]

    print("\n" + "═" * 60)
    print(f"  ✅ Done — {NOW.isoformat()}")
    print(f"     Articles ingested : {len(articles)}")
    print(f"     Forecasts audited : {len(evaluated)}")
    print(f"     Total PENDING     : {len(pending_all)}")
    print(f"     Total EVALUATED   : {len(eval_all)}")
    print("═" * 60)


if __name__ == "__main__":
    main()
