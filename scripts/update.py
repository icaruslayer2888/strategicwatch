#!/usr/bin/env python3
"""
Geopolitics & Military Intelligence Dashboard — Update Pipeline
===============================================================
4-stage pipeline:
  1. Ingest      → Fetch RSS feeds, deduplicate, update source health
  2. Audit       → Evaluate expired PENDING forecasts via Gemini
  3. Recalibrate → Refine analytical rules from post-mortem analysis
  4. Synthesize  → Generate Top-10 events + new forecasts (3 horizons)

Forecast horizons:
  - 1-day   (evaluation_date = today + 1)
  - 1-week  (evaluation_date = today + 7)
  - 1-month (evaluation_date = today + 30)

CRITICAL DESIGN RULE — forecast immutability:
  Once a forecast is written to forecasts.json with status=PENDING,
  it is NEVER modified or replaced by a subsequent pipeline run.
  Only Stage 2 (Audit) may change a forecast's status from PENDING
  to EVALUATED when its evaluation_date has passed.
  Stage 4 only appends NEW forecasts, and only when the pipeline
  does not already have enough un-evaluated forecasts for a horizon.

Usage:
  python scripts/update.py              # Full run (requires GEMINI_API_KEY)
  python scripts/update.py --dry-run    # RSS-only, skip Gemini calls
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests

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

# How many PENDING forecasts per horizon we keep before generating new ones.
# If a horizon already has this many pending, we skip generation for it.
MIN_PENDING_PER_HORIZON = 1

# Horizon definitions: label → days offset for evaluation_date
HORIZONS = {
    "1-day":   1,
    "1-week":  7,
    "1-month": 30,
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)


def call_gemini(client, prompt: str) -> dict:
    from google.genai import types
    response = client.models.generate_content(
        model="gemini-2.0-flash",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.3,
        ),
    )
    text = response.text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*\n?", "", text)
        text = re.sub(r"\n?\s*```$", "", text)
    return json.loads(text)


# ===========================================================================
# Stage 1 — Ingest RSS Feeds
# ===========================================================================

def stage_ingest(sources: list) -> list:
    """Fetch all RSS feeds, extract articles from last 48 h, deduplicate."""
    print("\n╔══ Stage 1: Ingest RSS Feeds ══╗")
    cutoff = NOW - timedelta(hours=48)
    articles = []

    for src in sources:
        try:
            resp = requests.get(src["url"], timeout=15, headers={
                "User-Agent": "GeopoliticsDashboard/1.0 (RSS Aggregator)"
            })
            feed = feedparser.parse(resp.content)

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

                articles.append({
                    "title":       (entry.get("title") or "").strip(),
                    "url":         (entry.get("link") or "").strip(),
                    "published":   dt.isoformat(),
                    "summary":     (entry.get("summary") or "")[:600].strip(),
                    "source_id":   src["id"],
                    "source_name": src["name"],
                })
                count += 1

            src["status"]        = "OK"
            src["article_count"] = count
            src["last_polled"]   = NOW.isoformat()
            print(f"  ✓ {src['name']}: {count} articles")

        except Exception as exc:
            src["status"]        = "ERROR"
            src["article_count"] = 0
            src["last_polled"]   = NOW.isoformat()
            print(f"  ✗ {src['name']}: {exc}")

    # Deduplicate by URL
    seen_urls = set()
    unique = []
    for art in articles:
        url = art.get("url", "")
        if url and url not in seen_urls:
            seen_urls.add(url)
            unique.append(art)

    print(f"  ─ {len(unique)} unique articles (from {len(articles)} total)")
    return unique


# ===========================================================================
# Stage 2 — Audit Expired Forecasts
# ===========================================================================

def stage_audit(forecasts: list, articles: list, client, dry_run: bool) -> list:
    """
    Evaluate PENDING forecasts whose evaluation_date <= today.
    This is the ONLY place where a forecast's status changes.
    Forecasts are mutated in-place inside the shared list.
    """
    print("\n╔══ Stage 2: Audit Expired Forecasts ══╗")
    today = NOW.date()
    evaluated = []

    pending_expired = [
        f for f in forecasts
        if f["status"] == "PENDING"
        and datetime.fromisoformat(f["evaluation_date"]).date() <= today
    ]

    if not pending_expired:
        print("  (no expired PENDING forecasts)")
        return evaluated

    for fc in pending_expired:
        label = fc["prediction"][:70]
        horizon = fc.get("horizon", "unknown")
        print(f"  ▸ Evaluating [{horizon}] {fc['forecast_id']}: {label}…")

        if dry_run:
            fc["status"]         = "EVALUATED"
            fc["actual_outcome"] = 0
            fc["brier_score"]    = round(fc["confidence_score"] ** 2, 4)
            fc["post_mortem"]    = "[DRY RUN] Evaluation skipped — no Gemini API key."
            evaluated.append(fc)
            continue

        article_digest = "\n".join(
            f"- [{a['source_name']}] {a['title']}: {a['summary'][:200]}"
            for a in articles[:50]
        )

        prompt = f"""You are a rigorous geopolitical forecast auditor.

