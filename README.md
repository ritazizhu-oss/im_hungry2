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
- **A tagged dish catalog.** You generate a local database (~180 dishes, English + 中文) where every dish is tagged with a sensory taxonomy: slimy / mushy / gristly textures, bone-in, skin-on, food-with-eyes, trypophobia, strong smells, **mixed textures**, **wet & saucy**, **hidden ingredients**, spiciness, executive-function load (easy/medium/hard to cook), and **meal role** (full meal / side / dessert).
- **Bilingual.** Switch between English and 中文 with one tap (top-right) — the interface and the AI's replies both follow it.
- **Low decision cost.** One suggestion at a time (with "🔄 Another option" stepping through the AI's top 3), "suggest for me" buttons everywhere, only item names are ever required, no modal dialogs, variety is automatic (nothing repeats within 7 days unless you ask for it).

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

Settings are read from `.env` (via `python-dotenv`) **or** the shell environment; a variable already exported in your shell wins over `.env`. So you can switch provider for a single run without editing anything:

```bash
AI_PROVIDER=claude uvicorn main:app --port 8000
```

After starting, open **http://localhost:8000/health** — the `provider` field shows which AI the server is actually using.

#### Option A — Gemini API (`gemini`, default)

1. Create a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
2. In `.env`:
   ```ini
   GOOGLE_API_KEY=AIza...
   # AI_PROVIDER=gemini   ← default, can be omitted
   ```
3. The app uses the `gemini-flash-latest` model alias. The free tier has a daily quota; when it runs out you'll see a 429 error (see Troubleshooting).

The same key can also power restaurant search (below).

#### Option B — Claude Code CLI (`claude`)

The app runs `claude -p "<prompt>" --model $CLAUDE_MODEL --output-format text` as a subprocess, so anything that makes `claude -p` work in your terminal makes it work here.

1. Install Claude Code ([docs](https://docs.claude.com/en/docs/claude-code/setup)):
   ```bash
   curl -fsSL https://claude.ai/install.sh | bash      # native installer (macOS/Linux)
   # or: npm install -g @anthropic-ai/claude-code      (Node 18+)
   ```
2. Authenticate once — pick one:
   - **Claude subscription (Pro/Max):** run `claude` in a terminal and follow the browser login, then `/exit`.
   - **Anthropic API key (pay-per-use):** get a key from [console.anthropic.com](https://console.anthropic.com/) and `export ANTHROPIC_API_KEY=sk-ant-...` in the shell that starts the app (or put it in `.env`).
3. Check it works non-interactively — this is exactly what the app does:
   ```bash
   claude -p "say hi" --model sonnet --output-format text
   ```
4. In `.env`:
   ```ini
   AI_PROVIDER=claude
   CLAUDE_MODEL=sonnet     # optional: sonnet (default), haiku (faster/cheaper), opus, or a full model ID
   ```

`claude` must be on the `PATH` of the process that starts uvicorn. If you installed it somewhere unusual, check with `which claude`. On macOS, `./start_test_claude.command` is a shortcut that starts a Claude-backed instance on port 8001.

#### Option C — any other CLI assistant (`cli`)

Set `AI_CLI_COMMAND` to a command that takes a prompt and prints the answer to stdout. The literal token `{prompt}` is replaced with the prompt (the command is split shell-style, so the prompt is passed as one argument; no shell quoting needed).

| Tool | Install & log in | `.env` |
|---|---|---|
| [Gemini CLI](https://github.com/google-gemini/gemini-cli) | `npm install -g @google/gemini-cli`, then run `gemini` once to sign in | `AI_CLI_COMMAND=gemini -p {prompt}` |
| [OpenAI Codex CLI](https://github.com/openai/codex) | `npm install -g @openai/codex`, then `codex login` | `AI_CLI_COMMAND=codex exec {prompt}` |
| [Ollama](https://ollama.com) (fully local) | install Ollama, then `ollama pull llama3.2` | `AI_CLI_COMMAND=ollama run llama3.2 {prompt}` |

```ini
AI_PROVIDER=cli
AI_CLI_COMMAND=gemini -p {prompt}
```

Requirements for any CLI: it must run **non-interactively**, exit with code 0, print only the reply to stdout, and finish within **120 seconds**. The app asks for JSON, and small local models sometimes break the format. If suggestions show errors or look garbled, try a larger model. Test your command in a terminal first, e.g. `gemini -p "reply with {\"ok\": true}"`.

#### Option D — no AI (`none`)

```ini
AI_PROVIDER=none
```

No key, no CLI. Build the dish catalog first (below) — the app then returns the top-ranked safe dish/venue directly.

### Enable restaurant search (optional)

The Eat Out tab needs a `GOOGLE_API_KEY` with the **Places API (New)** — the *legacy* Places API is retired for new Google projects:

1. [Google Cloud Console → APIs & Services → Library](https://console.cloud.google.com/apis/library) → enable **"Places API (New)"**
2. If your API key has *API restrictions*, add Places API (New) to its allowed list

Cook / Fridge / Plan work fine without this.

### Build your dish catalog (recommended, one-time)

```bash
python3 pipeline_build_db.py
```

Generates `vibe_food.db` — ~180 dishes across 12 cuisine batches (Chinese home-style & restaurant, Japanese, Korean, Thai, Vietnamese, Indian, American, Italian, breakfasts, soups/congees, desserts), each fully tagged. It always uses the **Claude Code CLI** (set up as in Option B — the catalog builder ignores `AI_PROVIDER`; `CLAUDE_MODEL` picks the model) and takes a few minutes. You can still run the app itself with any provider afterwards. Re-running adds new dishes and keeps existing ones.

**Upgrading an older catalog:** if your `vibe_food.db` was built before Chinese names and meal roles existed, run `python3 pipeline_build_db.py --backfill-only`. It fills in only the missing fields on existing dishes (and missing entries in `ingredient_aliases.json`) and adds no new dishes. Without the catalog the app still works — the AI free-styles instead of picking from the vetted pool.

### Run it

```bash
./start_app.command            # or: uvicorn main:app --port 8000
```

Open **http://localhost:8000**. On macOS you can double-click `start_app.command` in Finder. `start_test_claude.command` starts a second instance on **port 8001** with Claude Code as the provider — both can run at once, sharing the same data.

---

## 📖 Using the app

> 🌐 **English / 中文:** tap the **中文** / **EN** button in the top-right corner to switch the interface language. Your choice is saved in the browser. On first visit the app picks Chinese automatically if your browser language is Chinese.
>
> The AI follows the same setting: reasons, cooking tips, venue warnings and shopping-list items come back in the chosen language, and dish names show the chosen language first (e.g. 西红柿炒鸡蛋 · Tomato and Egg Stir-fry). Two things stay in English: dishes the catalog has no Chinese name for, and the catalog's dish descriptions used in no-AI (`AI_PROVIDER=none`) mode.

1. **Set your profile once** (top of the page) — it's saved in your browser:
   - **⚠️ Allergies** — gluten, dairy, egg, nuts, seafood, soy, sesame. *Never* suggested.
   - **🫧 Food sensory** — 🚫 spicy / slimy / mushy / gristly bits / bones / strong smells / mixed textures / wet & saucy / "can't see what's in it", plus ✨ need crunch and 🧠 easy-cooking-only.
   - **🗺️ Eating out** — 🚫 loud places, 🚫 crowds (applies to restaurant search).
2. **🧊 Stock your fridge** — only the name is required, in English or Chinese (鸡蛋, 大米 and 豆腐 match the catalog's egg, rice and tofu); add an expiry date to get "use soon" nudges. Expired items are never counted as available.
3. **🏠 Cook** — type a craving (or don't), then optionally: **🧊 Prioritise what's in my fridge** (soft boost — fridge dishes rank higher but shopping is still allowed) or **🔒 Only what I can cook right now** (strict — only dishes fully makeable from your fridge, pantry staples like oil/salt/garlic assumed on hand). Hit recommend. You get one dish at a time; **🔄 Another option** shows the AI's next pick (up to 3) instantly. With either fridge option on, only full meals are suggested (no plain congee or egg-drop soup), unless your craving asks for one by name. **📅 Add to plan** puts the dish on a day of your choice (today by default) with its ingredients: what's in your fridge is marked ✅, the rest goes on the shopping list. A day that already has a plan is never overwritten without you tapping **Replace it**.
4. **📅 Plan your week** — tap a day → pick *Eat Out / Cook / Buy & Cook*, or **✨ Suggest for me** to auto-fill a dish from your fridge (expiring items first). *Cook* means everything is already in your fridge; *Buy & Cook* means you'll shop first. Add ingredients yourself in the plan editor: items in your fridge are marked ✅, everything else 🛒 need-to-buy (tap the icon to switch, ✕ to remove), and a Cook day with something to buy becomes Buy & Cook. All need-to-buy items from the week roll up into a shopping list: tap **✅ Bought** and the item goes into your fridge and is marked on hand in your plans, or **✕** to drop it from the list. Adding food in the Fridge tab ticks matching items off the list too, across languages (buying `鸡腿肉` ticks off `鸡肉`). After dinner, **✅ Mark as eaten** — used ingredients leave the fridge automatically.
5. **🗺️ Eat Out** — allow location access, type a craving, and get one venue that survived your sensory filters, with a heads-up warning (busy times, cuisine vs. your allergies).

---

## 🔒 Your data stays local

- `app_data.db` — fridge, meal plans, suggestion history (powers the 7-day no-repeat rule)
- `vibe_food.db` — the dish catalog you generated
- Profile and language choice — browser localStorage

All gitignored. Nothing leaves your machine except prompts to the AI provider *you* configured.

---

## 🧠 Customizing the sensory taxonomy

The trigger list lives in `pipeline_build_db.py` (`TRIGGERS`), the hard filter in `catalog.py` (`EXCLUDING_TRIGGERS`), and the checkboxes in `index.html`. To add a trigger:

1. Add the tag in all three places (in `index.html`, also add its label to both the `en` and `zh` entries of `I18N`)
2. Re-audit existing dishes: add it to `NEW_TRIGGERS` in `pipeline_retag.py` and run `python3 pipeline_retag.py`

The original research notes are in `backend/` (bilingual allergen aliases, the ND sensory-trigger table).

---

## 🏗️ Architecture

```
index.html             single-file frontend (vanilla JS, no build step)
main.py                FastAPI backend — serves the frontend + all APIs + AI provider switch
catalog.py             dish search: hard safety filters, then scoring (craving, fridge, variety)
ingredient_aliases.json  Chinese names for every catalog ingredient (standard shopping-list name first),
                       so a Chinese fridge list matches dishes and Chinese plans get Chinese ingredient names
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
| Fridge items don't seem to count | Names are matched by whole word (`eggs` ≈ `egg`, but `egg` ≠ `eggplant`); Chinese names must be a common name for the ingredient (`鸡蛋`, not `鸡蛋12个`; put the amount in the quantity field). Expired items are skipped |
| Fridge mode suggests plain porridge / thin soups | Your catalog predates meal roles. Run `python3 pipeline_build_db.py --backfill-only` |
| Suggestions feel samey | That's the 7-day no-repeat doing its job — or your catalog is small; re-run `pipeline_build_db.py` |
| `claude` provider errors | Run `claude -p "hi"` in a terminal first — you may need to log in |
| Port already in use | `pkill -f "uvicorn main:app"` then restart |

## ⚠️ If you deploy this publicly

The intended model is self-hosting. If you put the backend on the public internet, **your key/subscription pays for every visitor's AI calls** — add auth and rate limiting first. The frontend targets whatever host serves it; for a split deployment (e.g. GitHub Pages frontend), hardcode `BACKEND_URL` in `index.html` to your own backend.

## Credits

Original hackathon project: [ritazizhu-oss/im_hungry](https://github.com/ritazizhu-oss/im_hungry)
