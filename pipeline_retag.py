# filename: pipeline_retag.py
# Purpose: Re-tag existing dishes in vibe_food.db with NEW sensory-trigger tags
# (texture_mixed, sauce_heavy, hidden_ingredients) without touching existing tags.
# Run after extending the taxonomy:  python3 pipeline_retag.py

import json
import os
import sqlite3
import subprocess

DB_FILE = "vibe_food.db"
MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")
BATCH = 30

# Edit this dict to whatever tags need auditing, then run the script.
NEW_TRIGGERS = {
    "raw_or_undercooked": "contains raw or undercooked meat, fish/seafood, or egg as typically served (sashimi, tartare, runny/soft-set yolk, raw egg dip or topping, rare beef)",
    "pro_inflammatory": "commonly considered inflammation-promoting as typically prepared: deep-fried, processed or cured meats (bacon, sausage, ham), or very high in refined sugar. Be conservative — simple stir-fries, grilled/steamed dishes, and normal home cooking do NOT qualify",
}


def ask_claude(prompt):
    result = subprocess.run(
        ["claude", "-p", prompt, "--model", MODEL, "--output-format", "text"],
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:300])
    return json.loads(result.stdout.replace("```json", "").replace("```", "").strip())


def main():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT id, name, description, triggers FROM dishes ORDER BY id").fetchall()
    print(f"Re-tagging {len(rows)} dishes with: {list(NEW_TRIGGERS)}")

    for start in range(0, len(rows), BATCH):
        chunk = rows[start:start + BATCH]
        dish_list = [{"id": r["id"], "name": r["name"], "description": r["description"]} for r in chunk]
        prompt = f"""You are auditing a food database for a neurodivergent-friendly app.
For each dish below, decide which of these NEW sensory-trigger tags apply (be accurate and conservative):
{json.dumps(NEW_TRIGGERS, indent=2)}

Dishes:
{json.dumps(dish_list, ensure_ascii=False)}

Return ONLY a JSON array like [{{"id": 1, "new_triggers": ["sauce_heavy"]}}, ...] — one entry per dish,
"new_triggers" containing ONLY applicable tags from {json.dumps(list(NEW_TRIGGERS))} (empty list if none)."""
        for attempt in (1, 2):
            try:
                answers = ask_claude(prompt)
                for a in answers:
                    row = conn.execute("SELECT triggers FROM dishes WHERE id = ?", (a["id"],)).fetchone()
                    if not row:
                        continue
                    existing = set(json.loads(row["triggers"] or "[]"))
                    merged = sorted(existing | {t for t in a.get("new_triggers", []) if t in NEW_TRIGGERS})
                    conn.execute("UPDATE dishes SET triggers = ? WHERE id = ?", (json.dumps(merged), a["id"]))
                conn.commit()
                print(f"  ✅ batch {start // BATCH + 1} tagged ({len(answers)} dishes)", flush=True)
                break
            except Exception as e:
                print(f"  ⚠️ batch {start // BATCH + 1} attempt {attempt} failed: {str(e)[:150]}", flush=True)

    where = " OR ".join(f"triggers LIKE '%{t}%'" for t in NEW_TRIGGERS)
    tagged = conn.execute(f"SELECT COUNT(*) FROM dishes WHERE {where}").fetchone()[0]
    print(f"\n🎉 Done — {tagged} dishes carry at least one new tag.")
    conn.close()


if __name__ == "__main__":
    main()
