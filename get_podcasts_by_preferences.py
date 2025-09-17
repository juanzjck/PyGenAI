# -*- coding: utf-8 -*-
"""
get_podcasts_by_preferences.py  (Python 2.7.18)

Query the iTunes Search API for podcasts related to an array of preference keywords.
Aggregates, ranks by simple relevance, and outputs a CSV.

Usage:
  python2 get_podcasts_by_preferences.py \
    --prefs "ai, tecnología, historia" \
    --country us \
    --limit 30 \
    --out podcasts.csv
"""

from __future__ import print_function, unicode_literals
import datetime
import sys
import os
import csv
import json
import time
import argparse
import locale
import itertools

# Py2 stdlib HTTP
import urllib
import urllib2

# ---------- Unicode helpers (avoid the common UnicodeDecodeError in Py2) ----------

PREFERRED_ENCODING = locale.getpreferredencoding(False) or "utf-8"

def to_unicode(s, enc="utf-8"):
    """Best-effort convert str/bytes to unicode in Py2, leave unicode as-is."""
    if isinstance(s, unicode):
        return s
    if isinstance(s, bytes):
        try:
            return s.decode(enc)
        except Exception:
            # Last resort: try preferred locale, then latin-1
            for e in (PREFERRED_ENCODING, "latin-1"):
                try:
                    return s.decode(e)
                except Exception:
                    pass
            # give up
            return s.decode(enc, "ignore")
    # other types: cast to unicode
    return unicode(s)

def split_prefs(prefs_csv):
    """Split a comma-separated string of preferences into a clean unicode list."""
    if prefs_csv is None:
        return []
    u = to_unicode(prefs_csv, "utf-8")
    parts = [to_unicode(p.strip()) for p in u.split(u",")]
    # Drop empties
    return [p for p in parts if p]

# ---------- API call ----------

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"

def itunes_search(term, country="us", lang="en_us", limit=25, media="podcast",
                  max_retries=3, sleep_secs=0.2, timeout=15):
    """
    Call iTunes Search API for a single term.
    Returns a list of result dicts (possibly empty).
    """
    params = {
        "term": to_unicode(term),
        "country": country,
        "lang": lang,
        "media": media,
        "limit": int(limit),
        # We could add "entity": "podcast" explicitly, but media=podcast suffices.
    }

    # Build URL with proper UTF-8 percent-encoding
    # Note: In Py2, urllib.urlencode expects bytes; encode unicode to utf-8.
    enc_params = {}
    for k, v in params.items():
        if isinstance(v, unicode):
            enc_params[k] = v.encode("utf-8")
        else:
            enc_params[k] = v

    url = ITUNES_SEARCH_URL + "?" + urllib.urlencode(enc_params)

    attempt = 0
    while True:
        attempt += 1
        try:
            req = urllib2.Request(url)
            resp = urllib2.urlopen(req, timeout=timeout)
            raw = resp.read()
            # iTunes returns JSON as UTF-8
            data = json.loads(raw.decode("utf-8"))
            results = data.get("results", [])
            # be polite
            time.sleep(sleep_secs)
            return results
        except Exception as e:
            if attempt >= max_retries:
                sys.stderr.write("ERROR: iTunes search failed for term '{}': {}\n".format(
                    to_unicode(term).encode("utf-8"), to_unicode(repr(e)).encode("utf-8")))
                return []
            time.sleep(0.5 * attempt)  # simple backoff

# ---------- Scoring & aggregation ----------

def norm_text(x):
    """Lowercased unicode text for naive matching."""
    return to_unicode(x).lower()

def listify(val):
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        return list(val)
    return [val]

def compute_relevance_score(item, keywords_norm):
    """
    Simple heuristic:
      - Title match weight: 2 per keyword match
      - Author/artist match weight: 1.5 per match
      - Genre match weight: 1 per match
    """
    title = norm_text(item.get("collectionName") or item.get("trackName") or u"")
    author = norm_text(item.get("artistName") or u"")
    primary_genre = norm_text(item.get("primaryGenreName") or u"")
    # genres array can appear as 'genres' or via 'genreIds' (ids not helpful for text)
    genres = listify(item.get("genres") or [])
    genres_norm = [norm_text(g) for g in genres if isinstance(g, (unicode, str))]

    score = 0.0
    for kw in keywords_norm:
        if not kw:
            continue
        if kw in title:
            score += 2.0
        if kw in author:
            score += 1.5
        if kw in primary_genre:
            score += 1.0
        # any match within the 'genres' list
        for g in genres_norm:
            if kw in g:
                score += 1.0
                break
    # small tie-breaker based on trackCount (if available)
    # Note: For podcasts, 'trackCount' often represents number of episodes indexed.
    try:
        tc = int(item.get("trackCount") or 0)
    except Exception:
        tc = 0
    score += min(tc, 200) * 0.002  # capped contribution
    return score

