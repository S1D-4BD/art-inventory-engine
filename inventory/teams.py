import time
import requests


TEAMS_TIMEOUT_SECONDS = 15
TEAMS_TRIES = 3


def money(value):
    return f"${value:,.0f}" if value is not None else "?"


def dimensions(row):
    # format the dimensions of a work based on its height and width, return "size unknown" if invalid
    try:
        return f"{float(row['size_height']):g} x {float(row['size_width']):g} cm"
    except (TypeError, ValueError, KeyError):
        return "size unknown"


def pct(value):
    # format a value as a percentage, return "n/a" if None
    return "n/a" if value is None else f"{value * 100:.0f}"


def teams_card(lot, work, inventory_row, match):
    # create an adaptive card for Teams displaying the match between a sold lot and an inventory work
    uplift = lot["hammer_usd"] / lot["high_estimate_usd"] - 1
    if lot["hammer_is_estimated"]:
        hammer_label = "Hammer (estimated)"
    else:
        hammer_label = "Hammer"

    sold = [
        {"type": "TextBlock", "text": "SOLD", "weight": "Bolder", "color": "Attention", "size": "Small"},
        {"type": "TextBlock", "text": f"{lot['artist_name']}, {lot['title']}", "weight": "Bolder", "wrap": True},
        {"type": "TextBlock", "text": f"{lot['auction_house_name']}, {str(lot['auction_date'])[:10]}",
         "wrap": True, "isSubtle": True, "spacing": "None"},
        {"type": "FactSet", "facts": [
            {"title": hammer_label, "value": money(lot["hammer_usd"])},
            {"title": "High estimate", "value": money(lot["high_estimate_usd"])},
            {"title": "Above estimate", "value": f"+{uplift * 100:.0f}%"},
            {"title": "Medium", "value": lot.get("medium") or "?"},
            {"title": "Size", "value": dimensions(lot)},
        ]},
    ]

    ours = [
        {"type": "TextBlock", "text": "IN OUR INVENTORY", "weight": "Bolder", "color": "Good", "size": "Small"},
        {"type": "TextBlock", "text": f"{inventory_row['inv_id']}: {work['title']}", "weight": "Bolder", "wrap": True},
        {"type": "TextBlock", "text": inventory_row.get("gallery_status") or "Available", "isSubtle": True,
         "spacing": "None"},
        {"type": "FactSet", "facts": [
            {"title": "Medium", "value": work.get("medium") or "?"},
            {"title": "Size", "value": dimensions(work)},
        ]},
    ]

    if lot.get("image_url"):
        sold.insert(1, {"type": "Image", "url": lot["image_url"], "size": "Large"})
    if work.get("image_url"):
        ours.insert(1, {"type": "Image", "url": work["image_url"], "size": "Large"})

    body = [
        {"type": "TextBlock", "text": f"Match {match['score']:.0f}/100: {lot['artist_name']}", "size": "Large",
         "weight": "Bolder", "wrap": True},
        {"type": "TextBlock", "text": f"Image {pct(match['image'])} | Medium {pct(match['medium'])} | "
                                      f"Size {pct(match['size'])}", "isSubtle": True, "spacing": "None"},
        {"type": "ColumnSet", "columns": [{"type": "Column", "width": "stretch", "items": sold},
                                          {"type": "Column", "width": "stretch", "items": ours}]},
    ]

    actions = []
    if lot.get("link"):
        actions = [{"type": "Action.OpenUrl", "title": "View the sold lot", "url": lot["link"]}]

    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard","version": "1.4", "msteams": {"width": "Full"}, "body": body, "actions": actions}
    return {"type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def post_to_teams(webhook_url, payload):
    # post the payload to the Teams webhook URL, retrying on network errors and server errors
    why = ""
    for attempt in range(1, TEAMS_TRIES + 1):
        try:
            response = requests.post(webhook_url, json=payload, timeout=TEAMS_TIMEOUT_SECONDS)
        except requests.RequestException as error:
            why = f"network error: {error}"
        else:
            if 200 <= response.status_code < 300:
                return True, ""
            why = f"HTTP {response.status_code}: {response.text[:200]}"
            if response.status_code != 429 and response.status_code < 500:
                return False, why
        if attempt < TEAMS_TRIES:
            time.sleep(2 ** attempt)
    return False, why
