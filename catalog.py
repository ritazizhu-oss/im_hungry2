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
ALIAS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ingredient_aliases.json")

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

# Base ingredients go with almost everything, so having them in the fridge says little about
# which dish to cook: rice in the fridge shouldn't pull plain congee to the top.
BASE_INGREDIENT_WORDS = ("rice", "noodle", "pasta", "bread", "flour", "starch", "water", "broth", "stock", "dashi")
FRIDGE_WEIGHT_CORE, FRIDGE_WEIGHT_BASE = 1.5, 0.5
EXPIRING_BONUS_CORE, EXPIRING_BONUS_BASE = 2.0, 0.5
NOT_A_MEAL_PENALTY = 4.0  # sides/desserts when a full meal is wanted — enough to sink below any main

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


# Cuts of a protein: "chicken breast" in the fridge counts as "chicken", "pork belly" in a dish needs "pork"
CUTS = {"breast", "thigh", "leg", "wing", "fillet", "mince", "belly", "loin", "chop", "steak", "rib",
        "brisket", "cutlet", "shank", "shoulder", "drumstick"}


def _words(name: str) -> list[str]:
    """Lowercase words with simple plurals removed (eggs -> egg, tomatoes -> tomato)."""
    out = []
    for w in re.findall(r"[a-z]+", name.lower()):
        if w.endswith("oes"):
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        out.append(w)
    return out


def _same_ingredient(a: str, b: str) -> bool:
    """Whole-word match on the head noun: tofu ~ soft tofu, pork ~ ground pork, chicken ~ chicken breast,
    but egg != eggplant, rice != rice noodles, chicken != chicken broth."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return a == b  # non-English (unmapped Chinese) names: exact only
    if wa == wb:
        return True
    if len(wa) > 1 and len(wb) > 1:
        return False
    one, many = (wa, wb) if len(wa) == 1 else (wb, wa)
    return many[-1] == one[0] or (many[-1] in CUTS and many[0] == one[0])


def _matches_fridge(ingredient: str, fridge_names: set) -> bool:
    return any(_same_ingredient(ingredient, fn) for fn in fridge_names)


_alias_cache = {"mtime": None, "map": {}}


def _cn_aliases() -> dict:
    """Chinese ingredient name -> set of catalog (English) ingredient names, from ingredient_aliases.json."""
    try:
        mtime = os.path.getmtime(ALIAS_FILE)
    except OSError:
        return {}
    if _alias_cache["mtime"] != mtime:
        reverse = {}
        with open(ALIAS_FILE, encoding="utf-8") as f:
            for english, chinese_names in json.load(f).items():
                for cn in chinese_names:
                    reverse.setdefault(cn, set()).add(english)
        _alias_cache.update(mtime=mtime, map=reverse)
    return _alias_cache["map"]


def fridge_terms(items: list) -> set[str]:
    """Fridge item names as catalog ingredient terms. Chinese names (鸡蛋, 大米) map to the catalog's
    English ingredients via EXACT alias lookup: substring matching would turn 玉米 (corn) into rice."""
    aliases = _cn_aliases()
    terms = set()
    for item in items:
        name = (item.get("name") or "").strip().lower()
        if not name:
            continue
        terms.add(name)
        if re.search(r"[一-鿿]", name):
            terms |= aliases.get(name.replace(" ", ""), set())
    return terms


def _fridge_weights(ingredient: str) -> tuple[float, float]:
    """(match weight, expiring bonus) for one dish ingredient found in the fridge."""
    if ingredient in PANTRY_STAPLES:
        return 0.0, 0.0
    if any(w in ingredient for w in BASE_INGREDIENT_WORDS):
        return FRIDGE_WEIGHT_BASE, EXPIRING_BONUS_BASE
    return FRIDGE_WEIGHT_CORE, EXPIRING_BONUS_CORE


def _craving_names_dish(craving: str, craving_tokens: set, d: dict) -> bool:
    """True when the craving asks for this dish by name ("congee", "egg drop soup", "白粥")."""
    if craving_tokens & _tokens(d["name"]):
        return True
    name_cn = d.get("name_cn") or ""
    return bool(name_cn) and name_cn in (craving or "")


def same_food(a: str, b: str) -> bool:
    """Do two names mean the same food? Works across languages via the alias list
    (鸡腿肉 ~ chicken ~ 鸡肉), but never by substring (玉米 is not 米)."""
    ta, tb = fridge_terms([{"name": a}]), fridge_terms([{"name": b}])
    return any(_same_ingredient(x, y) for x in ta for y in tb)


def cn_name(ingredient: str) -> str:
    """Standard Chinese name for a catalog ingredient (first entry in ingredient_aliases.json)."""
    try:
        with open(ALIAS_FILE, encoding="utf-8") as f:
            names = json.load(f).get(ingredient) or []
    except OSError:
        names = []
    return names[0] if names else ingredient


def plan_ingredients(dish: dict, fridge_items: list, lang: str = "en") -> list[dict]:
    """A dish's ingredients for a meal plan. Fridge items are 'have' under the fridge's own name
    (so 'mark as eaten' can deduct them); the rest are to buy. Pantry staples are left out."""
    fresh = [i for i in fridge_items if i.get("expiry_status") != "expired"]
    out = []
    for ing in dish["main_ingredients"]:
        if ing in PANTRY_STAPLES:
            continue
        matches = [f for f in fresh if any(_same_ingredient(ing, t) for t in fridge_terms([f]))]
        # Both 鸡蛋 and egg in the fridge? Use the one in the UI language.
        is_cn = lambda f: bool(re.search(r"[一-鿿]", f["name"]))
        match = next((f for f in matches if is_cn(f) == (lang == "zh")), matches[0] if matches else None)
        name = match["name"] if match else (cn_name(ing) if lang == "zh" else ing)
        if all(o["name"].lower() != name.lower() for o in out):
            out.append({"name": name, "have": match is not None})
    return out


def search(craving: str, allergens: list, food_triggers: list,
           fridge_items: list = None, avoid_dishes: list = None, limit: int = 10,
           fridge_only: bool = False, prefer_mains: bool = False) -> list[dict]:
    """Return top candidate dishes. Hard-filters safety constraints, then scores.
    With fridge_only, dishes needing ingredients not in the fridge (staples aside) are dropped.
    With prefer_mains, sides and desserts sink unless the craving names them (cooking from the
    fridge or planning dinner should give a real meal, not plain congee)."""
    dishes = load_dishes()
    if not dishes:
        return []

    blocked_allergens = set()
    for a in allergens or []:
        blocked_allergens |= ALLERGEN_MAP.get(a.lower(), {a.lower()})
    triggers = {t.lower() for t in (food_triggers or [])}
    excluded_triggers = triggers & EXCLUDING_TRIGGERS

    fridge = [i for i in (fridge_items or []) if i.get("expiry_status") != "expired"]  # expired food isn't food
    fridge_names = fridge_terms(fridge)
    expiring = fridge_terms([i for i in fridge if i.get("expiry_status") == "soon"])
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
                weight, bonus = _fridge_weights(ing)
                score += weight
                if _matches_fridge(ing, expiring):
                    score += bonus

        if (prefer_mains and d.get("meal_role") in ("side", "dessert")
                and not _craving_names_dish(craving, craving_tokens, d)):
            score -= NOT_A_MEAL_PENALTY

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
            "meal_role": d.get("meal_role") or "",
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
