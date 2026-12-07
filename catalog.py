# filename: catalog.py
# Purpose: Dish catalog search — hard safety filters + scoring over vibe_food.db.
# Allergens and sensory triggers are filtered HERE (deterministically), never left
# to the LLM; the LLM only picks among pre-filtered candidates.

from __future__ import annotations

import json
import os
import random
import re
import sqlite3

DB_FILE = "vibe_food.db"

# Profile allergy slugs (from the UI) -> dish allergen tags in the DB
ALLERGEN_MAP = {
    "gluten": {"gluten"},
    "dairy": {"dairy"},
    "egg": {"egg"},
    "soy": {"soy"},
    "nuts": {"peanut", "tree_nut"},
    "seafood": {"fish", "shellfish"},
    "sesame": {"sesame"},
}

# Profile food-trigger slugs that exclude dishes carrying the same trigger tag
EXCLUDING_TRIGGERS = {"texture_slimey", "texture_gristly", "texture_mushy",
                      "bone_in", "skin_on", "visual_eyes", "trypophobia",
                      "smell_pungent", "texture_mixed", "sauce_heavy",
                      "hidden_ingredients", "raw_or_undercooked",
                      "pro_inflammatory"}

# Assumed always on hand — these never block "only what I can cook right now" mode
PANTRY_STAPLES = {"oil", "cooking oil", "olive oil", "vegetable oil", "sesame oil",
                  "salt", "pepper", "sugar", "soy sauce", "vinegar", "rice vinegar",
                  "garlic", "ginger", "scallion", "green onion", "flour", "cornstarch",
                  "water", "butter"}

_cache = {"mtime": None, "dishes": []}


def available() -> bool:
    return os.path.exists(DB_FILE)


def load_dishes() -> list[dict]:
    if not available():
        return []
    mtime = os.path.getmtime(DB_FILE)
    if _cache["mtime"] == mtime:
        return _cache["dishes"]
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    dishes = []
    for row in conn.execute("SELECT * FROM dishes"):
        d = dict(row)
        for field in ("textures", "triggers", "allergens", "main_ingredients", "keywords"):
            try:
                d[field] = json.loads(d.get(field) or "[]")
            except json.JSONDecodeError:
                d[field] = []
        dishes.append(d)
    conn.close()
    _cache.update(mtime=mtime, dishes=dishes)
    return dishes


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z一-鿿]+", (text or "").lower()) if len(t) > 2 or re.match(r"[一-鿿]", t)}


def _matches_fridge(ingredient: str, fridge_names: set) -> bool:
    return any(ingredient in fn or fn in ingredient for fn in fridge_names)


def search(craving: str, allergens: list, food_triggers: list,
           fridge_items: list = None, avoid_dishes: list = None, limit: int = 10,
           fridge_only: bool = False) -> list[dict]:
    """Return top candidate dishes. Hard-filters safety constraints, then scores.
    With fridge_only, dishes needing ingredients not in the fridge (staples aside) are dropped."""
    dishes = load_dishes()
    if not dishes:
        return []

    blocked_allergens = set()
    for a in allergens or []:
        blocked_allergens |= ALLERGEN_MAP.get(a.lower(), {a.lower()})
    triggers = {t.lower() for t in (food_triggers or [])}
    excluded_triggers = triggers & EXCLUDING_TRIGGERS

    fridge = fridge_items or []
    fridge_names = {i["name"].lower() for i in fridge}
    expiring = {i["name"].lower() for i in fridge if i.get("expiry_status") in ("soon",)}
    avoid = {d.lower() for d in (avoid_dishes or [])}
    craving_tokens = _tokens(craving)

    scored = []
    for d in dishes:
        # --- hard filters (safety & sensory) ---
        if blocked_allergens & set(a.lower() for a in d["allergens"]):
            continue
        if excluded_triggers & set(t.lower() for t in d["triggers"]):
            continue
        if "no_spicy" in triggers and d.get("spicy"):
            continue
        if "low_effort_only" in triggers and d.get("effort") == "high":
            continue
        if fridge_only:
            if not fridge_names:
                continue
            if any(not _matches_fridge(i, fridge_names) and i not in PANTRY_STAPLES
                   for i in d["main_ingredients"]):
                continue

        # --- scoring ---
        score = 0.0
        dish_text = _tokens(d["name"]) | _tokens(d.get("name_cn", "")) | _tokens(d.get("description", ""))
        dish_words = dish_text | {k.lower() for k in d["keywords"]} | {t.lower() for t in d["textures"]}
        score += 2.0 * len(craving_tokens & dish_words)

        if "need_crunch" in triggers and {"crunchy", "crispy"} & {t.lower() for t in d["textures"]}:
            score += 2.0

        for ing in d["main_ingredients"]:
            if _matches_fridge(ing, fridge_names):
                score += 1.5
                if _matches_fridge(ing, expiring):
                    score += 2.0

        if d["name"].lower() in avoid:
            score -= 6.0  # eaten/suggested recently — strong variety penalty

        if "low_effort_only" not in triggers and d.get("effort") == "low":
            score += 0.3  # gentle default bias toward low-effort cooking

        score += random.uniform(0, 0.6)  # small jitter so results vary day to day
        scored.append((score, d))

    scored.sort(key=lambda s: s[0], reverse=True)
    return [d for _, d in scored[:limit]]


def candidate_summary(dishes: list[dict]) -> list[dict]:
    """Compact view of candidates for the LLM prompt."""
    return [
        {
            "name": d["name"],
            "name_cn": d.get("name_cn", ""),
            "description": d.get("description", ""),
            "temp": d.get("temp"),
            "effort": d.get("effort"),
            "textures": d["textures"],
            "main_ingredients": d["main_ingredients"],
        }
        for d in dishes
    ]


def find_by_name(name: str) -> dict | None:
    name = (name or "").strip().lower()
    for d in load_dishes():
        if d["name"].lower() == name:
            return d
    return None
