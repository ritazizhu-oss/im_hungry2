# filename: main.py
# Purpose: Cloud Backend for Vibe Food (Render.com)

import os
import json
from datetime import date
import re
import sqlite3
import shlex
import subprocess
import requests
import database
import catalog
import google.generativeai as genai
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import List, Optional
from dotenv import load_dotenv

# === 1. CONFIGURATION ===
# Load from .env if it exists (good for local testing)
load_dotenv()

# We get the Key from the Environment Variable (Secure!)
API_KEY = os.environ.get("GOOGLE_API_KEY")

if not API_KEY:
    print("⚠️ WARNING: GOOGLE_API_KEY not found in environment variables!")

# Alias that always tracks the current flash model (older pinned versions get retired)
GEMINI_MODEL = "gemini-flash-latest"

# AI provider — pick whichever you have access to (see README):
#   "gemini" (default) — Gemini API, needs GOOGLE_API_KEY
#   "claude"           — local Claude Code CLI (`claude -p`), uses your Claude subscription
#   "cli"              — ANY command-line assistant; set AI_CLI_COMMAND, e.g.
#                        AI_CLI_COMMAND='gemini -p {prompt}'  (the {prompt} token is replaced)
#   "none"             — no LLM at all: pure database search (top-ranked dish/venue is
#                        returned directly with a templated reason)
AI_PROVIDER = os.environ.get("AI_PROVIDER", "gemini")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")
AI_CLI_COMMAND = os.environ.get("AI_CLI_COMMAND", "")

def _run_cli(args: list) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"{args[0]} CLI error: {result.stderr.strip()[:200]}")
    return result.stdout

def ask_ai(prompt: str) -> str:
    """Send a prompt to the configured AI provider and return the raw text reply."""
    if AI_PROVIDER in ("none", "off"):
        # Every caller has a deterministic fallback for a failed AI call,
        # so declining here turns the whole app into pure database search.
        raise RuntimeError("AI disabled")
    if AI_PROVIDER == "claude":
        return _run_cli(["claude", "-p", prompt, "--model", CLAUDE_MODEL, "--output-format", "text"])
    if AI_PROVIDER == "cli":
        if "{prompt}" not in AI_CLI_COMMAND:
            raise RuntimeError("AI_PROVIDER=cli needs AI_CLI_COMMAND containing a {prompt} token, e.g. 'gemini -p {prompt}'")
        return _run_cli([a.replace("{prompt}", prompt) for a in shlex.split(AI_CLI_COMMAND)])
    model = genai.GenerativeModel(GEMINI_MODEL)
    # Cap the request so quota errors (429) fail fast instead of hanging on retries
    response = model.generate_content(prompt, request_options={"timeout": 30})
    return response.text

# Configure Gemini
try:
    genai.configure(api_key=API_KEY)
except Exception as e:
    print(f"Gemini Config Error: {e}")

def search_places(query_text: str, lat: float, lng: float, radius_m: int = 2000) -> list:
    """Google Places API (New) text search — the legacy Places API is retired for new projects."""
    resp = requests.post(
        "https://places.googleapis.com/v1/places:searchText",
        headers={
            "X-Goog-Api-Key": API_KEY,
            "X-Goog-FieldMask": "places.displayName,places.rating,places.userRatingCount,"
                                "places.formattedAddress,places.types,places.currentOpeningHours.openNow",
        },
        json={
            "textQuery": query_text,
            "includedType": "restaurant",
            "maxResultCount": 15,
            "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": float(radius_m)}},
        },
        timeout=15,
    )
    resp.raise_for_status()
    return [
        {
            "name": p.get("displayName", {}).get("text"),
            "rating": p.get("rating"),
            "user_ratings_total": p.get("userRatingCount", 0),
            "formatted_address": p.get("formattedAddress"),
            "types": p.get("types", []),
            "opening_hours": {"open_now": p.get("currentOpeningHours", {}).get("openNow")},
        }
        for p in resp.json().get("places", [])
    ]

