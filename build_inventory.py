#!/usr/bin/env python3
import argparse
import csv
import os
import re
import sys
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from inventory.db import connect, fetch

################################################################################################
COLUMNS = ["inv_id", "artist", "inventory_title", "gallery_status", "artwork_id", "confidence",
           "db_title", "db_year", "db_medium", "db_size", "image_url", "candidates", "note"]

KEEP_CONFIDENCE = {"team_validated", "ok"}
LEGACY_CONFIDENCE = {
    "confirmed": "confirmed_match",
    "duplicate": "duplicate_record",
    "to_review": "manual_review_required",
    "to_choose": "selection_required",
    "not_found": "match_not_found",
    "validated": "team_validated",
}

MIN_SCORE = 0.55
SURE_TITLE = 0.80
SAME_SIZE = 0.02
CLEAR_GAP = 0.15
MAX_CANDIDATES = 4
GALLERY_PHOTO = "operagallery"

ARTISTS_SQL = "SELECT artist_id, artist_name FROM artists"
WORKS_SQL = """
SELECT d.id AS artwork_id, d.artist_id, d.title, d.execution_year, d.medium, d.size_height, d.size_width, d.image_url
FROM artwork_detail d
WHERE d.artist_id = ANY(%(artist_ids)s) AND NOT COALESCE(d.is_deleted, false)
"""
################################################################################################
def plain(text):
    # normalize the text by removing accents, converting to lowercase, and keeping only letters and digits
    text = str(text or "")
    text_without_accents = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    lower = text_without_accents.lower()
    only_letters_and_digits = re.sub(r"[^a-z0-9]+", " ", lower)
    return only_letters_and_digits.strip()

SYNONYMS = {"untited": "untitled"}

def title_key(text):
    # generate a normalized key for a title by applying plain normalization and replacing synonyms
    key = plain(text)
    for word, replacement in SYNONYMS.items():
        key = re.sub(rf"\b{word}\b", replacement, key)
    return re.sub(r"\s+", " ", key).strip()

def split_title_year(name):
    # split a title into the main title and a list of years extracted from the title
    name = str(name).strip()
    match = re.match(r"^(.*?),?\s*(?:ca\.?\s*)?(\d{4})(?:\s*[--]\s*(\d{2,4}))?\s*$", name)
    if not match:
        return name, []

    title = match.group(1).strip(" ,")
    start = int(match.group(2))
    end = match.group(3)
    if not end:
        return title, [start]

    if len(end) < 4:
        end_year = int(str(start)[:4 - len(end)] + end)
    else:
        end_year = int(end)
    return title, list(range(start, end_year + 1))

def year_of(value):
    # extract the first 4-digit year from a string, return None if not found
    match = re.search(r"\d{4}", str(value or ""))
    if match:
        return int(match.group(0))
    return None

def find_artists(name, artists):
    # find artists whose normalized names match the given name, either exactly or by containing all words
    target = plain(name)

    exact = [artist for artist in artists if plain(artist["artist_name"]) == target]
    if exact:
        return exact

    words = set(target.split())
    return [artist for artist in artists if words and words <= set(plain(artist["artist_name"]).split())]

def title_similarity(a, b):
    # calculate a similarity score between two titles based on normalized keys and substring presence
    a, b = title_key(a), title_key(b)
    similarity = SequenceMatcher(None, a, b).ratio()
    if a and b and (a in b or b in a):
        similarity = max(similarity, 0.85)
    return similarity

def is_gallery(work):
    # check if the work has an image URL containing the gallery photo marker
    return GALLERY_PHOTO in str(work.get("image_url") or "")

def candidate_score(title, years, work):
    # calculate a candidate score for a work based on title similarity, year match, and gallery photo presence
    similarity = title_similarity(title, work["title"])
    year_points = 1.0 if year_of(work["execution_year"]) in years else 0.0
    gallery_points = 1.0 if GALLERY_PHOTO in str(work.get("image_url") or "") else 0.0
    score = 0.7 * similarity + 0.2 * year_points + 0.1 * gallery_points
    return score, similarity

def close_size(a, b):
    # check if two size values are close to each other within the SAME_SIZE threshold
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return a > 0 and b > 0 and abs(a - b) / max(a, b) <= SAME_SIZE

