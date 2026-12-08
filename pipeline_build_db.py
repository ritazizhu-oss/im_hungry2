# filename: pipeline_build_db.py
# Purpose: Build the vibe_food.db dish catalog using the Claude Code CLI.
# Replaces pipeline_step1_fetch.py / pipeline_step2_db.py (which used retired Gemini models).
# Run once:  python3 pipeline_build_db.py     (re-runnable; skips existing dishes by name)
# Upgrade an older catalog (fill missing Chinese names / meal roles only):  python3 pipeline_build_db.py --backfill-only

import json
import os
import sqlite3
import subprocess
import sys

DB_FILE = "vibe_food.db"
MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")

# (cuisine label for the model, target dish count)
BATCHES = [
    ("Chinese home-style cooking (家常菜)", 20),
    ("Chinese restaurant classics — Cantonese, Sichuan, Northern (mark spicy ones)", 20),
    ("American everyday comfort food", 15),
    ("Italian everyday dishes", 15),
    ("Japanese everyday dishes", 20),
    ("Korean everyday dishes", 15),
    ("Thai everyday dishes", 12),
    ("Vietnamese everyday dishes", 12),
    ("Indian everyday dishes", 12),
    ("Breakfast and light meals, Eastern and Western", 15),
    ("Soups, congees and noodle soups", 12),
    ("Simple desserts and snacks", 12),
]

# ND sensory-trigger taxonomy (from backend/nd_table_suggestion.txt, extended)
TRIGGERS = ["texture_slimey", "texture_gristly", "texture_mushy", "bone_in",
            "skin_on", "visual_eyes", "trypophobia", "smell_pungent",
            "texture_mixed",      # contrasting textures in one bite (casseroles, trifle)
            "sauce_heavy",        # wet, heavily sauced / swimming in liquid
            "hidden_ingredients", # components mixed so you can't see what's in it (stews, pot pies)
            "raw_or_undercooked", # raw/undercooked meat, fish or egg (sashimi, tartare, runny yolk)
            "pro_inflammatory"]   # deep-fried, processed/cured meat, or heavy refined sugar
ALLERGENS = ["gluten", "dairy", "egg", "soy", "peanut", "tree_nut",
             "fish", "shellfish", "sesame"]
MEAL_ROLES = ["main", "side", "dessert"]
MEAL_ROLE_RULE = ('"main" if it is a satisfying meal on its own, or a main dish normally eaten with plain rice/bread '
                  '(egg fried rice, braised pork belly, oyakodon, pad thai, tomato & egg stir-fry); '
                  '"side" if it is a light side, starter, plain staple or thin soup (plain congee, plain rice, '
                  'egg drop soup, miso soup, steamed egg custard, cucumber salad, stir-fried greens); '
                  '"dessert" for sweets and snacks')
TEXTURES = ["crunchy", "crispy", "soft", "chewy", "creamy", "juicy", "dry",
            "fluffy", "sticky", "brothy", "tender"]


def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dishes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            name_cn TEXT DEFAULT '',
            cuisine TEXT,
            description TEXT,
            temp TEXT,              -- hot | cold | room | either
            effort TEXT,            -- low | medium | high (executive function load)
            spicy INTEGER DEFAULT 0,
            textures TEXT,          -- JSON list
            triggers TEXT,          -- JSON list (ND sensory triggers present in the dish)
            allergens TEXT,         -- JSON list
            main_ingredients TEXT,  -- JSON list, lowercase english
            keywords TEXT,          -- JSON list (craving/vibe words)
            meal_role TEXT DEFAULT '' -- main | side | dessert (is it a full meal on its own?)
        )
    """)
    # Older catalogs predate meal_role — add the column; --backfill-only fills it in
    cols = {r[1] for r in conn.execute("PRAGMA table_info(dishes)")}
    if "meal_role" not in cols:
        conn.execute("ALTER TABLE dishes ADD COLUMN meal_role TEXT DEFAULT ''")
    conn.commit()
    return conn


def build_prompt(cuisine, count, existing_names):
    avoid = ""
    if existing_names:
        avoid = f"\nDo NOT include any of these dishes (already in the database): {json.dumps(sorted(existing_names)[:250])}"
    return f"""You are building a food database for a neurodivergent-friendly meal app.
Generate exactly {count} distinct, common dishes from: {cuisine}.{avoid}

For EACH dish return an object with these fields:
- "name": English name
- "name_cn": the Simplified Chinese name used on menus in China (always fill this in)
- "description": ONE short sensory-focused sentence (texture/taste/temperature)
- "temp": one of "hot", "cold", "room", "either"
- "effort": executive-function load to cook at home: "low" (one pot / few steps), "medium", "high" (lots of chopping, timing, multitasking)
- "spicy": true/false
- "textures": list from {json.dumps(TEXTURES)}
- "triggers": list of ND sensory triggers PRESENT in the dish, from {json.dumps(TRIGGERS)} (empty list if none). Be accurate: e.g. okra/natto → texture_slimey; whole fish → bone_in + visual_eyes + skin_on; lotus root → trypophobia; stinky tofu/durian → smell_pungent.
- "allergens": list from {json.dumps(ALLERGENS)} (empty if none)
- "main_ingredients": 3-6 core ingredients, lowercase english (e.g. "chicken", "rice", "egg")
- "keywords": 4-8 craving/vibe words (e.g. "comfort", "warm", "light", "filling", "quick", "soup", "noodles", "sweet")
- "meal_role": {MEAL_ROLE_RULE}

