#!/usr/bin/env python3
"""
Geopolitics & Military Intelligence Dashboard — Update Pipeline
===============================================================
Multi-model fallback chain:
  1. Google: gemini-3.8-flash → gemini-3.5-flash-lite → gemma-4-31b-it
  2. Groq:   llama-3.3-70b-versatile → llama-3.1-8b-instant

TDMA + Uncapped Map-Reduce Pipeline:
  - Sources include standard RSS/Atom feeds, Bluesky RSS feeds, and public
    Telegram web channels (t.me/s/<channel>).
  - Pre-AI near-duplicate filtering merges cross-posted alerts before LLM calls.
  - TDMA mode (--mode auto):
      * 6 hourly slots (slot = UTC hour % 6).
      * Slots 1..5 ingest their assigned source slice (plus overdue catch-ups),
        distill new articles in paced chunks, and save compact digests in buffer.
      * Slot 0 ingests the final slice, merges all 48h distilled intelligence
        + rolling 35-day event archive for multi-day forecast auditing, runs
        Audit → Recalibrate → Synthesize (with structured ISO country tags),
        and writes public/data/*.json.
  - Full mode (--mode full):
      * Polls all sources, deduplicates, distills in paced chunks (no cap),
        and runs Audit → Recalibrate → Synthesize immediately.
"""

import argparse
import html
import json
import os
import re
import socket
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import feedparser
import requests

socket.setdefaulttimeout(10)

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "public" / "data"

SOURCES_PATH     = DATA_DIR / "sources.json"
FEED_PATH        = DATA_DIR / "current_feed.json"
FORECASTS_PATH   = DATA_DIR / "forecasts.json"
CALIBRATION_PATH = DATA_DIR / "calibration_rules.json"
HISTORY_PATH     = DATA_DIR / "history.json"
DEFAULT_BUFFER   = BASE_DIR / ".cache" / "tdma_buffer.json"

NOW = datetime.now(timezone.utc)

TOTAL_SLOTS           = 6
CATCHUP_HOURS         = 7
ARTICLE_WINDOW_HRS    = 48
ARCHIVE_WINDOW_DAYS   = 35
MAX_HISTORY_SNAPSHOTS = 28
CHUNK_SIZE            = 25
CHUNK_SLEEP_SECONDS   = 12

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "have", "has", "are",
    "was", "were", "will", "over", "amid", "after", "into", "says", "said",
    "new", "near", "their", "about", "more", "than", "been", "being", "also",
}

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


def clean_html(raw: str) -> str:
    """Convert HTML snippets (RSS descriptions / Telegram posts) to clean text."""
    if not raw:
        return ""
    text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", raw, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def derive_title(title: str, summary: str) -> str:
    """Ensure social posts without RSS <title> (e.g. Bluesky, Telegram) get a headline."""
    clean_title = clean_html(title)
    if clean_title:
        return clean_title[:180]
    if not summary:
        return ""
    first_line = summary.splitlines()[0].strip()
    if len(first_line) <= 140:
        return first_line
    cut = first_line[:140].rsplit(" ", 1)[0]
    return (cut or first_line[:140]).rstrip(",;:") + "…"


def parse_iso_dt(value: str):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _text_tokens(text: str) -> set:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if t not in STOPWORDS}


def _is_near_duplicate(tok_a: set, tok_b: set) -> bool:
    if len(tok_a) < 5 or len(tok_b) < 5:
        return False
    inter = len(tok_a & tok_b)
    if inter < 5:
        return False
    union = len(tok_a | tok_b)
    jaccard = inter / union if union else 0.0
    overlap = inter / min(len(tok_a), len(tok_b))
    return jaccard >= 0.64 or overlap >= 0.78


def deduplicate_near_duplicates(articles: list, existing_digests: list) -> tuple[list, int]:
    """Filter near-identical cross-posted alerts (e.g. Telegram reposts) before AI distillation."""
    reference_tokens = [
        _text_tokens(f"{d.get('title', '')} {d.get('summary', '')}")
        for d in existing_digests
    ]
    kept = []
    dropped = 0
    for art in articles:
        toks = _text_tokens(f"{art.get('title', '')} {art.get('summary', '')[:220]}")
        if any(_is_near_duplicate(toks, ref) for ref in reference_tokens):
            dropped += 1
            continue
        reference_tokens.append(toks)
        kept.append(art)
    return kept, dropped