app = FastAPI()
database.init_db()

# === 2. CORS (Crucial for GitHub Pages) ===
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # Allows your GitHub Page to access this
    allow_methods=["*"],
    allow_headers=["*"],
)

# === 3. SERVE FRONTEND ===
# Serve the directory containing index.html as static files
# This ensures that both http://localhost:8000/ and http://localhost:8000/index.html work
app.mount("/static", StaticFiles(directory=".", html=True), name="static")

@app.get("/")
def serve_index():
    return FileResponse("index.html")

# === 4. MOCK DATA (Fallback if DB is missing on Cloud) ===
# On Render free tier, SQLite files might reset.
# For a hackathon, hardcoded fallback data is SAFER and FASTER.
MOCK_RECIPES = [
    {"name": "Comfort Mac & Cheese", "tags": ["Soft", "Warm", "Cheesy"], "allergens": ["Gluten", "Dairy"], "description": "The ultimate safe food."},
    {"name": "Crispy Chicken Tenders", "tags": ["Crunchy", "Fried", "Meat"], "allergens": ["Gluten"], "description": "Satisfying crunch, no surprises."},
    {"name": "Miso Soup", "tags": ["Liquid", "Warm", "Savory"], "allergens": ["Soy"], "description": "Gentle on the stomach."}
]

# === 5. DATA MODELS ===
class UserProfile(BaseModel):
    allergens: List[str]
    sensory_aversions: List[str]        # venue-related (loud places, crowds)
    food_triggers: List[str] = []       # food sensory triggers (slimy, bone-in, ...)
    dietary_mode: str

class SearchQuery(BaseModel):
    mood_keyword: str
    location: Optional[dict] = None
    profile: UserProfile
    use_fridge: bool = False      # prioritise fridge ingredients (soft boost)
    fridge_only: bool = False     # strict: only dishes fully cookable from the fridge
    lang: str = "en"              # UI language: "en" | "zh" — AI replies in this language

class FridgeItemIn(BaseModel):
    name: str
    quantity: float = 1
    unit: str = ""
    category: str = "other"
    expiry_date: Optional[str] = None

class PlanIngredient(BaseModel):
    name: str
    have: bool = False

class PlanIn(BaseModel):
    date: str
    plan_type: str  # eat_out | cook | buy_cook
    title: str = ""
    notes: str = ""
    ingredients: List[PlanIngredient] = []

class DishPlanIn(BaseModel):
    date: str
    dish_key: str = ""      # catalog name; empty for a dish the AI made up (no ingredient list then)
    title: str = ""
    notes: str = ""
    lang: str = "en"
    replace: bool = False   # overwrite an existing plan on that day

class ShoppingItemIn(BaseModel):
    start: str              # the week shown in the planner
    end: str
    name: str

class SuggestQuery(BaseModel):
    date: str
    profile: UserProfile
    lang: str = "en"

# === 6. API ENDPOINTS ===

@app.get("/health")
def health_check():
    return {"status": "active", "provider": AI_PROVIDER, "message": "Vibe Food Backend is Running 🚀"}

def format_fridge_for_prompt():
    items = database.list_fridge_items()
    if not items:
        return None
    lines = []
    for i in items:
        expiry = f", expires {i['expiry_date']} ({i['expiry_status']})" if i["expiry_date"] else ""
        lines.append(f"- {i['name']} x{i['quantity']:g} {i['unit']}{expiry}")
    return "\n".join(lines)

def no_repeat_rule(craving: str = ""):
    """Prompt snippet: avoid dishes eaten/suggested in the last 7 days,
    unless the user's craving explicitly asks for one of them."""
    recent = database.recent_dishes(days=7)
    if not recent:
        return ""
    return f"""
    Recently eaten or suggested (last 7 days): {json.dumps(recent)}
    RULE: Do NOT suggest these dishes again — variety matters — UNLESS the user's craving
    ("{craving}") explicitly mentions one of them, in which case it's fine.
    """