FORECAST TO EVALUATE:
  Forecast ID:  {fc['forecast_id']}
  Horizon:      {fc.get('horizon', 'unknown')}
  Created:      {fc['created_at']}
  Region:       {fc['target_region']}
  Prediction:   {fc['prediction']}
  Eval Metric:  {fc['metric']}
  Confidence:   {fc['confidence_score']}
  Eval Date:    {fc['evaluation_date']}

RECENT NEWS ARTICLES (use as evidence):
{article_digest}

TASK: Determine whether this prediction came true based on the evidence.

Return a JSON object with exactly these fields:
{{
  "actual_outcome": 1 or 0,
  "post_mortem": "2-3 sentence analysis explaining the outcome vs. the prediction, citing specific evidence."
}}

Rules:
- actual_outcome = 1 if the core prediction occurred or is clearly occurring.
- actual_outcome = 0 if it did not occur or evidence is insufficient.
- Be strict: partial fulfillment counts as 0 unless the core metric is met."""

        try:
            result = call_gemini(client, prompt)
            outcome = int(result.get("actual_outcome", 0))
            fc["actual_outcome"] = outcome
            fc["brier_score"]    = round((fc["confidence_score"] - outcome) ** 2, 4)
            fc["post_mortem"]    = result.get("post_mortem", "No analysis provided.")
            fc["status"]         = "EVALUATED"
            evaluated.append(fc)
            print(f"    → outcome={outcome}, brier={fc['brier_score']:.4f}")
        except Exception as exc:
            print(f"    ✗ Gemini error: {exc}")

    return evaluated


# ===========================================================================
# Stage 3 — Recalibrate Rules
# ===========================================================================

def stage_recalibrate(evaluated: list, calibration: dict, forecasts: list,
                      client, dry_run: bool) -> dict:
    """Update calibration rules based on newly evaluated forecasts."""
    print("\n╔══ Stage 3: Recalibrate ══╗")

    if not evaluated:
        print("  (no new evaluations — skipping)")
        return calibration

    all_eval = [
        f for f in forecasts
        if f["status"] == "EVALUATED" and f.get("brier_score") is not None
    ]
    if all_eval:
        brier_scores = [f["brier_score"] for f in all_eval]
        correct = sum(
            1 for f in all_eval
            if (f["confidence_score"] >= 0.5 and f["actual_outcome"] == 1)
            or (f["confidence_score"] < 0.5 and f["actual_outcome"] == 0)
        )
        calibration["rolling_brier_score"]  = round(sum(brier_scores) / len(brier_scores), 4)
        calibration["accuracy_percentage"]  = round(100 * correct / len(all_eval), 1)
        calibration["total_evaluated"]      = len(all_eval)
        print(f"  Metrics: accuracy={calibration['accuracy_percentage']}%, "
              f"brier={calibration['rolling_brier_score']}")

    if dry_run:
        print("  [DRY RUN] Skipping rule refinement.")
        calibration["last_updated"] = NOW.isoformat()
        return calibration

    pm_digest = "\n".join(
        f"- {f['forecast_id']} [{f.get('horizon','?')}] (conf={f['confidence_score']}, "
        f"outcome={f['actual_outcome']}, brier={f['brier_score']}): "
        f"{f.get('post_mortem', 'N/A')}"
        for f in evaluated
    )
    rules_json = json.dumps(calibration.get("rules", []), indent=2)

    prompt = f"""You are a forecasting calibration engine. Based on recent evaluation results,