def _clean_iso_codes(raw_codes) -> list:
    if not isinstance(raw_codes, list):
        return []
    out = []
    seen = set()
    for code in raw_codes:
        c = re.sub(r"[^A-Z]", "", str(code).upper())
        if len(c) == 3 and c not in seen:
            seen.add(c)
            out.append(c)
    return out[:10]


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
# Stage 1 — Ingest (RSS/Atom, Bluesky RSS, Public Telegram t.me/s/)
# ===========================================================================

class _TelegramMessageParser(HTMLParser):
    """Extract text, permalink, and ISO timestamp from a single Telegram message wrap."""

    def __init__(self):
        super().__init__()
        self._text_depth = 0
        self.text_parts = []
        self.post_url = ""
        self.published = ""

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        cls = attr_map.get("class", "")
        if self._text_depth > 0:
            if tag == "br":
                self.text_parts.append("\n")
            self._text_depth += 1
        elif tag == "div" and "tgme_widget_message_text" in cls:
            self._text_depth = 1
        elif tag == "a" and "tgme_widget_message_date" in cls and not self.post_url:
            self.post_url = (attr_map.get("href") or "").strip()
        elif tag == "time" and not self.published:
            self.published = (attr_map.get("datetime") or "").strip()

    def handle_endtag(self, tag):
        if self._text_depth > 0:
            self._text_depth -= 1

    def handle_data(self, data):
        if self._text_depth > 0:
            self.text_parts.append(data)


def parse_telegram_source(src: dict, html_text: str, cutoff: datetime, seen_urls: set) -> tuple[list, int]:
    """Parse static public Telegram channel preview HTML (https://t.me/s/<channel>)."""
    items = []
    matched_count = 0
    blocks = html_text.split('class="tgme_widget_message_wrap')
    for block in blocks[1:]:
        parser = _TelegramMessageParser()
        parser.feed(block)
        parser.close()

        link = parser.post_url
        dt = parse_iso_dt(parser.published) or NOW
        if dt < cutoff:
            continue

        raw_text = re.sub(r"[ \t]+", " ", "".join(parser.text_parts)).strip()
        raw_text = "\n".join(ln.strip() for ln in raw_text.splitlines() if ln.strip())
        if not link or len(raw_text) < 20:
            continue

        matched_count += 1
        if link in seen_urls:
            continue

        seen_urls.add(link)
        title = derive_title("", raw_text)
        summary = raw_text[:450].strip()
        items.append({
            "source_id":   src.get("id", src.get("name")),
            "source_name": src.get("name"),
            "title":       title,
            "summary":     summary,
            "url":         link,
            "published":   dt.isoformat(),
        })
    return items, matched_count


def parse_rss_source(src: dict, content: bytes, cutoff: datetime, seen_urls: set) -> tuple[list, int]:
    """Parse standard RSS/Atom or Bluesky RSS feeds."""
    feed = feedparser.parse(content)
    if not feed.entries and getattr(feed, "bozo", False):
        raise ValueError(f"Feed parse error: {feed.bozo_exception}")

    items = []
    matched_count = 0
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

        link = (entry.get("link") or "").strip()
        summary = clean_html(entry.get("summary") or entry.get("description") or "")[:450].strip()
        title = derive_title(entry.get("title") or "", summary)

        if not link or not title:
            continue

        matched_count += 1
        if link in seen_urls:
            continue

        seen_urls.add(link)
        items.append({
            "source_id":   src.get("id", src.get("name")),
            "source_name": src.get("name"),
            "title":       title,
            "summary":     summary,
            "url":         link,
            "published":   dt.isoformat(),
        })
    return items, matched_count


def select_sources_for_slot(sources: list, buffer: dict, slot: int, total_slots: int) -> list:
    """Pick sources assigned to this TDMA slot plus any overdue catch-up sources."""
    source_updates = buffer.get("source_updates", {})
    catchup_cutoff = NOW - timedelta(hours=CATCHUP_HOURS)
    selected = []

    for idx, src in enumerate(sources):
        src_id = src.get("id", src.get("name"))
        is_slot_owner = (idx % total_slots) == slot
        cached_meta = source_updates.get(src_id, {})
        last_polled = parse_iso_dt(cached_meta.get("last_polled") or src.get("last_polled") or "")
        is_overdue = (last_polled is None) or (last_polled < catchup_cutoff)

        if is_slot_owner or is_overdue:
            selected.append(src)

    return selected