def parse_ai_json(text: str):
    return json.loads(text.replace("```json", "").replace("```", "").strip())

# === LANGUAGE ===
# The frontend sends its UI language; AI text and templated fallback messages follow it.

def lang_rule(lang: str) -> str:
    """Prompt line telling the model which language to write in."""
    if lang == "zh":
        return ('Language: write every human-readable value ("reason", "cooking_tip", "warning", '
                'ingredients to buy) in Simplified Chinese (简体中文). Keep JSON keys in English, and copy '
                '"dish"/"name" exactly as given in the candidate list.')
    return "Language: write every human-readable value in English."

MSGS = {
    "en": {
        "top_dish": "Top match from your food database. {desc}",
        "one_step": "One step at a time — this dish was pre-checked against your profile.",
        "ai_unavailable": " (AI unavailable: {err})",
        "nothing_title": "Nothing fully cookable yet",
        "nothing_reason": "No dish in your catalog can be made entirely from what's in the fridge right now "
                          "(pantry staples aside). Add a few more ingredients, or uncheck 'only what I can cook "
                          "right now' to see dishes that need some shopping.",
        "nothing_tip": "Tip: stocking a protein, a vegetable, and a carb usually unlocks several dishes.",
        "napping": "AI is napping. Error: {err}",
        "toast": "Safe Toast", "toast_tip": "Butter it.",
        "maps_title": "Maps not available",
        "maps_reason": "Google rejected the Places search. In Google Cloud Console, enable 'Places API (New)' "
                       "for your project and allow it on your API key (API restrictions).",
        "no_venue_title": "No match nearby",
        "no_venue_reason": "Google Maps returned no places that fit your venue preferences within 2km. "
                           "Try a different craving or a wider area.",
        "top_venue": "Highest-ranked venue that fits your preferences.",
        "busy": "This place looks busy — consider off-peak hours.",
        "pasta": "Simple Pasta Night",
        "pasta_reason": "AI unavailable ({err}), here is a safe default.",
        "pasta_tip": "One pot, one texture, no surprises.",
        "pasta_buy": ["pasta", "butter or olive oil"],
    },
    "zh": {
        "top_dish": "食物数据库里的最佳匹配。{desc}",
        "one_step": "一步一步来——这道菜已经按你的档案检查过了。",
        "ai_unavailable": "（AI 不可用：{err}）",
        "nothing_title": "暂时没有能完全做出来的菜",
        "nothing_reason": "目录里没有哪道菜能只用冰箱现有食材做出来（常备调料除外）。可以再添加几样食材，"
                          "或者取消勾选“只推荐现在就能做的”，看看需要买点菜的选项。",
        "nothing_tip": "小贴士：备好一种蛋白质、一种蔬菜和一种主食，通常就能解锁好几道菜。",
        "napping": "AI 在打盹。错误：{err}",
        "toast": "安心吐司", "toast_tip": "抹上黄油就好。",
        "maps_title": "地图不可用",
        "maps_reason": "Google 拒绝了地点搜索。请在 Google Cloud Console 中为项目启用 “Places API (New)”，"
                       "并在 API 密钥的限制里允许它。",
        "no_venue_title": "附近没有合适的地方",
        "no_venue_reason": "Google 地图在 2 公里内没有找到符合你就餐偏好的地方。换个想吃的，或者扩大范围试试。",
        "top_venue": "最符合你偏好的排名第一的地方。",
        "busy": "这里看起来人很多——可以考虑错峰去。",
        "pasta": "简单意面之夜",
        "pasta_reason": "AI 不可用（{err}），这是一个安全的默认选择。",
        "pasta_tip": "一个锅，一种口感，没有意外。",
        "pasta_buy": ["意面", "黄油或橄榄油"],
    },
}

def msg(lang: str, key: str, **kw):
    val = MSGS.get(lang, MSGS["en"]).get(key, MSGS["en"][key])
    return val.format(**kw) if isinstance(val, str) else val

