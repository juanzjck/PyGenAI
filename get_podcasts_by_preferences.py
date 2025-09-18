# -*- coding: utf-8 -*-
"""
get_podcasts_by_preferences.py  (Python 2.7.18)

Query the iTunes Search API for podcasts related to an array of preference keywords.
Aggregates, ranks by simple relevance, and outputs BOTH a CSV and a JSON file.

Usage:
  python2 get_podcasts_by_preferences.py \
    --prefs "ai, tecnología, historia" \
    --country us \
    --limit 30

Optional:
  --out results/pods.csv         # CSV path; JSON will follow base as results/pods.json unless --json-out given
  --json-out results/custom.json # Explicit JSON path
"""

from __future__ import print_function, unicode_literals

import sys
import os
import csv
import json
import time
import argparse
import locale
import itertools
import datetime

import urllib
import urllib2

# ---------- Unicode helpers ----------

PREFERRED_ENCODING = locale.getpreferredencoding(False) or "utf-8"

def to_unicode(s, enc="utf-8"):
    if isinstance(s, unicode):
        return s
    if isinstance(s, bytes):
        try:
            return s.decode(enc)
        except Exception:
            for e in (PREFERRED_ENCODING, "latin-1"):
                try:
                    return s.decode(e)
                except Exception:
                    pass
            return s.decode(enc, "ignore")
    return unicode(s)

def split_prefs(prefs_csv):
    if prefs_csv is None:
        return []
    u = to_unicode(prefs_csv, "utf-8")
    parts = [to_unicode(p.strip()) for p in u.split(u",")]
    return [p for p in parts if p]

# ---------- API call ----------

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"

def itunes_search(term, country="us", lang="en_us", limit=25, media="podcast",
                  max_retries=3, sleep_secs=0.2, timeout=15):
    params = {
        "term": to_unicode(term),
        "country": country,
        "lang": lang,
        "media": media,
        "limit": int(limit),
    }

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
            data = json.loads(raw.decode("utf-8"))
            results = data.get("results", [])
            time.sleep(sleep_secs)
            return results
        except Exception as e:
            if attempt >= max_retries:
                sys.stderr.write("ERROR: iTunes search failed for term '{}': {}\n".format(
                    to_unicode(term).encode("utf-8"), to_unicode(repr(e)).encode("utf-8")))
                return []
            time.sleep(0.5 * attempt)

# ---------- Scoring & aggregation ----------

def norm_text(x):
    return to_unicode(x).lower()

def listify(val):
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        return list(val)
    return [val]

def compute_relevance_score(item, keywords_norm):
    title = norm_text(item.get("collectionName") or item.get("trackName") or u"")
    author = norm_text(item.get("artistName") or u"")
    primary_genre = norm_text(item.get("primaryGenreName") or u"")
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
        for g in genres_norm:
            if kw in g:
                score += 1.0
                break
    try:
        tc = int(item.get("trackCount") or 0)
    except Exception:
        tc = 0
    score += min(tc, 200) * 0.002
    return score

def aggregate_results(all_results, keywords):
    keywords_norm = [norm_text(k) for k in keywords]
    by_id = {}

    for res in itertools.chain.from_iterable(all_results):
        pid = res.get("collectionId") or res.get("trackId")
        if pid is None:
            continue
        existing = by_id.get(pid)
        if existing is None:
            by_id[pid] = res
        else:
            has_feed_existing = "feedUrl" in existing
            has_feed_new = "feedUrl" in res
            if has_feed_new and not has_feed_existing:
                by_id[pid] = res
            elif len(res.keys()) > len(existing.keys()):
                by_id[pid] = res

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

# ---------- Output helpers ----------

CSV_HEADERS = [
    "rank","score","title","author","primaryGenre","genres","country",
    "trackCount","releaseDate","explicitness","feedUrl","itunesUrl",
    "artworkUrl","collectionId","rawLanguage"
]

def ensure_parent_dir(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent)

def write_csv(rows, out_path):
    ensure_parent_dir(out_path)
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

def write_json(rows, out_path):
    ensure_parent_dir(out_path)
    payload = []
    for idx, r in enumerate(rows, 1):
        item = dict(r)
        item["rank"] = idx
        payload.append(item)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(out_path, "wb") as f:
        f.write(data.encode("utf-8"))

def derive_paths(csv_out_arg, json_out_arg):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    default_csv = "podcasts_{}.csv".format(timestamp)
    default_json = "podcasts_{}.json".format(timestamp)

    if csv_out_arg and csv_out_arg != "podcasts.csv":
        csv_path = csv_out_arg
        if json_out_arg:
            json_path = json_out_arg
        else:
            base, _ = os.path.splitext(csv_path)
            json_path = base + ".json"
        return csv_path, json_path

    if not csv_out_arg or csv_out_arg == "podcasts.csv":
        csv_path = default_csv
    else:
        csv_path = csv_out_arg

    if json_out_arg:
        json_path = json_out_arg
    else:
        base, _ = os.path.splitext(csv_path)
        json_path = base + ".json"

    return csv_path, json_path

# ---------- CLI ----------

def build_arg_parser():
    p = argparse.ArgumentParser(description="Search iTunes for podcasts by preferences and export CSV + JSON (Py2.7).")
    p.add_argument("--prefs", required=True,
                   help="Comma-separated list of preference keywords (UTF-8).")
    p.add_argument("--country", default="us")
    p.add_argument("--lang", default="en_us")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--max-retries", type=int, default=3)
    p.add_argument("--sleep", type=float, default=0.2)
    p.add_argument("--timeout", type=int, default=15)
    p.add_argument("--out", default="podcasts.csv")
    p.add_argument("--json-out", default=None)
    return p

def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    prefs = split_prefs(args.prefs)
    if not prefs:
        sys.stderr.write("No preferences provided.\n")
        sys.exit(1)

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

    rows = aggregate_results(all_results, prefs)
    csv_path, json_path = derive_paths(args.out, args.json_out)

    write_csv(rows, csv_path)
    write_json(rows, json_path)

    summary = u"✓ Wrote {} podcasts to CSV: {} and JSON: {}".format(
        len(rows), to_unicode(csv_path), to_unicode(json_path))
    print(summary.encode("utf-8"))

if __name__ == "__main__":
    main()
