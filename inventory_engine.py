#!/usr/bin/env python3
import argparse
import csv
import os
import sys
from datetime import date, datetime, timedelta, timezone

from inventory.db import connect, fetch
from inventory.similarity import similarity
from inventory.state import alert_key, load_state, save_state
from inventory.teams import money, post_to_teams, teams_card

DEFAULT_DAYS = 14
DEFAULT_THRESHOLD = 0.50
DEFAULT_MIN_PRICE_USD = 10_000
DEFAULT_MIN_SCORE = 75

DEFAULT_BUYER_PREMIUM = 0.25
BUYER_PREMIUM_TIERS = {} 

EXCLUDED_HOUSES = ["Opera Gallery"]

### SQL QUERIES AND COLUMNS ###
ARTWORK_COLUMNS = """
    d.id AS artwork_id, d.title, d.execution_year, d.medium, d.medium_lower_level, d.medium_higher_level,
    d.size_height, d.size_width, d.image_url, d.image_embeddings_768::text AS embedding,
    a.artist_id, a.artist_name
"""

INVENTORY_SQL = f"""
SELECT {ARTWORK_COLUMNS}
FROM artwork_detail d
JOIN artists a ON a.artist_id = d.artist_id
WHERE d.id = ANY(%(ids)s)
"""

LOTS_SQL = f"""
SELECT t.transaction_id, t.auction_date, t.auction_house_name, t.auction_name, t.auction_lot_number, t.link,
       t.currency, t.high_estimate, t.hammer_price, t.low_estimate_usd, t.high_estimate_usd, t.hammer_price_usd,
       t.premium_price, t.premium_price_usd,
       {ARTWORK_COLUMNS}
FROM transactions t
JOIN artwork_detail d ON d.id = t.artwork_id
JOIN artists a ON a.artist_id = d.artist_id
WHERE a.artist_id = ANY(%(artist_ids)s)
  AND t.status = 'past'
  AND NOT (COALESCE(t.auction_house_name, '') = ANY(%(excluded_houses)s))
  AND t.auction_date::date BETWEEN %(since)s AND %(until)s
  AND COALESCE(t.bought_in::text, 'false') NOT IN ('true', '1', 'yes', 'True')
  AND NOT (d.id = ANY(%(inventory_ids)s))
  AND t.high_estimate_usd > 0
  AND COALESCE(t.hammer_price_usd, t.premium_price_usd) >= t.high_estimate_usd * (1 + %(threshold)s)
  AND COALESCE(t.hammer_price_usd, t.premium_price_usd) >= %(min_price)s
ORDER BY t.auction_date DESC
"""
################################################################################
def hammer_from_premium(premium_price, tiers):
    # calculate hammer price from premium and buyer premium tiers
    start, fees = 0.0, 0.0
    for ceiling, rate in tiers:
        tier_fees = (ceiling - start) * rate
        if premium_price <= ceiling + fees + tier_fees:
            return (premium_price - fees + start * rate) / (1 + rate)
        fees += tier_fees
        start = ceiling
    return None

def estimate_hammer_usd(lot, fixed_rate):
    # estimate hammer price, it either exists, not exists or can be estimated with price
    if lot["hammer_price_usd"] is not None:
        return float(lot["hammer_price_usd"]), False
    if lot["premium_price_usd"] is None:
        return None, True
    premium_usd = float(lot["premium_price_usd"])
    tiers = BUYER_PREMIUM_TIERS.get((lot["auction_house_name"], lot["currency"]))
    premium_local = float(lot["premium_price"]) if lot["premium_price"] else None
    if tiers and premium_local:
        hammer_local = hammer_from_premium(premium_local, tiers)
        if hammer_local is not None:
            return premium_usd * hammer_local / premium_local, True
    return premium_usd / (1 + fixed_rate), True

USABLE_CONFIDENCE = {"confirmed_match", "duplicate_record", "team_validated", "ok"}
LEGACY_CONFIDENCE = {
    "confirmed": "confirmed_match",
    "duplicate": "duplicate_record",
    "to_review": "manual_review_required",
    "to_choose": "selection_required",
    "not_found": "match_not_found",
    "validated": "team_validated",
}

def read_inventory_map(path):
    used = {}
    skipped = []
    for row in csv.DictReader(open(path, encoding="utf-8-sig")):
        artwork_id = (row.get("artwork_id") or "").strip()
        confidence = (row.get("confidence") or "").strip().lower()
        confidence = LEGACY_CONFIDENCE.get(confidence, confidence)
        if artwork_id and (confidence in USABLE_CONFIDENCE or not confidence):
            used[artwork_id] = row
        else:
            skipped.append(f"{row['inv_id']} ({confidence or 'no artwork_id'})")
    return used, skipped

def report_line(lot, work, inventory_row, match):
    if match:
        score = match["score"]
        image = round(match["image"], 3)
        cosine = round(match["cosine"], 3)
        medium = match["medium"]
        size = round(match["size"], 3) if match["size"] else match["size"]
    else:
        score, image, cosine, medium, size = "", None, None, None, None
    return {"transaction_id": lot["transaction_id"], "auction_date": str(lot["auction_date"])[:10],
            "artist": lot["artist_name"], "lot_title": lot["title"], "house": lot["auction_house_name"],
            "hammer_usd": round(lot["hammer_usd"]), "hammer_estimated": bool(lot["hammer_is_estimated"]),
            "high_estimate_usd": round(lot["high_estimate_usd"]),
            "inv_id": inventory_row["inv_id"], "inventory_title": work["title"],
            "score": score, "image": image, "cosine": cosine, "medium": medium, "size": size,
            "lot_link": lot.get("link") or ""}