def dish_label(dish: dict, lang: str) -> str:
    """Bilingual dish name, with the UI language first."""
    if not dish.get("name_cn"):
        return dish["name"]
    return f"{dish['name_cn']} · {dish['name']}" if lang == "zh" else f"{dish['name']} · {dish['name_cn']}"

@app.post("/api/recommend-recipe")
async def recommend_recipe(query: SearchQuery):
    fridge_items = database.list_fridge_items() if (query.use_fridge or query.fridge_only) else []

    # --- Preferred path: filter-then-rank over the dish catalog ---
    # Allergens & sensory triggers are hard-filtered in catalog.search();
    # the AI only chooses among candidates that are already safe.
    # When cooking from the fridge, aim for a real meal: sides (plain congee, egg drop soup)
    # sink unless the craving names them.
    prefer_mains = query.use_fridge or query.fridge_only
    candidates = catalog.search(
        query.mood_keyword, query.profile.allergens, query.profile.food_triggers,
        fridge_items=fridge_items, avoid_dishes=database.recent_dishes(days=7),
        fridge_only=query.fridge_only, prefer_mains=prefer_mains,
    )
    if candidates:
        fridge_note = ""
        if fridge_items:
            fridge_note = (f"\n    Fridge: {format_fridge_for_prompt()}"
                           "\n    Prefer candidates that make good use of the fridge's main ingredients (protein, vegetables),"
                           " especially 'soon'-expiring ones. A dish is NOT better just because it needs fewer ingredients.")
        meal_note = ('\n    Prefer candidates with meal_role "main" — a full meal — over sides and desserts,'
                     ' unless the craving asks for something light.') if prefer_mains else ""
        prompt = f"""
    Act as a Neurodivergent-friendly Chef.
    Craving: "{query.mood_keyword}"
    Profile (context only — candidates are already filtered for safety): allergies {query.profile.allergens}, sensory {query.profile.food_triggers}{fridge_note}{meal_note}
    Candidates — pick ONLY from these:
    {json.dumps(catalog.candidate_summary(candidates), ensure_ascii=False)}

    Pick the 3 best DIFFERENT candidates, best first (fewer only if fewer candidates exist).
    {lang_rule(query.lang)}
    Return JSON ONLY: {{ "picks": [ {{ "dish": "exact candidate name", "reason": "1-2 sentences", "cooking_tip": "one sensory-focused tip" }} ] }}
    """
        picks = []
        try:
            data = parse_ai_json(ask_ai(prompt))
            seen = set()
            for p in (data.get("picks") or [data]):  # tolerate a single-object reply
                dish = catalog.find_by_name((p or {}).get("dish", ""))
                if dish and dish["name"] not in seen:  # drop invented or repeated names
                    seen.add(dish["name"])
                    picks.append({"dish": dish_label(dish, query.lang), "reason": p.get("reason", ""),
                                  "cooking_tip": p.get("cooking_tip", ""), "_name": dish["name"]})
            if not picks:
                raise ValueError("AI picked no valid candidate")
        except Exception as e:
            note = "" if str(e) == "AI disabled" else msg(query.lang, "ai_unavailable", err=str(e)[:80])
            picks = [{"dish": dish_label(d, query.lang),
                      "reason": msg(query.lang, "top_dish", desc=d.get("description", "")) + (note if i == 0 else ""),
                      "cooking_tip": msg(query.lang, "one_step"), "_name": d["name"]}
                     for i, d in enumerate(candidates[:3])]
        database.add_recipe_history(picks[0]["_name"], source="recipe")  # the one shown first
        for p in picks:
            p["key"] = p.pop("_name")  # catalog name, used by "Add to plan"
        # First pick at the top level (as before), the rest as alternatives for "Another option"
        result = dict(picks[0], alternatives=picks[1:3])
        return {"result": json.dumps(result, ensure_ascii=False)}

    # Strict mode: don't let the AI invent a dish needing ingredients you don't have.
    if query.fridge_only:
        return {"result": json.dumps({
            "dish": msg(query.lang, "nothing_title"),
            "reason": msg(query.lang, "nothing_reason"),
            "cooking_tip": msg(query.lang, "nothing_tip"),
        }, ensure_ascii=False)}

    # --- Fallback path: no catalog built (or every dish filtered out) — freestyle AI ---
    fridge_context = ""
    if query.use_fridge:
        fridge_list = format_fridge_for_prompt()
        if fridge_list:
            fridge_context = f"""
    Fridge Inventory (prefer using these, ESPECIALLY items whose expiry is marked 'soon'):
    {fridge_list}
    """
    prompt = f"""
    Act as a Neurodivergent-friendly Chef.
    Profile: Allergens: {query.profile.allergens}, Food sensitivities: {query.profile.food_triggers}
    Craving: "{query.mood_keyword}"
    {fridge_context}
    Database (Subset): {json.dumps(MOCK_RECIPES)}
    {no_repeat_rule(query.mood_keyword)}
    Task: Select the BEST recipe (or suggest a generic one if DB is empty).
    {"Prioritize a dish that uses the fridge inventory above." if fridge_context else ""}
    {lang_rule(query.lang)}
    Return JSON ONLY: {{ "dish": "Name", "reason": "Reason...", "cooking_tip": "Sensory tip..." }}
    """
    try:
        text = ask_ai(prompt)
        try:
            database.add_recipe_history(parse_ai_json(text).get("dish", ""), source="recipe")
        except Exception:
            pass  # history is best-effort; never block the recommendation
        return {"result": text}
    except Exception as e:
        # Give more detail about why the AI failed
        error_msg = msg(query.lang, "napping", err=str(e))
        return {"result": json.dumps({"dish": msg(query.lang, "toast"), "reason": error_msg,
                                      "cooking_tip": msg(query.lang, "toast_tip")}, ensure_ascii=False)}

