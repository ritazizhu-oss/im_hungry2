# 🍱 Vibe Food — a neurodivergent-friendly food assistant

Deciding what to eat is hard. It's harder when certain textures, smells, or "mystery mixtures" are off the table, when menus are landmines, and when cooking feels like a 12-step executive-function test.

**Vibe Food** is a small local web app that helps with all of it:

| Tab | What it does |
|---|---|
| 🏠 **Cook** | Tell it your vibe ("something warm and soft…") → AI suggests one dish that fits your sensory profile, with a sensory-focused cooking tip |
| 🗺️ **Eat Out** | Searches restaurants near you and **excludes loud/crowded venues in code** before the AI picks the most sensory-friendly option |
| 🧊 **Fridge** | Track what you have — quantity, category, expiry — with "use these soon" warnings and one-tap recipe suggestions for expiring food |
| 📅 **Plan** | A weekly planner: each day is *Eat Out*, *Cook*, or *Buy & Cook*. "✨ Suggest for me" plans a meal from your fridge; missing items roll up into a shopping list; marking a meal eaten deducts the ingredients |

Everything runs **on your own machine with your own AI** — there is no shared backend, no account, and no key in this repo.

### Why it's ND-friendly by design

- **Safety is code, not prompts.** Allergens and sensory triggers are hard-filtered in SQL/Python before the AI ever sees a candidate. A dairy-allergic profile can never be shown a dairy dish, no matter what the model does.
- **A tagged dish catalog.** You generate a local database (~180 dishes, English + 中文) where every dish is tagged with a sensory taxonomy: slimy / mushy / gristly textures, bone-in, skin-on, food-with-eyes, trypophobia, strong smells, **mixed textures**, **wet & saucy**, **hidden ingredients**, spiciness, and executive-function load (easy/medium/hard to cook).
- **Low decision cost.** One suggestion at a time, "suggest for me" buttons everywhere, only item names are ever required, no modal dialogs, variety is automatic (nothing repeats within 7 days unless you ask for it).

---

## 🚀 Setup

Requirements: Python 3.9+, macOS/Linux (Windows works with minor path changes), and **one** AI you already have access to (see providers below).

```bash
git clone https://github.com/<you>/<repo>.git
cd <repo>
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env     # edit with your key / provider (next section)
```

### Choose your AI provider

Set `AI_PROVIDER` in `.env` (or the environment). The app sends plain-text prompts and expects JSON back — any decent model works.