def stage_ingest(sources_to_poll: list, buffer_seen_urls: dict | None = None) -> tuple[list, dict]:
    print("\n╔══ Stage 1: Ingest Sources ══╗")
    cutoff = NOW - timedelta(hours=ARTICLE_WINDOW_HRS)
    seen_urls = set(buffer_seen_urls.keys()) if buffer_seen_urls else set()
    articles = []
    source_updates = {}

    for src in sources_to_poll:
        url = src.get("url", "")
        src_id = src.get("id", src.get("name"))
        if not url:
            continue
        try:
            is_telegram = "t.me/s/" in url or "telegram.me/s/" in url
            resp = requests.get(url, timeout=15, headers={
                "User-Agent": "Mozilla/5.0 (compatible; StrategicWatch/2.2; +https://github.com)"
            })
            resp.raise_for_status()

            if is_telegram:
                new_items, active_count = parse_telegram_source(src, resp.text, cutoff, seen_urls)
            else:
                new_items, active_count = parse_rss_source(src, resp.content, cutoff, seen_urls)

            articles.extend(new_items)
            update_rec = {
                "status":        "OK",
                "article_count": active_count,
                "last_polled":   NOW.isoformat(),
            }
            src.update(update_rec)
            source_updates[src_id] = update_rec
            print(f"  ✓ {src['name']}: {len(new_items)} new ({active_count} in 48h)")

        except Exception as exc:
            update_rec = {
                "status":        "ERROR",
                "article_count": 0,
                "last_polled":   NOW.isoformat(),
            }
            src.update(update_rec)
            source_updates[src_id] = update_rec
            print(f"  ✗ {src['name']}: {str(exc)[:100]}")

    print(f"  ─ {len(articles)} new unique articles from {len(sources_to_poll)} sources")
    return articles, source_updates


# ===========================================================================
# Map-Reduce Distillation (removes the 45/55 article cap cleanly)
# ===========================================================================

def _raw_to_digest(art: dict) -> dict:
    return {
        "title":        art.get("title", ""),
        "region":       "Global",
        "threat_level": "MODERATE",
        "summary":      art.get("summary", "")[:260] or art.get("title", ""),
        "url":          art.get("url", ""),
        "source_name":  art.get("source_name", ""),
        "published":    art.get("published", NOW.isoformat()),
    }


def distill_articles(articles: list, google_client, groq_key: str, dry_run: bool) -> list:
    """
    Distill ALL deduplicated articles in paced chunks so zero sources are dropped
    while keeping downstream audit and synthesis prompts compact.
    """
    if not articles:
        return []

    if dry_run:
        return [_raw_to_digest(a) for a in articles]

    print(f"\n╔══ TDMA Map-Distill ({len(articles)} articles in chunks of {CHUNK_SIZE}) ══╗")
    distilled = []
    chunks = [articles[i:i + CHUNK_SIZE] for i in range(0, len(articles), CHUNK_SIZE)]

    for idx, chunk in enumerate(chunks):
        if idx > 0:
            print(f"  ⏳ Pacing {CHUNK_SLEEP_SECONDS}s before chunk {idx + 1}/{len(chunks)}…")
            time.sleep(CHUNK_SLEEP_SECONDS)

        prompt = (
            "You are a geopolitical intelligence triage analyst. Distill ALL significant "
            "news items and verified OSINT updates from this batch into compact structured briefs. "
            "Merge duplicates inside the batch, ignore pure fluff/ads, and preserve exact source URLs.\n\n"
            'Return JSON: {"items": [{"title": "...", "region": "...", '
            '"threat_level": "CRITICAL|HIGH|ELEVATED|MODERATE|LOW", '
            '"summary": "1-2 concise factual sentences", "url": "https://...", '
            '"source_name": "...", "published": "ISO timestamp"}]}\n\n'
            f"ARTICLES BATCH ({idx + 1}/{len(chunks)}):\n"
            f"{json.dumps(chunk, separators=(',', ':'), ensure_ascii=False)}"
        )

        try:
            result = call_ai(prompt, google_client, groq_key)
            batch_items = result.get("items") or []
            if not batch_items:
                raise ValueError("Empty distillation response")

            for item in batch_items:
                url = (item.get("url") or "").strip()
                if not url:
                    continue
                distilled.append({
                    "title":        item.get("title", "Untitled"),
                    "region":       item.get("region", "Global"),
                    "threat_level": item.get("threat_level", "MODERATE"),
                    "summary":      item.get("summary", ""),
                    "url":          url,
                    "source_name":  item.get("source_name", ""),
                    "published":    item.get("published") or NOW.isoformat(),
                })
            print(f"  ✓ Chunk {idx + 1}/{len(chunks)}: {len(chunk)} raw → {len(batch_items)} distilled")
        except Exception as exc:
            print(f"  ⚠ Chunk {idx + 1} distill failed ({str(exc)[:80]}); keeping compact raw items")
            distilled.extend(_raw_to_digest(a) for a in chunk)

    return distilled