# Venue types that are hard-excluded per aversion (deterministic, never left to the AI)
LOUD_VENUE_TYPES = {"night_club", "bar", "casino", "bowling_alley", "stadium", "amusement_park", "karaoke"}
CROWD_VENUE_TYPES = {"night_club", "shopping_mall", "tourist_attraction", "stadium", "amusement_park", "food_court"}
# Above this many Google reviews a place is probably busy — penalized, not excluded
BUSY_REVIEW_COUNT = 3000


def filter_rank_places(results: list, profile: UserProfile) -> list:
    """Hard-filter venues against venue aversions, then score by rating/quietness."""
    avoid_loud = "Loud Noises" in profile.sensory_aversions
    avoid_crowds = "Crowds" in profile.sensory_aversions
    scored = []
    for place in results:
        types = set(place.get("types") or [])
        if avoid_loud and types & LOUD_VENUE_TYPES:
            continue
        if avoid_crowds and types & CROWD_VENUE_TYPES:
            continue
        reviews = place.get("user_ratings_total") or 0
        likely_busy = reviews > BUSY_REVIEW_COUNT
        score = (place.get("rating") or 0) + min(reviews, 500) / 1000.0  # credibility bonus
        if avoid_crowds and likely_busy:
            score -= 1.5
        if place.get("opening_hours", {}).get("open_now"):
            score += 0.5
        scored.append((score, {
            "name": place.get("name"),
            "rating": place.get("rating"),
            "review_count": reviews,
            "likely_busy": likely_busy,
            "address": place.get("formatted_address"),
            "types": sorted(types - {"point_of_interest", "establishment", "food"}),
            "open_now": place.get("opening_hours", {}).get("open_now"),
        }))
    scored.sort(key=lambda s: s[0], reverse=True)
    return [p for _, p in scored]


