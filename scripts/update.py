#!/usr/bin/env python3
"""
Geopolitics & Military Intelligence Dashboard — Update Pipeline
===============================================================
4-stage pipeline:
  1. Ingest      → Fetch RSS feeds, deduplicate, update source health
  2. Audit       → Evaluate expired PENDING forecasts via Gemini
  3. Recalibrate → Refine analytical rules from post-mortem analysis
  4. Synthesize  → Generate Top-10 events + 3 new 7-day forecasts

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

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_json(path: Path):
    """Load a JSON file and return parsed data."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data):
    """Save data as pretty-printed JSON."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)


def call_gemini(client, prompt: str) -> dict:
    """Call Gemini API with JSON output mode and return parsed dict."""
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
    # Strip markdown code fences if the model wraps output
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
                # Parse publication timestamp
                pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if pub_parsed:
                    try:
                        dt = datetime(*pub_parsed[:6], tzinfo=timezone.utc)
                    except (ValueError, TypeError):
                        dt = NOW
                    if dt < cutoff:
                        continue
                else:
                    dt = NOW  # Assume recent if no timestamp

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
    """Evaluate PENDING forecasts whose evaluation_date has passed."""
    print("\n╔══ Stage 2: Audit Expired Forecasts ══╗")
    today = NOW.date()
    evaluated = []

    pending = [
        f for f in forecasts
        if f["status"] == "PENDING"
        and datetime.fromisoformat(f["evaluation_date"]).date() <= today
    ]

    if not pending:
        print("  (no expired PENDING forecasts)")
        return evaluated

    for fc in pending:
        label = fc["prediction"][:70]
        print(f"  ▸ Evaluating {fc['forecast_id']}: {label}…")

        if dry_run:
            fc["status"]         = "EVALUATED"
            fc["actual_outcome"] = 0
            fc["brier_score"]    = round(fc["confidence_score"] ** 2, 4)
            fc["post_mortem"]    = "[DRY RUN] Evaluation skipped — no Gemini API key."
            evaluated.append(fc)
            continue

        # Build contextual article digest for evaluation
        article_digest = "\n".join(
            f"- [{a['source_name']}] {a['title']}: {a['summary'][:200]}"
            for a in articles[:50]
        )

        prompt = f"""You are a rigorous geopolitical forecast auditor.

FORECAST TO EVALUATE:
  Forecast ID:  {fc['forecast_id']}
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

    # Recompute rolling metrics over all evaluated forecasts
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

    # Build post-mortem digest
    pm_digest = "\n".join(
        f"- {f['forecast_id']} (conf={f['confidence_score']}, outcome={f['actual_outcome']}, "
        f"brier={f['brier_score']}): {f.get('post_mortem', 'N/A')}"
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

def stage_synthesize(articles: list, calibration: dict, forecasts: list,
                     client, dry_run: bool) -> tuple:
    """Generate Top 10 events and 3 new 7-day forecasts."""
    print("\n╔══ Stage 4: Synthesize & Forecast ══╗")

    feed = load_json(FEED_PATH)

    if dry_run:
        print("  [DRY RUN] Skipping synthesis — preserving existing feed data.")
        feed["last_updated"] = NOW.isoformat()
        return feed, forecasts

    if not articles:
        print("  ⚠ No articles ingested — skipping synthesis.")
        feed["last_updated"] = NOW.isoformat()
        return feed, forecasts

    # Build article digest (limit to ~60 for context window)
    article_digest = "\n".join(
        f"[{a['source_name']}] {a['title']}\n  URL: {a['url']}\n  {a['summary'][:250]}"
        for a in articles[:60]
    )
    rules_text = json.dumps(calibration.get("rules", []), indent=2)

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
      "synthesis": "<3-5 sentence intelligence brief synthesizing multiple sources into one coherent narrative>",
      "source_urls": ["<url1>", "<url2>"]
    }}
  ],
  "new_forecasts": [
    {{
      "prediction": "<specific, falsifiable prediction>",
      "metric": "<concrete, observable evaluation criteria>",
      "target_region": "<region>",
      "confidence_score": 0.55
    }}
  ]
}}