# ===========================================================================
# TDMA Buffer & Multi-Day Archive Management
# ===========================================================================

def load_buffer(path: Path) -> dict:
    buf = load_json(path, {})
    if not isinstance(buf, dict):
        buf = {}
    return {
        "cycle_started_at": buf.get("cycle_started_at") or NOW.isoformat(),
        "seen_urls":        buf.get("seen_urls") or {},
        "digests":          buf.get("digests") or [],
        "event_archive":    buf.get("event_archive") or [],
        "source_updates":   buf.get("source_updates") or {},
    }


def prune_buffer(buf: dict) -> dict:
    digest_cutoff = NOW - timedelta(hours=ARTICLE_WINDOW_HRS)
    archive_cutoff = NOW - timedelta(days=ARCHIVE_WINDOW_DAYS)

    seen_pruned = {}
    for url, ts in (buf.get("seen_urls") or {}).items():
        dt = parse_iso_dt(ts)
        if dt is None or dt >= digest_cutoff:
            seen_pruned[url] = ts

    digests_by_url = {}
    for item in (buf.get("digests") or []):
        url = (item.get("url") or "").strip()
        if not url:
            continue
        dt = parse_iso_dt(item.get("published") or "")
        if dt is not None and dt < digest_cutoff:
            continue
        digests_by_url[url] = item

    ordered_digests = sorted(
        digests_by_url.values(),
        key=lambda d: parse_iso_dt(d.get("published") or "") or NOW,
        reverse=True,
    )

    archive_by_key = {}
    for item in (buf.get("event_archive") or []):
        dt = parse_iso_dt(item.get("date") or "")
        if dt is not None and dt < archive_cutoff:
            continue
        key = f"{(item.get('date') or '')[:10]}::{item.get('title', '')[:80]}"
        archive_by_key[key] = item

    ordered_archive = sorted(
        archive_by_key.values(),
        key=lambda e: e.get("date") or "",
        reverse=True,
    )

    buf["seen_urls"]     = seen_pruned
    buf["digests"]       = ordered_digests
    buf["event_archive"] = ordered_archive
    return buf


def seed_archive_from_history(buf: dict, history: list) -> dict:
    """Merge persisted history.json snapshots into the multi-day audit archive."""
    existing = buf.get("event_archive") or []
    for snap in history or []:
        ts = snap.get("timestamp") or ""
        date_str = ts[:10]
        for evt in snap.get("top_events") or []:
            existing.append({
                "date":    date_str,
                "title":   evt.get("title", ""),
                "region":  evt.get("region", "Global"),
                "summary": (evt.get("synthesis") or "")[:240],
                "urls":    (evt.get("source_urls") or [])[:2],
            })
    buf["event_archive"] = existing
    return prune_buffer(buf)


def apply_source_updates(sources: list, source_updates: dict):
    for src in sources:
        src_id = src.get("id", src.get("name"))
        if src_id in source_updates:
            src.update(source_updates[src_id])


# ===========================================================================
# Stage 2 — Audit Expired Forecasts (Multi-Day Evidence Window)
# ===========================================================================

def _build_audit_evidence(pending_expired: list, intel_items: list, event_archive: list) -> list:
    """
    Combine 48h intel items with relevant multi-day archive entries covering
    [min(created_at), max(evaluation_date)] so 1-week and 1-month forecasts
    are not falsely failed when confirming events age out of the 48h feed.
    """
    if not event_archive:
        return []

    created_dates = [parse_iso_dt(f.get("created_at") or "") for f in pending_expired]
    created_dates = [d for d in created_dates if d is not None]
    min_date = (min(created_dates) - timedelta(days=1)).date() if created_dates else (NOW - timedelta(days=30)).date()
    max_date = NOW.date()

    relevant = []
    for item in event_archive:
        dt = parse_iso_dt(item.get("date") or "")
        if dt is None:
            continue
        if min_date <= dt.date() <= max_date:
            relevant.append(item)
    return relevant[:120]