@app.post("/api/recommend-restaurant")
async def recommend_restaurant(query: SearchQuery):
    if not query.location or not API_KEY:
        return {"error": "Location missing or Maps API not set."}

    # 1. Google Maps search — fetch a wide pool so the hard filter has room to cut
    try:
        results = search_places(f"{query.mood_keyword} restaurant",
                                query.location['lat'], query.location['lng'])
    except Exception as e:
        print(f"Places API error: {e}")
        return {"result": json.dumps({
            "name": msg(query.lang, "maps_title"),
            "reason": msg(query.lang, "maps_reason"),
            "warning": str(e)[:120],
        }, ensure_ascii=False)}

    # 2. Deterministic venue filter + ranking (loud/crowded places never reach the AI)
    candidates = filter_rank_places(results, query.profile)
    if not candidates:
        return {"result": json.dumps({
            "name": msg(query.lang, "no_venue_title"),
            "reason": msg(query.lang, "no_venue_reason"),
            "warning": "",
        }, ensure_ascii=False)}
    top = candidates[:5]

    # 3. AI picks among pre-filtered venues and writes the sensory heads-up
    prompt = f"""
    Act as a Dining Concierge for a neurodivergent diner.
    Craving: "{query.mood_keyword}"
    Profile: food allergies {query.profile.allergens}, food sensitivities {query.profile.food_triggers},
    venue aversions {query.profile.sensory_aversions} (venues violating these were already removed).
    Candidates (ranked, best first): {json.dumps(top, ensure_ascii=False)}

    Pick the best option. In "warning", flag anything the diner should know going in
    (likely busy, cuisine may conflict with their allergies/sensitivities, order-at-counter chaos, etc.) or "" if none.
    {lang_rule(query.lang)}
    Return JSON ONLY: {{ "name": "exact candidate name", "rating": 4.5, "address": "Addr", "reason": "Why...", "warning": "..." }}
    """
    try:
        return {"result": ask_ai(prompt)}
    except Exception as e:
        best = top[0]
        fallback = {
            "name": best["name"],
            "rating": best["rating"],
            "address": best["address"],
            "reason": msg(query.lang, "top_venue")
                      + ("" if str(e) == "AI disabled" else msg(query.lang, "ai_unavailable", err=str(e)[:80])),
            "warning": msg(query.lang, "busy") if best.get("likely_busy") else "",
        }
        return {"result": json.dumps(fallback, ensure_ascii=False)}

# === 7. FRIDGE INVENTORY ===

@app.get("/api/fridge")
def get_fridge():
    return {"items": database.list_fridge_items()}

def _open_plans(start: str, end: str) -> list[dict]:
    return [p for p in database.list_plans(start, end) if p.get("status") != "done"]


def tick_off_shopping(fridge_name: str, start: str, end: str) -> list[str]:
    """Something arrived in the fridge: mark matching need-to-buy ingredients in open plans as on hand.
    The ingredient takes the fridge item's name, so 'mark as eaten' later deducts the right item."""
    ticked = []
    for plan in _open_plans(start, end):
        changed = False
        for ing in plan["ingredients"]:
            if not ing.get("have") and catalog.same_food(ing["name"], fridge_name):
                ticked.append(ing["name"])
                ing.update(name=fridge_name, have=True)
                changed = True
        if changed:
            database.set_plan_ingredients(plan["date"], plan["ingredients"])
    return sorted(set(ticked))


@app.post("/api/fridge")
def add_fridge(item: FridgeItemIn):
    added = database.add_fridge_item(item.name, item.quantity, item.unit, item.category, item.expiry_date)
    # Bought something on the list? Tick it off in today's and future plans.
    added["ticked_off"] = tick_off_shopping(added["name"], date.today().isoformat(), "9999-12-31")
    return added

@app.put("/api/fridge/{item_id}")
def update_fridge(item_id: int, item: FridgeItemIn):
    updated = database.update_fridge_item(item_id, item.name, item.quantity, item.unit, item.category, item.expiry_date)
    if not updated:
        raise HTTPException(status_code=404, detail="Item not found")
    return updated

@app.delete("/api/fridge/{item_id}")
def remove_fridge(item_id: int):
    if not database.delete_fridge_item(item_id):
        raise HTTPException(status_code=404, detail="Item not found")
    return {"deleted": item_id}