Return ONLY a valid JSON array of {count} objects. No markdown, no commentary."""


def ask_claude(prompt):
    result = subprocess.run(
        ["claude", "-p", prompt, "--model", MODEL, "--output-format", "text"],
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:300])
    text = result.stdout.replace("```json", "").replace("```", "").strip()
    return json.loads(text)


def insert_dishes(conn, cuisine, dishes):
    added = 0
    for d in dishes:
        try:
            conn.execute(
                """INSERT OR IGNORE INTO dishes
                   (name, name_cn, cuisine, description, temp, effort, spicy,
                    textures, triggers, allergens, main_ingredients, keywords, meal_role)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    d["name"].strip(), d.get("name_cn", ""), cuisine,
                    d.get("description", ""), d.get("temp", "either"),
                    d.get("effort", "medium"), 1 if d.get("spicy") else 0,
                    json.dumps(d.get("textures", [])),
                    json.dumps(d.get("triggers", [])),
                    json.dumps(d.get("allergens", [])),
                    json.dumps([i.lower() for i in d.get("main_ingredients", [])]),
                    json.dumps(d.get("keywords", [])),
                    d.get("meal_role", "") if d.get("meal_role") in MEAL_ROLES else "",
                ),
            )
            added += 1
        except (KeyError, TypeError) as e:
            print(f"   ⚠️ skipped malformed dish: {e}")
    conn.commit()
    return added


def backfill(conn):
    """Fill in name_cn / meal_role on dishes that are missing them (older catalogs)."""
    rows = conn.execute("""SELECT name, cuisine, description, main_ingredients FROM dishes
                           WHERE name_cn IS NULL OR name_cn = '' OR meal_role IS NULL OR meal_role = ''""").fetchall()
    print(f"🔧 {len(rows)} dishes need a Chinese name and/or meal role", flush=True)
    for i in range(0, len(rows), 40):
        batch = [{"name": n, "cuisine": c, "description": d, "main_ingredients": json.loads(m or "[]")}
                 for n, c, d, m in rows[i:i + 40]]
        prompt = (f"""For each dish below return:
- "name_cn": the Simplified Chinese name used on menus in China
- "meal_role": {MEAL_ROLE_RULE}
Return JSON ONLY: an object mapping the exact English name to {{"name_cn": "...", "meal_role": "..."}}.
""" + json.dumps(batch, ensure_ascii=False))
        try:
            answers = ask_claude(prompt)
        except Exception as e:
            print(f"   ⚠️ batch {i // 40 + 1} failed: {str(e)[:200]}", flush=True)
            continue
        for name, a in answers.items():
            if not isinstance(a, dict):
                continue
            if a.get("name_cn"):
                conn.execute("UPDATE dishes SET name_cn = ? WHERE name = ? AND (name_cn IS NULL OR name_cn = '')",
                             (a["name_cn"].strip(), name))
            if a.get("meal_role") in MEAL_ROLES:
                conn.execute("UPDATE dishes SET meal_role = ? WHERE name = ?", (a["meal_role"], name))
        conn.commit()
        print(f"   ✅ batch {i // 40 + 1} done", flush=True)


ALIAS_FILE = "ingredient_aliases.json"


def update_aliases(conn):
    """Add Chinese names for any catalog ingredient missing from ingredient_aliases.json,
    so a fridge typed in Chinese (鸡蛋, 大米) matches dishes (egg, rice)."""
    aliases = json.load(open(ALIAS_FILE, encoding="utf-8")) if os.path.exists(ALIAS_FILE) else {}
    ingredients = {i for (m,) in conn.execute("SELECT main_ingredients FROM dishes") for i in json.loads(m or "[]")}
    missing = sorted(ingredients - set(aliases))
    if not missing:
        return
    print(f"🔤 Adding Chinese aliases for {len(missing)} ingredients", flush=True)
    try:
        answers = ask_claude(
            "For each English cooking ingredient below, list the Simplified Chinese names a home cook in China would "
            "type for it in a fridge/pantry list: the standard shopping-list name FIRST, then common synonyms and everyday forms "
            '(e.g. "rice": ["大米", "米饭", "米"], "scallion": ["葱", "小葱", "香葱"]). Do not include names that mean a '
            "different ingredient. Return JSON ONLY: an object mapping each English name exactly as given to a list "
            "of Chinese names.\n" + json.dumps(missing, ensure_ascii=False))
    except Exception as e:
        print(f"   ⚠️ alias update failed: {str(e)[:200]}", flush=True)
        return
    for name, cn in answers.items():
        if name in missing and isinstance(cn, list) and cn:
            aliases[name] = list(dict.fromkeys(c.strip() for c in cn if c.strip()))  # standard name stays first
    with open(ALIAS_FILE, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(aliases.items())), f, ensure_ascii=False, indent=1)


def main():
    conn = init_db()
    if "--backfill-only" in sys.argv:
        backfill(conn)
        update_aliases(conn)
        conn.close()
        return
    for cuisine, count in BATCHES:
        existing = {r[0] for r in conn.execute("SELECT name FROM dishes").fetchall()}
        print(f"🤖 Generating {count} dishes: {cuisine} ...", flush=True)
        for attempt in (1, 2):
            try:
                dishes = ask_claude(build_prompt(cuisine, count, existing))
                insert_dishes(conn, cuisine, dishes)
                total = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
                print(f"   ✅ done (database now has {total} dishes)", flush=True)
                break
            except Exception as e:
                print(f"   ⚠️ attempt {attempt} failed: {str(e)[:200]}", flush=True)
                if attempt == 2:
                    print("   ❌ giving up on this batch", flush=True)
    backfill(conn)  # catch any dish the model returned without name_cn / meal_role
    update_aliases(conn)
    total = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
    print(f"\n🎉 Finished. {total} dishes in {DB_FILE}")
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