| Provider | Setup | Good for |
|---|---|---|
| `gemini` *(default)* | Put a free `GOOGLE_API_KEY` from [aistudio.google.com/apikey](https://aistudio.google.com/apikey) in `.env` | Simplest if you don't run a CLI assistant |
| `claude` | Install [Claude Code](https://claude.com/claude-code) and log in once — the app shells out to `claude -p` on your subscription. Optional: `CLAUDE_MODEL=sonnet\|haiku` | No API key at all |
| `cli` | Set `AI_CLI_COMMAND` with a `{prompt}` token, e.g. `AI_CLI_COMMAND='gemini -p {prompt}'` or `codex exec {prompt}` | Any other CLI assistant |
| `none` | Nothing to set up — no LLM is called at all | Instant, free, fully offline: the top database match is returned directly (reasons are templated; needs the dish catalog built) |

### Enable restaurant search (optional)

The Eat Out tab needs a `GOOGLE_API_KEY` with the **Places API (New)** — the *legacy* Places API is retired for new Google projects:

1. [Google Cloud Console → APIs & Services → Library](https://console.cloud.google.com/apis/library) → enable **"Places API (New)"**
2. If your API key has *API restrictions*, add Places API (New) to its allowed list

Cook / Fridge / Plan work fine without this.

### Build your dish catalog (recommended, one-time)

```bash
python3 pipeline_build_db.py
```

Generates `vibe_food.db` — ~180 dishes across 12 cuisine batches (Chinese home-style & restaurant, Japanese, Korean, Thai, Vietnamese, Indian, American, Italian, breakfasts, soups/congees, desserts), each fully tagged. It calls your CLI assistant (default `claude`; takes a few minutes). Re-running adds new dishes and keeps existing ones. Without the catalog the app still works — the AI free-styles instead of picking from the vetted pool.

### Run it

```bash
./start_app.command            # or: uvicorn main:app --port 8000
```

Open **http://localhost:8000**. On macOS you can double-click `start_app.command` in Finder. `start_test_claude.command` starts a second instance on **port 8001** with Claude Code as the provider — both can run at once, sharing the same data.

---

## 📖 Using the app

1. **Set your profile once** (top of the page) — it's saved in your browser:
   - **⚠️ Allergies** — gluten, dairy, egg, nuts, seafood, soy, sesame. *Never* suggested.
   - **🫧 Food sensory** — 🚫 spicy / slimy / mushy / gristly bits / bones / strong smells / mixed textures / wet & saucy / "can't see what's in it", plus ✨ need crunch and 🧠 easy-cooking-only.
   - **🗺️ Eating out** — 🚫 loud places, 🚫 crowds (applies to restaurant search).
2. **🧊 Stock your fridge** — only the name is required; add an expiry date to get "use soon" nudges.
3. **🏠 Cook** — type a craving (or don't), then optionally: **🧊 Prioritise what's in my fridge** (soft boost — fridge dishes rank higher but shopping is still allowed) or **🔒 Only what I can cook right now** (strict — only dishes fully makeable from your fridge, pantry staples like oil/salt/garlic assumed on hand). Hit recommend.
4. **📅 Plan your week** — tap a day → pick *Eat Out / Cook / Buy & Cook*, or **✨ Suggest for me** to auto-fill a dish from your fridge (expiring items first). Need-to-buy ingredients aggregate into a shopping list. After dinner, **✅ Mark as eaten** — used ingredients leave the fridge automatically.
5. **🗺️ Eat Out** — allow location access, type a craving, and get one venue that survived your sensory filters, with a heads-up warning (busy times, cuisine vs. your allergies).

---

## 🔒 Your data stays local

- `app_data.db` — fridge, meal plans, suggestion history (powers the 7-day no-repeat rule)
- `vibe_food.db` — the dish catalog you generated
- Profile — browser localStorage

All gitignored. Nothing leaves your machine except prompts to the AI provider *you* configured.

---

## 🧠 Customizing the sensory taxonomy

The trigger list lives in `pipeline_build_db.py` (`TRIGGERS`), the hard filter in `catalog.py` (`EXCLUDING_TRIGGERS`), and the checkboxes in `index.html`. To add a trigger:

1. Add the tag in all three places
2. Re-audit existing dishes: add it to `NEW_TRIGGERS` in `pipeline_retag.py` and run `python3 pipeline_retag.py`

The original research notes are in `backend/` (bilingual allergen aliases, the ND sensory-trigger table).

---

## 🏗️ Architecture

```
index.html             single-file frontend (vanilla JS, no build step)
main.py                FastAPI backend — serves the frontend + all APIs + AI provider switch
catalog.py             dish search: hard safety filters, then scoring (craving, fridge, variety)
database.py            SQLite: fridge, meal plans, recipe history
pipeline_build_db.py   one-time dish-catalog generator (via your CLI assistant)
pipeline_retag.py      re-audits tags after taxonomy changes
backend/               research: allergen aliases (EN/中文), ND sensory-trigger taxonomy
```

Request flow for a suggestion: profile + craving → `catalog.search()` hard-filters allergens/triggers and scores survivors → top ~10 candidates → AI picks one and writes the reason + sensory tip → dish logged to history so it won't repeat for a week.

---

## 🛠️ Troubleshooting

| Symptom | Cause / fix |
|---|---|
| "AI is napping… 429 quota" | Gemini free-tier quota exhausted — wait for the daily reset, or switch `AI_PROVIDER=claude` / `cli` |
| "Maps not available" on Eat Out | Enable **Places API (New)** and allow it on your key (see setup above) |
| Suggestions feel samey | That's the 7-day no-repeat doing its job — or your catalog is small; re-run `pipeline_build_db.py` |
| `claude` provider errors | Run `claude -p "hi"` in a terminal first — you may need to log in |
| Port already in use | `pkill -f "uvicorn main:app"` then restart |

## ⚠️ If you deploy this publicly

The intended model is self-hosting. If you put the backend on the public internet, **your key/subscription pays for every visitor's AI calls** — add auth and rate limiting first. The frontend targets whatever host serves it; for a split deployment (e.g. GitHub Pages frontend), hardcode `BACKEND_URL` in `index.html` to your own backend.

## Credits

Original hackathon project: [ritazizhu-oss/im_hungry](https://github.com/ritazizhu-oss/im_hungry)