# === 8. MEAL PLANNER ===

@app.get("/api/plan")
def get_plans(start: str, end: str):
    return {"plans": database.list_plans(start, end)}

@app.post("/api/plan")
def save_plan(plan: PlanIn):
    if plan.plan_type not in ("eat_out", "cook", "buy_cook"):
        raise HTTPException(status_code=422, detail="plan_type must be eat_out, cook, or buy_cook")
    ingredients = [i.dict() for i in plan.ingredients]
    return database.upsert_plan(plan.date, plan.plan_type, plan.title, plan.notes, ingredients)

@app.delete("/api/plan/{plan_date}")
def remove_plan(plan_date: str):
    if not database.delete_plan(plan_date):
        raise HTTPException(status_code=404, detail="No plan on that date")
    return {"deleted": plan_date}

@app.post("/api/plan/{plan_date}/complete")
def complete_plan(plan_date: str):
    plan = database.complete_plan(plan_date)
    if not plan:
        raise HTTPException(status_code=404, detail="No plan on that date")
    return plan

@app.post("/api/plan/from-dish")
def plan_from_dish(body: DishPlanIn):
    """Cook tab → Plan: put a recommended dish on a day, with its ingredients
    (fridge items on hand, the rest on the shopping list)."""
    existing = database.get_plan(body.date)
    if existing and not body.replace:
        return {"conflict": True, "existing": existing}
    dish = catalog.find_by_name(body.dish_key) if body.dish_key else None
    ingredients = catalog.plan_ingredients(dish, database.list_fridge_items(), body.lang) if dish else []
    plan_type = "buy_cook" if any(not i["have"] for i in ingredients) else "cook"
    title = body.title or (dish_label(dish, body.lang) if dish else "")
    return {"conflict": False, "plan": database.upsert_plan(body.date, plan_type, title, body.notes, ingredients)}


@app.post("/api/shopping/bought")
def shopping_bought(item: ShoppingItemIn):
    """Shopping list → Fridge: the item goes into the fridge and is marked on hand in this week's plans."""
    added = database.add_fridge_item(item.name)
    for plan in _open_plans(item.start, item.end):
        if any(i["name"].lower() == item.name.lower() and not i.get("have") for i in plan["ingredients"]):
            for i in plan["ingredients"]:
                if i["name"].lower() == item.name.lower():
                    i["have"] = True
            database.set_plan_ingredients(plan["date"], plan["ingredients"])
    return {"fridge_item": added}


@app.post("/api/shopping/remove")
def shopping_remove(item: ShoppingItemIn):
    """Not needed after all: drop the item from this week's open plans."""
    removed_from = []
    for plan in _open_plans(item.start, item.end):
        kept = [i for i in plan["ingredients"] if i.get("have") or i["name"].lower() != item.name.lower()]
        if len(kept) != len(plan["ingredients"]):
            database.set_plan_ingredients(plan["date"], kept)
            removed_from.append(plan["date"])
    return {"removed_from": removed_from}