refine the analytical adjustment rules (5-10 rules) to improve future geopolitical predictions.

CURRENT RULES:
{rules_json}

RECENT POST-MORTEMS:
{pm_digest}

CURRENT METRICS: Accuracy={calibration.get('accuracy_percentage', 'N/A')}%, Mean Brier={calibration.get('rolling_brier_score', 'N/A')}

Return JSON:
{{
  "rules": [
    {{
      "rule_id": "R-001",
      "category": "<bias/pattern category>",
      "rule": "<concise analytical adjustment rule>",
      "learned_from": "<which forecast error or pattern inspired this>",
      "active": true
    }}
  ]
}}

Provide 5-10 rules. Keep existing good rules, modify or replace weak ones, and add new ones
if the post-mortems reveal new systematic biases."""

    try:
        result = call_gemini(client, prompt)
        new_rules = result.get("rules", [])
        if new_rules:
            calibration["rules"] = new_rules
            print(f"  → Updated to {len(new_rules)} rules")
        else:
            print("  → No rule changes returned")
    except Exception as exc:
        print(f"  ✗ Gemini error: {exc}")

    calibration["last_updated"] = NOW.isoformat()
    return calibration


# ===========================================================================
# Stage 4 — Synthesize & Forecast
# ===========================================================================

def _pending_count_by_horizon(forecasts: list) -> dict:
    """Return count of currently PENDING forecasts per horizon."""
    counts = {h: 0 for h in HORIZONS}
    for f in forecasts:
        if f["status"] == "PENDING":
            h = f.get("horizon")
            if h in counts:
                counts[h] += 1
    return counts


def stage_synthesize(articles: list, calibration: dict, forecasts: list,
                     client, dry_run: bool) -> tuple:
    """
    Generate Top 10 clustered events + new forecasts per horizon.

    NEW FORECAST LOGIC (immutability guarantee):
    - For each horizon (1-day, 1-week, 1-month), check how many PENDING
      forecasts already exist for that horizon.
    - Only request a NEW forecast for horizons that have FEWER than
      MIN_PENDING_PER_HORIZON pending forecasts.
    - Newly generated forecasts are APPENDED to forecasts.json; existing
      PENDING forecasts are never touched.
    """
    print("\n╔══ Stage 4: Synthesize & Forecast ══╗")

    feed = load_json(FEED_PATH)

    if dry_run:
        print("  [DRY RUN] Skipping synthesis — preserving existing feed data.")
        feed["last_updated"] = NOW.isoformat()
        # Still rebuild active_forecasts from the live ledger
        feed["active_forecasts"] = [f for f in forecasts if f["status"] == "PENDING"]
        _rebuild_feed_metrics(feed, calibration, forecasts)
        return feed, forecasts

    if not articles:
        print("  ⚠ No articles ingested — skipping synthesis.")
        feed["last_updated"] = NOW.isoformat()
        feed["active_forecasts"] = [f for f in forecasts if f["status"] == "PENDING"]
        _rebuild_feed_metrics(feed, calibration, forecasts)
        return feed, forecasts

    # Determine which horizons need new forecasts
    pending_counts = _pending_count_by_horizon(forecasts)
    horizons_needed = [
        h for h, count in pending_counts.items()
        if count < MIN_PENDING_PER_HORIZON
    ]
    print(f"  Pending counts per horizon: {pending_counts}")
    print(f"  Horizons needing new forecasts: {horizons_needed if horizons_needed else 'none'}")

    article_digest = "\n".join(
        f"[{a['source_name']}] {a['title']}\n  URL: {a['url']}\n  {a['summary'][:250]}"
        for a in articles[:60]
    )
    rules_text = json.dumps(calibration.get("rules", []), indent=2)

    # Build horizon instructions
    if horizons_needed:
        horizon_instruction = "\n".join(
            f'  - horizon "{h}": evaluation_date = {(NOW + timedelta(days=HORIZONS[h])).strftime("%Y-%m-%d")} '
            f'(+{HORIZONS[h]} day{"s" if HORIZONS[h] > 1 else ""})'
            for h in horizons_needed
        )
        forecast_instruction = f"""Generate exactly {len(horizons_needed)} new forecast(s), one for each horizon below:
{horizon_instruction}