def aggregate_results(all_results, keywords):
    """
    Deduplicate by collectionId (podcast show), compute a relevance score using all keywords.
    Return a list of dicts ready to write to CSV.
    """
    keywords_norm = [norm_text(k) for k in keywords]
    by_id = {}

    for res in itertools.chain.from_iterable(all_results):
        # Prefer collectionId (podcast), fall back to trackId if absent
        pid = res.get("collectionId") or res.get("trackId")
        if pid is None:
            # ignore wonky entries
            continue

        # Keep the "best" copy by simple heuristic (more fields present)
        existing = by_id.get(pid)
        if existing is None:
            by_id[pid] = res
        else:
            # prefer the one with feedUrl or more keys
            has_feed_existing = "feedUrl" in existing
            has_feed_new = "feedUrl" in res
            if has_feed_new and not has_feed_existing:
                by_id[pid] = res
            elif len(res.keys()) > len(existing.keys()):
                by_id[pid] = res

    # Build rows and score
    rows = []
    for pid, item in by_id.items():
        score = compute_relevance_score(item, keywords_norm)
        rows.append({
            "score": score,
            "collectionId": item.get("collectionId") or item.get("trackId"),
            "title": item.get("collectionName") or item.get("trackName") or "",
            "author": item.get("artistName") or "",
            "primaryGenre": item.get("primaryGenreName") or "",
            "genres": u" | ".join([to_unicode(g) for g in listify(item.get("genres") or [])]),
            "country": item.get("country") or "",
            "itunesUrl": item.get("collectionViewUrl") or item.get("trackViewUrl") or "",
            "feedUrl": item.get("feedUrl") or "",
            "trackCount": item.get("trackCount") or "",
            "releaseDate": item.get("releaseDate") or "",
            "explicitness": item.get("collectionExplicitness") or item.get("trackExplicitness") or "",
            "artworkUrl": item.get("artworkUrl600") or item.get("artworkUrl100") or "",
            "rawLanguage": item.get("language") or "",
        })

    rows.sort(key=lambda r: (-r["score"], -(int(r.get("trackCount") or 0))))
    return rows

# ---------- CSV output ----------

CSV_HEADERS = [
    "rank",
    "score",
    "title",
    "author",
    "primaryGenre",
    "genres",
    "country",
    "trackCount",
    "releaseDate",
    "explicitness",
    "feedUrl",
    "itunesUrl",
    "artworkUrl",
    "collectionId",
    "rawLanguage"
]

def write_csv(rows, out_path):
    # Ensure parent directory exists
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent)

    # In Py2, csv requires bytes; we will encode UTF-8 on write.
    with open(out_path, "wb") as f:
        writer = csv.writer(f)
        writer.writerow([h.encode("utf-8") for h in CSV_HEADERS])
        for idx, r in enumerate(rows, 1):
            row = [
                idx,
                r.get("score", 0),
                to_unicode(r.get("title", "")).encode("utf-8"),
                to_unicode(r.get("author", "")).encode("utf-8"),
                to_unicode(r.get("primaryGenre", "")).encode("utf-8"),
                to_unicode(r.get("genres", "")).encode("utf-8"),
                to_unicode(r.get("country", "")).encode("utf-8"),
                unicode(r.get("trackCount", "")).encode("utf-8"),
                to_unicode(r.get("releaseDate", "")).encode("utf-8"),
                to_unicode(r.get("explicitness", "")).encode("utf-8"),
                to_unicode(r.get("feedUrl", "")).encode("utf-8"),
                to_unicode(r.get("itunesUrl", "")).encode("utf-8"),
                to_unicode(r.get("artworkUrl", "")).encode("utf-8"),
                unicode(r.get("collectionId", "")).encode("utf-8"),
                to_unicode(r.get("rawLanguage", "")).encode("utf-8"),
            ]
            writer.writerow(row)

# ---------- CLI ----------

def build_arg_parser():
    p = argparse.ArgumentParser(description="Search iTunes for podcasts by preferences and export CSV (Py2.7).")
    p.add_argument("--prefs", required=True,
                   help="Comma-separated list of preference keywords (UTF-8). Example: 'ai, tecnología, historia'")
    p.add_argument("--country", default="us", help="iTunes storefront country code (default: us)")
    p.add_argument("--lang", default="en_us", help="Result language hint (default: en_us)")
    p.add_argument("--limit", type=int, default=25, help="Max results per preference (default: 25)")
    p.add_argument("--max-retries", type=int, default=3, help="Max HTTP retries per request (default: 3)")
    p.add_argument("--sleep", type=float, default=0.2, help="Seconds to sleep between API calls (default: 0.2)")
    p.add_argument("--timeout", type=int, default=15, help="HTTP timeout seconds (default: 15)")
    p.add_argument("--out", default="podcasts.csv", help="Output CSV path (default: podcasts.csv)")
    return p

def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    # Parse preferences safely as unicode
    prefs = split_prefs(args.prefs)
    if not prefs:
        sys.stderr.write("No preferences provided.\n")
        sys.exit(1)

    # Collect results for each preference
    all_results = []
    for pref in prefs:
        results = itunes_search(
            term=pref,
            country=to_unicode(args.country),
            lang=to_unicode(args.lang),
            limit=args.limit,
            media="podcast",
            max_retries=args.max_retries,
            sleep_secs=args.sleep,
            timeout=args.timeout
        )
        all_results.append(results)

    # Aggregate, score, sort
    rows = aggregate_results(all_results, prefs)

    # Generate unique filename if not provided
    if args.out == "podcasts.csv":
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        out_file = "podcasts_{}.csv".format(timestamp)
    else:
        out_file = args.out

    # Write CSV
    write_csv(rows, out_file)

    summary = u"✓ Wrote {} podcasts to {}".format(len(rows), to_unicode(out_file))
    print(summary.encode("utf-8"))

if __name__ == "__main__":
    main()