@app.post("/api/plan/suggest")
async def suggest_plan(query: SuggestQuery):
    fridge_items = database.list_fridge_items()
    fridge_list = format_fridge_for_prompt()
    fridge_names = [i["name"].lower() for i in fridge_items]

    candidates = catalog.search(
        "", query.profile.allergens, query.profile.food_triggers,
        fridge_items=fridge_items, avoid_dishes=database.recent_dishes(days=7), limit=8,
        prefer_mains=True,  # planning a dinner — a full meal, not a side
    )
    if candidates:
        prompt = f"""
    Act as a Neurodivergent-friendly meal planner. Plan ONE dinner for {query.date}.
    Fridge Inventory:
    {fridge_list or "(empty fridge)"}
    Candidates — you MUST pick exactly one (all already safe for this profile):
    {json.dumps(catalog.candidate_summary(candidates), ensure_ascii=False)}

    - Prefer a candidate that makes good use of the fridge's main ingredients (protein, vegetables),
      ESPECIALLY ones whose expiry is marked 'soon'. Prefer meal_role "main" over sides and desserts.
    - Never plan around items marked 'expired'.
    - In "ingredients_used", copy item names exactly as written in the fridge list, without quantities.
    {lang_rule(query.lang)}
    Return JSON ONLY:
    {{ "dish": "exact candidate name", "reason": "1 short sentence", "cooking_tip": "1 sensory tip",
       "ingredients_used": ["items taken from the fridge list"], "ingredients_to_buy": ["missing items"] }}
    """
    else:
        prompt = f"""
    Act as a Neurodivergent-friendly meal planner.
    Profile: Allergens to avoid: {query.profile.allergens}, Food sensitivities: {query.profile.food_triggers}
    Date to plan: {query.date}
    Fridge Inventory:
    {fridge_list or "(empty fridge)"}

    Task: Suggest ONE simple, low-effort dinner for that date.
    - Prefer ingredients from the fridge, ESPECIALLY items whose expiry is marked 'soon'.
    - Never use items marked 'expired'.
    - Keep it sensory-friendly and low on executive function (few steps, minimal multitasking).
    {no_repeat_rule()}
    - In "ingredients_used", copy item names exactly as written in the fridge list, without quantities.
    {lang_rule(query.lang)}
    Return JSON ONLY:
    {{ "dish": "Name", "reason": "1 short sentence", "cooking_tip": "1 sensory tip",
       "ingredients_used": ["items taken from the fridge list"], "ingredients_to_buy": ["missing items"] }}
    """
    try:
        data = parse_ai_json(ask_ai(prompt))
        picked = catalog.find_by_name(data.get("dish", ""))
        if picked:
            data["dish"] = dish_label(picked, query.lang)
            database.add_recipe_history(picked["name"], source="plan_suggest")
        else:
            database.add_recipe_history(data.get("dish", ""), source="plan_suggest")
    except Exception as e:
        if candidates:
            top = candidates[0]
            used = [n for n in top["main_ingredients"] if any(n in f or f in n for f in fridge_names)]
            data = {
                "dish": dish_label(top, query.lang),
                "reason": msg(query.lang, "top_dish", desc=top.get('description', '')),
                "cooking_tip": msg(query.lang, "one_step"),
                "ingredients_used": used,
                "ingredients_to_buy": [n for n in top["main_ingredients"] if n not in used],
            }
            database.add_recipe_history(top["name"], source="plan_suggest")
        else:
            data = {
                "dish": msg(query.lang, "pasta"),
                "reason": msg(query.lang, "pasta_reason", err=str(e)[:80]),
                "cooking_tip": msg(query.lang, "pasta_tip"),
                "ingredients_used": [],
                "ingredients_to_buy": msg(query.lang, "pasta_buy"),
            }

    # Build a ready-to-save plan: fridge items are "have", the rest go on the shopping list
    def fridge_match(n: str):
        """The fridge item an AI-written name refers to ("egg x6", "Eggs" -> "egg"), or None."""
        n = re.sub(r"\s+x\s*[\d.]+.*$", "", (n or "").strip().lower())  # drop a copied "x6 pcs"
        return next((f for f in fridge_names if n and (n == f or f in n or n in f)), None)

    ingredients = []
    for n in data.get("ingredients_used", []) + data.get("ingredients_to_buy", []):
        f = fridge_match(n)  # also catches a "to buy" item you already have
        name = f or n
        if all(i["name"].lower() != name.lower() for i in ingredients):  # no duplicates
            ingredients.append({"name": name, "have": f is not None})
    plan_type = "cook" if all(i["have"] for i in ingredients) and ingredients else "buy_cook"

    return {
        "date": query.date,
        "plan_type": plan_type,
        "title": data.get("dish", "Meal"),
        "notes": f"{data.get('reason', '')} 💡 {data.get('cooking_tip', '')}".strip(),
        "ingredients": ingredients,
        "ai": data,
    }