Each forecast in new_forecasts must include a "horizon" field matching one of the horizons listed above."""
    else:
        forecast_instruction = "No new forecasts are needed this run (all horizons have sufficient pending forecasts). Return new_forecasts as an empty array []."

    prompt = f"""You are an elite geopolitical and military intelligence analyst.
Today is {NOW.strftime('%Y-%m-%d')}.

ACTIVE CALIBRATION RULES (apply these to avoid past analytical biases):
{rules_text}

INGESTED ARTICLES (last 48 hours):
{article_digest}

TASK: Produce a JSON object with exactly these fields:

{{
  "top_events": [
    {{
      "rank": 1,
      "title": "<concise event title>",
      "region": "<geographic region>",
      "threat_level": "CRITICAL|HIGH|ELEVATED|MODERATE|LOW",
      "synthesis": "<3-5 sentence intelligence brief synthesizing multiple sources>",
      "source_urls": ["<url1>", "<url2>"]
    }}
  ],
  "new_forecasts": [
    {{
      "horizon": "1-day|1-week|1-month",
      "prediction": "<specific, falsifiable prediction>",
      "metric": "<concrete, observable evaluation criteria>",
      "target_region": "<region>",
      "confidence_score": 0.55
    }}
  ]
}}

INSTRUCTIONS:
1. top_events: Cluster articles about the same event. Rank 1-10 by strategic impact. Include exactly 10 events.
2. {forecast_instruction}
3. Each forecast must be falsifiable with clear pass/fail criteria appropriate for its time horizon.
4. 1-day forecasts should cover imminent/tactical developments. 1-week forecasts cover operational events. 1-month forecasts cover strategic/political shifts.
5. Confidence scores must respect calibration rules — do not over-assign high confidence."""

    try:
        result = call_gemini(client, prompt)

        # Process top events
        top_events = result.get("top_events", [])[:10]
        for i, evt in enumerate(top_events, 1):
            evt["rank"] = i

        # Process new forecasts — only for horizons that needed them
        new_forecasts_raw = result.get("new_forecasts", [])
        new_forecasts = []

        # Build a unique sequential ID suffix based on existing forecast count
        fc_counter = len(forecasts)

        for nf in new_forecasts_raw:
            h = nf.get("horizon", "")
            if h not in horizons_needed:
                # Safety guard: Gemini returned a horizon we didn't ask for — skip it
                print(f"  ⚠ Skipping unexpected horizon '{h}' from Gemini")
                continue
            fc_counter += 1
            fc = {
                "forecast_id":      f"FC-{NOW.strftime('%Y%m%d')}-{fc_counter:03d}",
                "created_at":       NOW.isoformat(),
                "horizon":          h,
                "evaluation_date":  (NOW + timedelta(days=HORIZONS[h])).strftime("%Y-%m-%d"),
                "target_region":    nf.get("target_region", "Global"),
                "prediction":       nf.get("prediction", ""),
                "metric":           nf.get("metric", ""),
                "confidence_score": min(max(float(nf.get("confidence_score", 0.5)), 0.0), 1.0),
                "status":           "PENDING",
                "actual_outcome":   None,
                "brier_score":      None,
                "post_mortem":      None,
            }
            new_forecasts.append(fc)
            forecasts.append(fc)   # Append to master ledger; existing entries untouched

        # Rebuild feed — active_forecasts always comes from the LIVE ledger,
        # not from Gemini output, ensuring immutability.
        feed = {
            "last_updated":    NOW.isoformat(),
            "top_events":      top_events,
            "active_forecasts": [f for f in forecasts if f["status"] == "PENDING"],
        }
        _rebuild_feed_metrics(feed, calibration, forecasts)

        print(f"  → {len(top_events)} events, {len(new_forecasts)} new forecasts appended")
        return feed, forecasts

    except Exception as exc:
        print(f"  ✗ Gemini error: {exc}")
        feed["last_updated"] = NOW.isoformat()
        feed["active_forecasts"] = [f for f in forecasts if f["status"] == "PENDING"]
        _rebuild_feed_metrics(feed, calibration, forecasts)
        return feed, forecasts


def _rebuild_feed_metrics(feed: dict, calibration: dict, forecasts: list):
    """Recompute accuracy_metrics block from live data."""
    all_eval = [
        f for f in forecasts
        if f["status"] == "EVALUATED" and f.get("brier_score") is not None
    ]
    feed["accuracy_metrics"] = {
        "rolling_accuracy_pct": calibration.get("accuracy_percentage", 0),
        "mean_brier_score":     calibration.get("rolling_brier_score", 0),
        "total_evaluated":      len(all_eval),
        "evaluation_window":    "90 days",
    }


# ===========================================================================
# Main Entry Point
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Update the Geopolitics & Military Intelligence Dashboard"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Run RSS ingestion only; skip all Gemini API calls"
    )
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY", "")
    dry_run = args.dry_run or not api_key

    if dry_run:
        print("═" * 60)
        print("  ⚠  DRY RUN MODE — Gemini API calls will be skipped")
        if not api_key:
            print("     (Reason: GEMINI_API_KEY not set)")
        print("═" * 60)
    else:
        print("═" * 60)
        print("  🔑 GEMINI_API_KEY detected — full pipeline run")
        print("═" * 60)

    client = None
    if not dry_run:
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
        except ImportError:
            print("ERROR: google-genai not installed. Run: pip install google-genai")
            sys.exit(1)

    sources     = load_json(SOURCES_PATH)
    forecasts   = load_json(FORECASTS_PATH)
    calibration = load_json(CALIBRATION_PATH)

    # Stage 1 — Ingest
    articles = stage_ingest(sources)
    save_json(SOURCES_PATH, sources)

    # Stage 2 — Audit (mutates forecasts in-place)
    evaluated = stage_audit(forecasts, articles, client, dry_run)

    # Stage 3 — Recalibrate
    calibration = stage_recalibrate(evaluated, calibration, forecasts, client, dry_run)
    save_json(CALIBRATION_PATH, calibration)

    # Stage 4 — Synthesize (only appends new forecasts; never overwrites)
    feed, forecasts = stage_synthesize(articles, calibration, forecasts, client, dry_run)
    save_json(FEED_PATH, feed)
    save_json(FORECASTS_PATH, forecasts)

    pending   = [f for f in forecasts if f["status"] == "PENDING"]
    evaluated_all = [f for f in forecasts if f["status"] == "EVALUATED"]

    print("\n" + "═" * 60)
    print(f"  ✅ Pipeline complete — {NOW.isoformat()}")
    print(f"     Articles ingested:  {len(articles)}")
    print(f"     Forecasts audited:  {len(evaluated)}")
    print(f"     Total PENDING:      {len(pending)}")
    print(f"     Total EVALUATED:    {len(evaluated_all)}")
    print("═" * 60)


if __name__ == "__main__":
    main()
