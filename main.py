# filename: main.py
# Purpose: Cloud Backend for Vibe Food (Render.com)

import os
import json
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

class SuggestQuery(BaseModel):
    date: str
    profile: UserProfile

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

@app.post("/api/recommend-recipe")
async def recommend_recipe(query: SearchQuery):
    fridge_items = database.list_fridge_items() if (query.use_fridge or query.fridge_only) else []

    # --- Preferred path: filter-then-rank over the dish catalog ---
    # Allergens & sensory triggers are hard-filtered in catalog.search();
    # the AI only chooses among candidates that are already safe.
    candidates = catalog.search(
        query.mood_keyword, query.profile.allergens, query.profile.food_triggers,
        fridge_items=fridge_items, avoid_dishes=database.recent_dishes(days=7),
        fridge_only=query.fridge_only,
    )
    if candidates:
        fridge_note = f"\n    Fridge (prefer dishes using these, especially 'soon'-expiring): {format_fridge_for_prompt()}" if fridge_items else ""
        prompt = f"""
    Act as a Neurodivergent-friendly Chef.
    Craving: "{query.mood_keyword}"
    Profile (context only — candidates are already filtered for safety): allergies {query.profile.allergens}, sensory {query.profile.food_triggers}{fridge_note}
    Candidates — you MUST pick exactly one of these:
    {json.dumps(catalog.candidate_summary(candidates), ensure_ascii=False)}

    Return JSON ONLY: {{ "dish": "exact candidate name", "reason": "1-2 sentences", "cooking_tip": "one sensory-focused tip" }}
    """
        try:
            data = parse_ai_json(ask_ai(prompt))
            picked = catalog.find_by_name(data.get("dish", ""))
        except Exception as e:
            note = "" if str(e) == "AI disabled" else f" (AI unavailable: {str(e)[:80]})"
            picked = candidates[0]
            data = {
                "dish": picked["name"],
                "reason": f"Top match from your food database. {picked.get('description', '')}{note}",
                "cooking_tip": "One step at a time — this dish was pre-checked against your profile.",
            }
        dish_name = (picked or {}).get("name") or data.get("dish", "")
        if picked and picked.get("name_cn"):
            data["dish"] = f"{picked['name']} · {picked['name_cn']}"
        database.add_recipe_history(dish_name, source="recipe")
        return {"result": json.dumps(data, ensure_ascii=False)}

    # Strict mode: don't let the AI invent a dish needing ingredients you don't have.
    if query.fridge_only:
        return {"result": json.dumps({
            "dish": "Nothing fully cookable yet",
            "reason": "No dish in your catalog can be made entirely from what's in the fridge right now "
                      "(pantry staples aside). Add a few more ingredients, or uncheck 'only what I can cook "
                      "right now' to see dishes that need some shopping.",
            "cooking_tip": "Tip: stocking a protein, a vegetable, and a carb usually unlocks several dishes.",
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
        error_msg = f"AI is napping. Error: {str(e)}"
        return {"result": json.dumps({"dish": "Safe Toast", "reason": error_msg, "cooking_tip": "Butter it."})}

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
            "name": "Maps not available",
            "reason": "Google rejected the Places search. In Google Cloud Console, enable 'Places API (New)' "
                      "for your project and allow it on your API key (API restrictions).",
            "warning": str(e)[:120],
        })}

    # 2. Deterministic venue filter + ranking (loud/crowded places never reach the AI)
    candidates = filter_rank_places(results, query.profile)
    if not candidates:
        return {"result": json.dumps({
            "name": "No match nearby",
            "reason": "Google Maps returned no places that fit your venue preferences within 2km. Try a different craving or a wider area.",
            "warning": "",
        })}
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
            "reason": "Highest-ranked venue that fits your preferences."
                      + ("" if str(e) == "AI disabled" else f" (AI unavailable: {str(e)[:80]})"),
            "warning": "This place looks busy — consider off-peak hours." if best.get("likely_busy") else "",
        }
        return {"result": json.dumps(fallback, ensure_ascii=False)}

# === 7. FRIDGE INVENTORY ===

@app.get("/api/fridge")
def get_fridge():
    return {"items": database.list_fridge_items()}

@app.post("/api/fridge")
def add_fridge(item: FridgeItemIn):
    return database.add_fridge_item(item.name, item.quantity, item.unit, item.category, item.expiry_date)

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

@app.post("/api/plan/suggest")
async def suggest_plan(query: SuggestQuery):
    fridge_items = database.list_fridge_items()
    fridge_list = format_fridge_for_prompt()
    fridge_names = [i["name"].lower() for i in fridge_items]

    candidates = catalog.search(
        "", query.profile.allergens, query.profile.food_triggers,
        fridge_items=fridge_items, avoid_dishes=database.recent_dishes(days=7), limit=8,
    )
    if candidates:
        prompt = f"""
    Act as a Neurodivergent-friendly meal planner. Plan ONE dinner for {query.date}.
    Fridge Inventory:
    {fridge_list or "(empty fridge)"}
    Candidates — you MUST pick exactly one (all already safe for this profile):
    {json.dumps(catalog.candidate_summary(candidates), ensure_ascii=False)}

    - Prefer a candidate that uses fridge items, ESPECIALLY ones whose expiry is marked 'soon'.
    - Never plan around items marked 'expired'.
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
    Return JSON ONLY:
    {{ "dish": "Name", "reason": "1 short sentence", "cooking_tip": "1 sensory tip",
       "ingredients_used": ["items taken from the fridge list"], "ingredients_to_buy": ["missing items"] }}
    """
    try:
        data = parse_ai_json(ask_ai(prompt))
        picked = catalog.find_by_name(data.get("dish", ""))
        if picked and picked.get("name_cn"):
            data["dish"] = f"{picked['name']} · {picked['name_cn']}"
            database.add_recipe_history(picked["name"], source="plan_suggest")
        else:
            database.add_recipe_history(data.get("dish", ""), source="plan_suggest")
    except Exception as e:
        if candidates:
            top = candidates[0]
            used = [n for n in top["main_ingredients"] if any(n in f or f in n for f in fridge_names)]
            data = {
                "dish": f"{top['name']} · {top['name_cn']}" if top.get("name_cn") else top["name"],
                "reason": f"Top match from your food database. {top.get('description', '')}",
                "cooking_tip": "One step at a time — this dish was pre-checked against your profile.",
                "ingredients_used": used,
                "ingredients_to_buy": [n for n in top["main_ingredients"] if n not in used],
            }
            database.add_recipe_history(top["name"], source="plan_suggest")
        else:
            data = {
                "dish": "Simple Pasta Night",
                "reason": f"AI unavailable ({str(e)[:80]}), here is a safe default.",
                "cooking_tip": "One pot, one texture, no surprises.",
                "ingredients_used": [],
                "ingredients_to_buy": ["pasta", "butter or olive oil"],
            }

    # Build a ready-to-save plan: fridge items are "have", the rest go on the shopping list
    ingredients = [{"name": n, "have": n.lower() in fridge_names} for n in data.get("ingredients_used", [])]
    ingredients += [{"name": n, "have": False} for n in data.get("ingredients_to_buy", [])]
    plan_type = "cook" if all(i["have"] for i in ingredients) and ingredients else "buy_cook"

    return {
        "date": query.date,
        "plan_type": plan_type,
        "title": data.get("dish", "Meal"),
        "notes": f"{data.get('reason', '')} 💡 {data.get('cooking_tip', '')}".strip(),
        "ingredients": ingredients,
        "ai": data,
    }