def same_work(work1, work2):
    # determine if two works are the same based on title similarity and size closeness
    return (title_similarity(work1["title"], work2["title"]) >= 0.85
            and close_size(work1["size_height"], work2["size_height"])
            and close_size(work1["size_width"], work2["size_width"]))

COMMON_WORDS = {"untitled", "with", "from", "the", "and"}

def important_words(title):
    # extract the important words from a title, ignoring common words and short words
    return {word for word in title_key(title).split() if len(word) >= 4 and word not in COMMON_WORDS}

def shares_a_word(a, b):
    # check if two titles share at least one important word
    return bool(important_words(a) & important_words(b))

def narrow(title, works):
    # narrow down the list of works to the most relevant candidates based on title matching and gallery photo presence
    key = title_key(title)

    exact = [work for work in works if title_key(work["title"]) == key]
    if exact:
        exact_gallery = [work for work in exact if is_gallery(work)]
        if exact_gallery:
            return exact_gallery, "exact title, Opera Gallery photo"
        if len(exact) <= MAX_CANDIDATES:
            return exact, "exact title"

    containing = []
    for work in works:
        work_key = title_key(work["title"])
        one_contains_the_other = key in work_key or work_key in key
        if is_gallery(work) and key and work_key and one_contains_the_other:
            containing.append(work)
    if containing:
        return containing, "close title, Opera Gallery photo"

    related = [work for work in works if is_gallery(work) and shares_a_word(title, work["title"])]
    if related:
        return related, "shared word, Opera Gallery photo"

    if exact:
        return exact, "exact title"
    return works, None

def size_text(work):
    # format the size of a work as "height x width cm", return empty string if size is missing
    if work.get("size_height") and work.get("size_width"):
        return f"{work['size_height']} x {work['size_width']} cm"
    return ""

def describe(work):
    # create a description of a work including its ID, title, year, medium, and size
    return f"{work['artwork_id']} ({work['title']}, {work['execution_year']}, {work['medium']}, {size_text(work)})"

def match_one(item, artists, works_by_artist, taken=frozenset()):
    # attempt to match a single inventory item to the best candidate work from the database
    title, years = split_title_year(item["title"])
    row = {"inv_id": item["inv_id"], "artist": item["artist"], "inventory_title": item["title"],
           "gallery_status": item["status"]}

    found_artists = find_artists(item["artist"], artists)
    if not found_artists:
        return {**row, "confidence": "match_not_found", "note": "artist absent from the database"}

    works = []
    for artist in found_artists:
        for work in works_by_artist.get(artist["artist_id"], []):
            if work["artwork_id"] not in taken:
                works.append(work)

    same_year = [work for work in works if year_of(work["execution_year"]) in years]
    if same_year:
        works = same_year

    works, step = narrow(title, works)

    scored = []
    for work in works:
        score, similarity = candidate_score(title, years, work)
        scored.append((score, similarity, work))
    scored.sort(key=lambda entry: -entry[0])

    if not scored or scored[0][0] < MIN_SCORE:
        return {**row, "confidence": "match_not_found", "note": f"no close artwork among {len(works)} artist records"}

    best_score, best_title_similarity, best = scored[0]
    scored = [(score, work) for score, _, work in scored]

    distinct = [scored[0]]
    duplicates = []
    for score, work in scored[1:]:
        if same_work(work, best):
            duplicates.append(work)
        else:
            distinct.append((score, work))
    second_score = distinct[1][0] if len(distinct) > 1 else 0.0

    chosen = {**row, "artwork_id": best["artwork_id"], "db_title": best["title"], "db_year": best["execution_year"],
              "db_medium": best["medium"], "db_size": size_text(best), "image_url": best.get("image_url") or ""}
    chosen["note"] = f"stage: {step}" if step else ""

    if step == "shared word, Opera Gallery photo" and len(distinct) == 1:
        return {**chosen, "confidence": "manual_review_required",
                "note": f"only Opera Gallery candidate, but the title differs ({best_title_similarity:.0%} similarity)"}

    clearly_ahead = best_score - second_score >= CLEAR_GAP or len(distinct) == 1
    if clearly_ahead:
        if best_title_similarity < SURE_TITLE:
            return {**chosen, "confidence": "manual_review_required",
                    "note": f"only close candidate, but the title differs ({best_title_similarity:.0%} similarity)"}
        if duplicates:
            return {**chosen, "confidence": "duplicate_record",
                    "candidates": " | ".join(describe(work) for work in [best] + duplicates),
                    "note": "same artwork recorded multiple times; the first record is kept"}
        return {**chosen, "confidence": "confirmed_match", "note": f"{chosen['note']} ; score {best_score:.2f}"}

    close = [work for score, work in distinct if score >= best_score - CLEAR_GAP]
    if len(close) > MAX_CANDIDATES:
        return {**row, "confidence": "match_not_found",
                "note": f"{len(close)} equivalent artworks (for example {best['title']}); medium or size is required"}
    return {**row, "confidence": "selection_required", "candidates": " | ".join(describe(work) for work in close),
                "note": f"{len(close)} close artworks (score {best_score:.2f}); choose the artwork_id"}