INSTRUCTIONS:
1. top_events: Cluster articles about the same event. Rank 1-10 by strategic impact. Include 10 events.
2. new_forecasts: Generate exactly 3 new 7-day forecasts with realistic confidence scores (apply calibration rules).
3. Each forecast must be falsifiable with clear pass/fail criteria.
4. Confidence scores should reflect calibration rules — do not systematically over-assign high confidence."""

    try:
        result = call_gemini(client, prompt)

        # Process top events
        top_events = result.get("top_events", [])[:10]
        for i, evt in enumerate(top_events, 1):
            evt["rank"] = i  # Ensure correct ranking

        # Process new forecasts
        new_forecasts_raw = result.get("new_forecasts", [])[:3]
        new_forecasts = []
        for nf in new_forecasts_raw:
            fc = {
                "forecast_id":    f"FC-{NOW.strftime('%Y%m%d')}-{len(forecasts) + len(new_forecasts) + 1:03d}",
                "created_at":     NOW.isoformat(),
                "evaluation_date": (NOW + timedelta(days=7)).strftime("%Y-%m-%d"),
                "target_region":  nf.get("target_region", "Global"),
                "prediction":     nf.get("prediction", ""),
                "metric":         nf.get("metric", ""),
                "confidence_score": min(max(float(nf.get("confidence_score", 0.5)), 0.0), 1.0),
                "status":         "PENDING",
                "actual_outcome": None,
                "brier_score":    None,
                "post_mortem":    None,
            }
            new_forecasts.append(fc)
            forecasts.append(fc)

        # Build updated feed
        all_eval = [
            f for f in forecasts
            if f["status"] == "EVALUATED" and f.get("brier_score") is not None
        ]
        feed = {
            "last_updated": NOW.isoformat(),
            "top_events": top_events,
            "active_forecasts": [f for f in forecasts if f["status"] == "PENDING"],
            "accuracy_metrics": {
                "rolling_accuracy_pct": calibration.get("accuracy_percentage", 0),
                "mean_brier_score": calibration.get("rolling_brier_score", 0),
                "total_evaluated": len(all_eval),
                "evaluation_window": "90 days",
            },
        }

        print(f"  → {len(top_events)} events, {len(new_forecasts)} new forecasts generated")
        return feed, forecasts

    except Exception as exc:
        print(f"  ✗ Gemini error: {exc}")
        feed["last_updated"] = NOW.isoformat()
        return feed, forecasts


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

    # Initialize Gemini client (only if not dry-run)
    client = None
    if not dry_run:
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
        except ImportError:
            print("ERROR: google-genai package not installed. Run: pip install google-genai")
            sys.exit(1)

    # Load current data files
    sources     = load_json(SOURCES_PATH)
    forecasts   = load_json(FORECASTS_PATH)
    calibration = load_json(CALIBRATION_PATH)

    # ── Stage 1: Ingest ──
    articles = stage_ingest(sources)
    save_json(SOURCES_PATH, sources)

    # ── Stage 2: Audit ──
    evaluated = stage_audit(forecasts, articles, client, dry_run)

    # ── Stage 3: Recalibrate ──
    calibration = stage_recalibrate(evaluated, calibration, forecasts, client, dry_run)
    save_json(CALIBRATION_PATH, calibration)

    # ── Stage 4: Synthesize ──
    feed, forecasts = stage_synthesize(articles, calibration, forecasts, client, dry_run)
    save_json(FEED_PATH, feed)
    save_json(FORECASTS_PATH, forecasts)

    print("\n" + "═" * 60)
    print(f"  ✅ Pipeline complete — {NOW.isoformat()}")
    print(f"     Articles ingested:  {len(articles)}")
    print(f"     Forecasts audited:  {len(evaluated)}")
    print(f"     Total forecasts:    {len(forecasts)}")
    print("═" * 60)


if __name__ == "__main__":
    main()