def stage_audit(forecasts: list, intel_items: list, event_archive: list,
                google_client, groq_key: str, dry_run: bool) -> list:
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

    article_digest = json.dumps(intel_items, separators=(",", ":"), ensure_ascii=False)
    archive_evidence = _build_audit_evidence(pending_expired, intel_items, event_archive)
    archive_json = json.dumps(archive_evidence, separators=(",", ":"), ensure_ascii=False)

    prompt = (
        "You are a strict geopolitical intelligence auditor. Compare each expired forecast "
        "against BOTH the recent 48h intelligence items AND the multi-day historical archive below "
        "(so multi-day 1-week/1-month events that occurred earlier in the forecast window are properly credited). "
        "Set actual_outcome=1 if the prediction occurred within its [created_at, evaluation_date] window, "
        "0 if it did not. Provide a concise 2-3 sentence post_mortem citing evidence.\n\n"
        'Return JSON: {"evaluations": [{"forecast_id": "...", "actual_outcome": 0, "post_mortem": "..."}]}\n\n'
        f"EXPIRED FORECASTS:\n{json.dumps(pending_expired, indent=2)}\n\n"
        f"RECENT 48H DISTILLED INTELLIGENCE ({len(intel_items)} items):\n{article_digest}\n\n"
        f"MULTI-DAY HISTORICAL EVENT ARCHIVE ({len(archive_evidence)} items):\n{archive_json}"
    )

    try:
        result = call_ai(prompt, google_client, groq_key)
        eval_map = {e["forecast_id"]: e for e in result.get("evaluations", [])}

        for fc in forecasts:
            fid = fc.get("forecast_id")
            if fid in eval_map:
                outcome              = int(eval_map[fid].get("actual_outcome", 0))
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
# Stage 3 — Recalibrate Rules (Unrestricted count + Qualitative Rules)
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


def compute_horizon_metrics(forecasts: list) -> dict:
    by_horizon = {}
    for h in HORIZONS:
        ev = [
            f for f in forecasts
            if f.get("status") == "EVALUATED"
            and f.get("brier_score") is not None
            and (f.get("horizon") or "1-week") == h
        ]
        if not ev:
            by_horizon[h] = {"evaluated": 0, "accuracy_pct": None, "mean_brier": None}
            continue
        correct = sum(
            1 for f in ev
            if (f["confidence_score"] >= 0.5 and f["actual_outcome"] == 1)
            or (f["confidence_score"] <  0.5 and f["actual_outcome"] == 0)
        )
        by_horizon[h] = {
            "evaluated":    len(ev),
            "accuracy_pct": round(100 * correct / len(ev), 1),
            "mean_brier":   round(sum(f["brier_score"] for f in ev) / len(ev), 4),
        }
    return by_horizon


def stage_recalibrate(evaluated: list, calibration: dict, forecasts: list,
                      google_client, groq_key: str, dry_run: bool) -> dict:
    print("\n╔══ Stage 3: Recalibrate ══╗")

    all_eval = [f for f in forecasts
                if f.get("status") == "EVALUATED" and f.get("brier_score") is not None]
    horizon_metrics = compute_horizon_metrics(forecasts)
    calibration["horizon_metrics"] = horizon_metrics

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
              f"brier={calibration['rolling_brier_score']}, by_horizon={horizon_metrics}")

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
        "Update this living set of geopolitical forecasting calibration rules based on new post-mortem lessons.\n"
        "RULE AUTHORING GUIDELINES:\n"
        "  1. There is NO fixed 5-8 count cap — add new distinct lessons, refine existing rules, "
        "merge true duplicates, and mark obsolete rules with \"active\": false rather than deleting history.\n"
        "  2. Do NOT write rigid numeric confidence caps (such as '<=0.05', '<=0.15', or '>=0.92'). "
        "Hard caps force trivial inaction bets or artificial under-confidence.\n"
        "  3. Instead, write crisp qualitative & evidence-selection rules (e.g., require an explicit calendar/operational trigger "
        "for 24h forecasts, align time horizons to real institutional cadence, and account for public affairs lag).\n\n"
        'Return JSON: {"rules": [{"rule_id": "R-001", "category": "...", "rule": "...", "learned_from": "...", "active": true}]}\n\n'
        f"HORIZON PERFORMANCE:\n{json.dumps(horizon_metrics, indent=2)}\n\n"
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
        "by_horizon":           calibration.get("horizon_metrics") or compute_horizon_metrics(forecasts),
    }


