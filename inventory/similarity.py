import json
import math

import numpy as np

## tools to calculate similarity between lots and works based on image, medium, and size using cosine
WEIGHTS = {"image": 0.60, "medium": 0.20, "size": 0.20}
IMAGE_FLOOR = 0.45
IMAGE_CEILING = 0.85
SIZE_ZERO_RATIO = 4.0


def parse_vector(text):
    # parse a JSON-encoded vector into a numpy array, return None if invalid
    if not text:
        return None
    try:
        return np.array(json.loads(text), dtype=float)
    except (ValueError, TypeError):
        return None


def image_score(a, b):
    # calculate the image similarity score between two vectors using cosine similarity
    if a is None or b is None or a.shape != b.shape:
        return None

    cosine = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))

    note = (cosine - IMAGE_FLOOR) / (IMAGE_CEILING - IMAGE_FLOOR)
    note = max(0.0, min(1.0, note))
    return note, cosine


def as_set(value):
    # convert a value into a set of lowercase strings, handling None, lists, and single values
    if value is None:
        return set()
    if isinstance(value, (list, tuple)):
        return {str(v).strip().lower() for v in value if v}
    if str(value).strip():
        return {str(value).strip().lower()}
    return set()


def medium_score(lot, work):
    # calculate the medium similarity score between a lot and a work based on detailed and family levels
    lot_detailed, work_detailed = as_set(lot.get("medium_lower_level")), as_set(work.get("medium_lower_level"))
    lot_family, work_family = as_set(lot.get("medium_higher_level")), as_set(work.get("medium_higher_level"))

    if not (lot_detailed or lot_family) or not (work_detailed or work_family):
        return None
    if lot_detailed & work_detailed:
        return 1.0
    if lot_family & work_family:
        return 0.6
    return 0.0


def surface(row):
    # calculate the surface area of a work based on its height and width
    try:
        height, width = float(row.get("size_height")), float(row.get("size_width"))
    except (TypeError, ValueError):
        return None
    if height > 0 and width > 0:
        return height * width
    return None


def size_score(lot, work):
    # calculate the size similarity score between a lot and a work based on their surface areas
    a, b = surface(lot), surface(work)
    if not a or not b:
        return None
    return max(0.0, 1 - abs(math.log(a / b)) / math.log(SIZE_ZERO_RATIO))


def similarity(lot, work):
    # calculate the overall similarity score between a lot and a work based on image, medium, and size
    image = image_score(parse_vector(lot.get("embedding")), parse_vector(work.get("embedding")))
    parts = {
        "image": image[0] if image else None,
        "medium": medium_score(lot, work),
        "size": size_score(lot, work),
    }
    available = {name: value for name, value in parts.items() if value is not None}
    if "image" not in available:
        return None

    total_weight = sum(WEIGHTS[name] for name in available)
    weighted_sum = sum(WEIGHTS[name] * value for name, value in available.items())
    score = 100 * weighted_sum / total_weight
    return {"score": round(score, 1), "image": parts["image"], "medium": parts["medium"], "size": parts["size"],
            "cosine": image[1]}
