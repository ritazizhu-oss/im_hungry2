# filename: pipeline_build_db.py
# Purpose: Build the vibe_food.db dish catalog using the Claude Code CLI.
# Replaces pipeline_step1_fetch.py / pipeline_step2_db.py (which used retired Gemini models).
# Run once:  python3 pipeline_build_db.py     (re-runnable; skips existing dishes by name)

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
            keywords TEXT           -- JSON list (craving/vibe words)
        )
    """)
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
- "name_cn": Chinese name if commonly known, else ""
- "description": ONE short sensory-focused sentence (texture/taste/temperature)
- "temp": one of "hot", "cold", "room", "either"
- "effort": executive-function load to cook at home: "low" (one pot / few steps), "medium", "high" (lots of chopping, timing, multitasking)
- "spicy": true/false
- "textures": list from {json.dumps(TEXTURES)}
- "triggers": list of ND sensory triggers PRESENT in the dish, from {json.dumps(TRIGGERS)} (empty list if none). Be accurate: e.g. okra/natto → texture_slimey; whole fish → bone_in + visual_eyes + skin_on; lotus root → trypophobia; stinky tofu/durian → smell_pungent.
- "allergens": list from {json.dumps(ALLERGENS)} (empty if none)
- "main_ingredients": 3-6 core ingredients, lowercase english (e.g. "chicken", "rice", "egg")
- "keywords": 4-8 craving/vibe words (e.g. "comfort", "warm", "light", "filling", "quick", "soup", "noodles", "sweet")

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
                    textures, triggers, allergens, main_ingredients, keywords)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    d["name"].strip(), d.get("name_cn", ""), cuisine,
                    d.get("description", ""), d.get("temp", "either"),
                    d.get("effort", "medium"), 1 if d.get("spicy") else 0,
                    json.dumps(d.get("textures", [])),
                    json.dumps(d.get("triggers", [])),
                    json.dumps(d.get("allergens", [])),
                    json.dumps([i.lower() for i in d.get("main_ingredients", [])]),
                    json.dumps(d.get("keywords", [])),
                ),
            )
            added += 1
        except (KeyError, TypeError) as e:
            print(f"   ⚠️ skipped malformed dish: {e}")
    conn.commit()
    return added


def main():
    conn = init_db()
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
    total = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
    print(f"\n🎉 Finished. {total} dishes in {DB_FILE}")
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