def main():

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inventory", default="data/inventory_map.csv", help="inventory mapping CSV")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="look at the sales of the last N days")
    parser.add_argument("--since", help="start date YYYY-MM-DD (instead of --days; for tests on past sales)")
    parser.add_argument("--until", help="end date YYYY-MM-DD (default: today)")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                        help="0.5 = hammer at least 50%% above the high estimate")
    parser.add_argument("--min-price", type=float, default=DEFAULT_MIN_PRICE_USD, help="minimum hammer in USD")
    parser.add_argument("--buyer-premium", type=float, default=DEFAULT_BUYER_PREMIUM,
                        help="0.25 = when the hammer is missing, estimate it as premium price / 1.25")
    parser.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE, help="alert above this score (0-100)")
    parser.add_argument("--dry-run", action="store_true", help="show the matches, send nothing")
    parser.add_argument("--report", help="write every scored pair to this CSV (to calibrate the thresholds)")
    parser.add_argument("--state", help="JSON file (local or s3://) of the alerts already sent")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--teams-webhook", default=os.environ.get("TEAMS_WEBHOOK_URL"))
    args = parser.parse_args()

    if not args.database_url:
        parser.error("set DATABASE_URL (or --database-url)")
    if not args.dry_run and not args.teams_webhook:
        parser.error("set TEAMS_WEBHOOK_URL (or use --dry-run)")

    until = date.fromisoformat(args.until) if args.until else date.today()
    since = date.fromisoformat(args.since) if args.since else until - timedelta(days=args.days)

    inventory_map, skipped = read_inventory_map(args.inventory)
    message = f"Inventory: {len(inventory_map)} works used"
    if skipped:
        message += f", {len(skipped)} skipped: {', '.join(skipped)}"
    print(message)

    with connect(args.database_url) as connection:
        works = {}
        for work in fetch(connection, INVENTORY_SQL, {"ids": list(inventory_map)}):
            works[work["artwork_id"]] = work

        missing = [inventory_map[artwork_id]["inv_id"] for artwork_id in inventory_map if artwork_id not in works]
        if missing:
            print("  not found in the database:", ", ".join(missing))

        artist_ids = sorted({work["artist_id"] for work in works.values()})
        candidates = fetch(connection, LOTS_SQL, {"artist_ids": artist_ids, "since": since, "until": until,
                                                  "threshold": args.threshold, "min_price": args.min_price,
                                                  "excluded_houses": EXCLUDED_HOUSES,
                                                  "inventory_ids": list(works)})

    lots = []
    for lot in candidates:
        hammer_usd, estimated = estimate_hammer_usd(lot, args.buyer_premium)
        if hammer_usd is None:
            continue
        lot["hammer_usd"], lot["hammer_is_estimated"] = hammer_usd, estimated
        if hammer_usd >= float(lot["high_estimate_usd"]) * (1 + args.threshold) and hammer_usd >= args.min_price:
            lots.append(lot)
    estimated = sum(1 for lot in lots if lot["hammer_is_estimated"])
    print(f"Sales {since} -> {until}: {len(lots)} lot(s) by inventory artists at least "
          f"+{args.threshold * 100:.0f}% above the high estimate and >= {money(args.min_price)} "
          f"({estimated} with a hammer estimated from the premium price, buyer's premium {args.buyer_premium:.0%})")

    state = load_state(args.state)
    report = []
    alerts = []
    for lot in lots:
        for work in works.values():
            if work["artist_id"] != lot["artist_id"]:
                continue
            match = similarity(lot, work)
            inventory_row = inventory_map[work["artwork_id"]]
            report.append(report_line(lot, work, inventory_row, match))
            if match and match["score"] >= args.min_score:
                alerts.append((lot, work, inventory_row, match))

    report.sort(key=lambda line: -(line["score"] or 0))
    for line in report[:15]:
        is_alert = line["score"] != "" and line["score"] >= args.min_score
        flag = "ALERT" if is_alert else "     "
        print(f"  {flag} {line['score']!s:>5}  {line['artist']}: {line['lot_title'][:40]} "
              f"({line['house']}, {money(line['hammer_usd'])})  ~  {line['inv_id']} {line['inventory_title'][:35]}")

    if args.report:
        with open(args.report, "w", newline="", encoding="utf-8") as f:
            columns = list(report[0]) if report else ["transaction_id"]
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            writer.writerows(report)
        print(f"Report: {len(report)} scored pair(s) -> {args.report}")

    new_alerts = [alert for alert in alerts if alert_key(alert[0], alert[2]) not in state["sent"]]
    print(f"Alerts: {len(alerts)} above {args.min_score:g}, {len(new_alerts)} new")
    if args.dry_run:
        return 0

    failures = 0
    for lot, work, inventory_row, match in new_alerts:
        sent, why = post_to_teams(args.teams_webhook, teams_card(lot, work, inventory_row, match))
        if sent:
            state["sent"][alert_key(lot, inventory_row)] = datetime.now(timezone.utc).isoformat()
        else:
            failures += 1
            print(f"  Teams error for {inventory_row['inv_id']}: {why}", file=sys.stderr)
    save_state(args.state, state)
    print(f"Sent: {len(new_alerts) - failures}, failed: {failures} (failed alerts are retried on the next run)")
    return 1 if failures else 0

if __name__ == "__main__":
    sys.exit(main())