def stage_synthesize(intel_items: list, calibration: dict, forecasts: list,
                     google_client, groq_key: str, dry_run: bool) -> tuple:
    print("\n╔══ Stage 4: Synthesize & Forecast ══╗")

    feed = load_json(FEED_PATH, {})
    feed["active_forecasts"] = [f for f in forecasts if f.get("status") == "PENDING"]
    feed["last_updated"]     = NOW.isoformat()
    _rebuild_metrics(feed, calibration, forecasts)

    if dry_run:
        print("  [DRY RUN] Skipping synthesis — preserving existing top_events.")
        return feed, forecasts

    if not intel_items:
        print("  ⚠ No intelligence items — skipping synthesis.")
        return feed, forecasts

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
            'Each forecast must include a "horizon" field ("1-day", "1-week", or "1-month") and '
            '"target_countries" (array of ISO-3166 alpha-3 codes, e.g. ["UKR","RUS"]).\n'
            "1-day: tactical/imminent military, diplomatic, or scheduled events (+24h).\n"
            "1-week: operational moves, parliamentary votes, planned summits, or supply shifts (+7d).\n"
            "1-month: strategic posture changes, treaties, election outcomes, or major doctrine shifts (+30d)."
        )
    else:
        forecast_instruction = (
            f"No new forecasts needed this run — all horizons have at least {TARGET_PER_HORIZON} pending forecasts. "
            "Return new_forecasts as an empty array []."
        )

    today_str = NOW.strftime("%Y-%m-%d")
    active_rules = [r for r in calibration.get("rules", []) if r.get("active", True)]

    prompt = (
        f"You are a senior defense and geopolitical intelligence analyst. Today is {today_str}.\n\n"
        "ACTIVE CALIBRATION RULES (apply to avoid past analytical biases):\n"
        f"{json.dumps(active_rules, indent=2)}\n\n"
        "====================================================================\n"
        "PART A — TOP EVENTS  (confirmed events from the last 48 hours)\n"
        "====================================================================\n"
        "Summarise the 10 most strategically significant events that have ALREADY OCCURRED "
        "in the past 48 hours according to the distilled intelligence items below. "
        "These are FACTS, not predictions.\n"
        "Schema per entry:\n"
        '  {"rank": 1, "title": "...", "region": "...", '
        '"countries": ["ISO_A3"], '
        '"threat_level": "CRITICAL|HIGH|ELEVATED|MODERATE|LOW", '
        '"synthesis": "3-5 sentence factual brief of confirmed events", '
        '"source_urls": ["https://..."]}\n'
        "Rules:\n"
        "  - Cluster duplicate stories covering the same event into one entry. Include exactly 10.\n"
        "  - Use specific regional labels (e.g. 'West Africa', 'Middle East / South Asia') and populate "
        "'countries' with 1-5 ISO-3166 alpha-3 codes (e.g. ['PAK','SAU','YEM']) for accurate world-map plotting.\n"
        "  - Always copy exact source URLs from the provided items.\n\n"
        "====================================================================\n"
        "PART B — FORECASTS  (events that have NOT YET occurred)\n"
        "====================================================================\n"
        f"{forecast_instruction}\n\n"
        "Schema per forecast entry:\n"
        '  {"horizon": "1-day|1-week|1-month", "target_region": "...", '
        '"target_countries": ["ISO_A3"], '
        '"prediction": "...", "rationale": "...", '
        '"metric": "...", "confidence_score": 0.62}\n\n'
        "FORECAST HARD RULES — violating any rule makes the forecast INVALID:\n"
        f"  1. TODAY is {today_str}. The 'prediction' field MUST describe an event that "
        f"has NOT yet occurred as of {today_str}. Use future tense only.\n"
        "  2. Do NOT restate, paraphrase, or reframe any headline already reported "
        "in the items below. If an item confirms it happened, it is NOT a forecast.\n"
        "  3. Do NOT use past tense ('has', 'occurred', 'happened', 'confirmed', 'was') "
        "in the 'prediction' field.\n"
        "  4. Ground each forecast in TRENDS and MOMENTUM visible in the items — "
        "reason about what comes NEXT, not what just happened.\n"
        "  5. 'rationale' (2–3 sentences): state 'Given [observed trend X], [Y outcome] "
        "is expected because [causal mechanism Z].'\n"
        "  6. 'metric': a binary, independently verifiable pass/fail criterion "
        "checkable on the evaluation_date (e.g. 'Reuters or AP will confirm X by YYYY-MM-DD').\n"
        "  7. Confidence: calibrate honestly in [0.50, 0.85] based on real trigger strength (>0.80 only if scheduled/near-certain).\n"
        "  8. Every 'prediction' MUST be an affirmative forecast of an event occurring — "
        "NEVER write negative/inaction forecasts ('will not happen', 'will fail to', 'no strikes will occur').\n\n"
        "Return JSON with exactly two top-level keys: top_events (array of 10) "
        "and new_forecasts (array).\n\n"
        f"DISTILLED INTELLIGENCE ({len(intel_items)} items across all sources, last 48h as of {today_str}):\n"
        f"{json.dumps(intel_items, separators=(',', ':'), ensure_ascii=False)}"
    )

    try:
        result = call_ai(prompt, google_client, groq_key)

        raw_events = result.get("top_events") or result.get("top_occurrences") or []
        top_10 = []
        for idx, evt in enumerate(raw_events[:10], 1):
            raw_urls = evt.get("source_urls") or evt.get("sources") or []
            clean_urls = [
                u["url"] if isinstance(u, dict) and "url" in u else str(u)
                for u in raw_urls if u
            ]
            top_10.append({
                "rank":         evt.get("rank", idx),
                "title":        evt.get("title", "Untitled Event"),
                "region":       evt.get("region", "Global"),
                "countries":    _clean_iso_codes(evt.get("countries")),
                "threat_level": evt.get("threat_level", "MODERATE"),
                "synthesis":    evt.get("synthesis") or evt.get("summary") or "",
                "source_urls":  clean_urls,
            })

        feed["top_events"] = top_10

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
                "target_countries": _clean_iso_codes(nf.get("target_countries")),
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

        feed["active_forecasts"] = [f for f in forecasts if f.get("status") == "PENDING"]
        _rebuild_metrics(feed, calibration, forecasts)

        print(f"  → {len(top_10)} events synthesized, {new_count} new forecasts appended")

    except Exception as exc:
        print(f"  ✗ Synthesis AI error: {exc}")

    return feed, forecasts