def read_inventory(path):
    # read the inventory from a CSV or Excel file and return a list of items with normalized fields
    if str(path).lower().endswith(".csv"):
        rows = list(csv.reader(open(path, encoding="utf-8-sig")))
    else:
        from openpyxl import load_workbook
        sheet = load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]

    items = []
    for row in rows[1:]:
        if not row or not row[0]:
            continue
        status = str(row[3]).strip() if len(row) > 3 and row[3] else ""
        items.append({"inv_id": str(row[0]).strip(),
                      "artist": str(row[1] or "").strip(),
                      "title": str(row[2] or "").strip(),
                      "status": status})
    return items

def read_existing(path):
    # read the existing inventory mapping from a CSV file and return a dictionary keyed by inventory ID
    if not Path(path).exists():
        return {}
    return {row["inv_id"]: row for row in csv.DictReader(open(path, encoding="utf-8-sig"))}



def main():

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inventory", default="data/IA_Inventory.xlsx", help="inventory (.xlsx or .csv)")
    parser.add_argument("--output", default="data/inventory_map.csv", help="output file (validated choices are preserved)")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args()
    if not args.database_url:
        parser.error("set DATABASE_URL (or --database-url)")

    items = read_inventory(args.inventory)
    existing = read_existing(args.output)

    with connect(args.database_url) as connection:
        artists = fetch(connection, ARTISTS_SQL)

        artist_ids = set()
        for item in items:
            for artist in find_artists(item["artist"], artists):
                artist_ids.add(artist["artist_id"])

        works_by_artist = {}
        for work in fetch(connection, WORKS_SQL, {"artist_ids": sorted(artist_ids)}):
            works_by_artist.setdefault(work["artist_id"], []).append(work)

    results = {}
    taken = set()
    for item in items:
        previous = existing.get(item["inv_id"])
        previous_confidence = (previous.get("confidence") or "").strip().lower() if previous else ""
        previous_confidence = LEGACY_CONFIDENCE.get(previous_confidence, previous_confidence)

        if previous_confidence in KEEP_CONFIDENCE:
            results[item["inv_id"]] = {column: previous.get(column, "") for column in COLUMNS}
        else:
            results[item["inv_id"]] = match_one(item, artists, works_by_artist)

        confidence = (results[item["inv_id"]].get("confidence") or "").strip().lower()
        if confidence in ("confirmed_match", "duplicate_record") or confidence in KEEP_CONFIDENCE:
            taken.add(results[item["inv_id"]].get("artwork_id"))

    for item in items:
        if results[item["inv_id"]]["confidence"] in ("selection_required", "match_not_found"):
            results[item["inv_id"]] = match_one(item, artists, works_by_artist, frozenset(taken))

    rows = [results[item["inv_id"]] for item in items]

    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    counts = {}
    for row in rows:
        counts[row["confidence"]] = counts.get(row["confidence"], 0) + 1
    summary = ", ".join(f"{number} {confidence}" for confidence, number in counts.items())
    print(f"{len(rows)} inventory works -> {args.output} | {summary}")
    for row in rows:
        print(f"  {row['inv_id']:<9} {row['confidence']:<12} {row['inventory_title'][:45]:<46} -> {row.get('db_title') or ''}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