def update_history(history: list, feed: dict) -> list:
    """Prepend current top_events snapshot to rolling 7-day history.json."""
    top_events = feed.get("top_events") or []
    ts = feed.get("last_updated") or NOW.isoformat()
    if not top_events:
        return history

    # Avoid duplicate snapshot for exact same timestamp
    cleaned = [h for h in (history or []) if h.get("timestamp") != ts]
    cleaned.insert(0, {
        "timestamp":  ts,
        "top_events": top_events,
    })
    return cleaned[:MAX_HISTORY_SNAPSHOTS]


# ===========================================================================
# Main
# ===========================================================================

def should_synthesize_auto(feed: dict, slot: int, explicit_slot: bool) -> tuple[bool, str]:
    """
    Determine whether an --mode auto TDMA run should synthesize & publish.
    Uses elapsed time since feed['last_updated'] so GitHub Actions cron jitter
    (skipping an exact 00/06/12/18 UTC hour) never stalls updates past ~6 hours.
    """
    if explicit_slot:
        return (slot == 0), f"explicit --slot {slot}"
    last_dt = parse_iso_dt((feed or {}).get("last_updated") or "")
    if last_dt is None:
        return True, "no previous synthesis timestamp"
    elapsed = NOW - last_dt
    hours = elapsed.total_seconds() / 3600.0
    if elapsed >= timedelta(hours=5, minutes=45):
        return True, f"{hours:.1f}h elapsed since last synthesis"
    if slot == 0 and elapsed >= timedelta(hours=4):
        return True, f"slot 0 boundary ({hours:.1f}h elapsed)"
    return False, f"slice only ({hours:.1f}h elapsed since last synthesis)"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="Ingestion only; skip all AI calls")
    parser.add_argument("--mode", choices=["auto", "slice", "full"], default="full",
                        help="auto = TDMA hourly slot / >=6h synthesize; slice = ingest+distill only; full = all sources + synthesize")
    parser.add_argument("--slot", type=int, default=None,
                        help=f"Override TDMA slot index (0..{TOTAL_SLOTS - 1})")
    parser.add_argument("--buffer", type=Path, default=DEFAULT_BUFFER,
                        help="Path to TDMA rolling buffer JSON")
    args = parser.parse_args()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key   = os.environ.get("GROQ_API_KEY",   "").strip()
    dry_run    = args.dry_run or (not gemini_key and not groq_key)

    sources     = load_json(SOURCES_PATH, [])
    forecasts   = load_json(FORECASTS_PATH, [])
    history     = load_json(HISTORY_PATH, [])
    current_feed = load_json(FEED_PATH, {})
    calibration = load_json(CALIBRATION_PATH, {
        "rules": [], "rolling_brier_score": 0.25,
        "accuracy_percentage": 75.0, "total_evaluated": 0
    })
    calibration["rules"] = _normalize_rules(calibration.get("rules", []))

    slot = args.slot if args.slot is not None else (NOW.hour % TOTAL_SLOTS)
    reason = ""
    if args.mode == "auto":
        do_synth, reason = should_synthesize_auto(current_feed, slot, args.slot is not None)
        effective_action = "synthesize" if do_synth else "slice"
    elif args.mode == "slice":
        effective_action = "slice"
    else:
        effective_action = "full"

    print("═" * 60)
    print(f"  ⏱  Mode: {args.mode} → {effective_action.upper()} (TDMA slot {slot}/{TOTAL_SLOTS - 1}{', ' + reason if reason else ''})")
    if dry_run:
        print("  ⚠  DRY RUN — no AI keys set; ingestion only")
    else:
        active = []
        if gemini_key: active.append(f"Google ({', '.join(GOOGLE_MODELS[:2])}…)")
        if groq_key:   active.append(f"Groq ({', '.join(GROQ_MODELS)})")
        print(f"  🔑 AI chain: {' → '.join(active)}")
    print("═" * 60)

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

    buffer = seed_archive_from_history(load_buffer(args.buffer), history)

    if effective_action == "full":
        sources_to_poll = sources
        new_articles, source_updates = stage_ingest(sources_to_poll, buffer.get("seen_urls"))
    else:
        sources_to_poll = select_sources_for_slot(sources, buffer, slot, TOTAL_SLOTS)
        print(f"  📡 TDMA slot {slot}: polling {len(sources_to_poll)}/{len(sources)} sources")
        new_articles, source_updates = stage_ingest(sources_to_poll, buffer.get("seen_urls"))

    for art in new_articles:
        buffer["seen_urls"][art["url"]] = art.get("published") or NOW.isoformat()
    buffer["source_updates"].update(source_updates)

    deduped_articles, dedup_dropped = deduplicate_near_duplicates(new_articles, buffer.get("digests", []))
    if dedup_dropped:
        print(f"  ♻ Filtered {dedup_dropped} near-duplicate cross-posts before AI distillation")

    new_digests = distill_articles(deduped_articles, google_client, groq_key, dry_run)
    buffer["digests"].extend(new_digests)
    buffer = prune_buffer(buffer)

    if effective_action == "slice":
        save_json(args.buffer, buffer)
        print("\n" + "═" * 60)
        print(f"  ✅ TDMA Slice {slot} complete — {NOW.isoformat()}")
        print(f"     New articles ingested : {len(new_articles)} ({dedup_dropped} near-dupes skipped)")
        print(f"     New distilled items   : {len(new_digests)}")
        print(f"     Rolling 48h buffer    : {len(buffer['digests'])} digests")
        print("═" * 60)
        return

    apply_source_updates(sources, buffer["source_updates"])
    save_json(SOURCES_PATH, sources)

    intel_items = buffer["digests"]
    evaluated = stage_audit(forecasts, intel_items, buffer.get("event_archive", []),
                            google_client, groq_key, dry_run)

    calibration = stage_recalibrate(evaluated, calibration, forecasts, google_client, groq_key, dry_run)
    save_json(CALIBRATION_PATH, calibration)

    feed, forecasts = stage_synthesize(intel_items, calibration, forecasts, google_client, groq_key, dry_run)
    save_json(FEED_PATH, feed)
    save_json(FORECASTS_PATH, forecasts)

    if not dry_run:
        history = update_history(history, feed)
        save_json(HISTORY_PATH, history)
        buffer = seed_archive_from_history(buffer, history)

    buffer["source_updates"] = {}
    buffer["cycle_started_at"] = NOW.isoformat()
    save_json(args.buffer, prune_buffer(buffer))

    pending_all = [f for f in forecasts if f.get("status") == "PENDING"]
    eval_all    = [f for f in forecasts if f.get("status") == "EVALUATED"]

    print("\n" + "═" * 60)
    print(f"  ✅ Done ({effective_action}) — {NOW.isoformat()}")
    print(f"     New articles this run : {len(new_articles)} ({dedup_dropped} near-dupes skipped)")
    print(f"     Total 48h intel items : {len(intel_items)}")
    print(f"     Multi-day archive     : {len(buffer['event_archive'])} entries")
    print(f"     Forecasts audited     : {len(evaluated)}")
    print(f"     Total PENDING         : {len(pending_all)}")
    print(f"     Total EVALUATED       : {len(eval_all)}")
    print("═" * 60)


if __name__ == "__main__":
    main()
