# FlixMatch — Scalable Hybrid AI Movie Recommender

A portfolio-grade, Netflix-style **Hybrid ML movie recommendation platform** built with **FastAPI**, **SQLite + FTS5**, **`scipy.sparse` CSR matrices**, **NumPy**, and a custom **Canvas2D particle title UI**.

Supports **24,989+ films** (422 curated + optional 10K–100K+ IMDb bulk archive + live OMDb/TMDB search & auto-cached real posters).

---

## Key Features

- **Two-Stage Hybrid Recommendation Engine** (`recommender.py`)
  - **Stage 1 (Candidate Retrieval):** SQLite FTS5 aisle filters + on-the-fly `scipy.sparse` CSR TF-IDF matrix-vector multiply narrows 25K–100K+ films to the top ~500 candidates in milliseconds (~3.4 MB RAM for 25K films — no dense `N × N` matrix!).
  - **Stage 2 (Fine Ranking & Diversity):** Blends Content-Based TF-IDF (55%), Collaborative Filtering (35%), and Rating Quality (10%) with MMR-style director diversity damping.
- **Rich Recommendation Explanations**
  - Every recommended card surfaces structured chips (**shared genre**, **similar theme/mood**, **anchor film you liked**, **sample-profile CF signal**).
  - The detail modal displays full **"Why This Film Was Recommended"** facts plus live Content / Collaborative / Query score bars.
- **Offline Model Evaluation Dashboard** (`evaluate.py` + `/api/evaluation`)
  - Reproducible leave-one-user-out 80/20 holdout evaluation comparing **Rating Baseline**, **Content-Based (TF-IDF)**, **Collaborative Filtering**, and **Hybrid AI** across `Precision@K`, `Recall@K`, `F1@K`, `NDCG@K`, `Hit Rate@K`, and `Catalog Coverage@K` at **K = 5, 10, 20**.
- **Interactive Onboarding Wizard**
  - Rate 3+ diverse starter films (1–5★) and watch your **Top 4 AI Recommendations** update instantaneously side-by-side with `NEW` highlights.
- **Natural Language Vibe Search**
  - Understands moods, runtime hints (`"short"`, `"under 100 min"`), decades (`"90s"`), and negations (`"not horror"`).
- **Live Data Sources & Real Posters**
  - Free **IMDb Non-Commercial bulk import** (`datasets.imdbws.com`, no key needed — auto-runs on fresh clones/deploys).
  - Optional **OMDb** & **TMDB** API support via `.env` (gitignored) for live search across published movies & permanently cached real posters.
- **Cinematic Frontend**
  - Obsidian/crimson/gold Netflix-style layout with hero billboard, Top 10 & horizontal carousels, `Bebas Neue` / `Syne` / `Space Grotesk` typography, 3D hover tilt, and **2,800 deep-space particles that smoothly form and scatter each hovered film's title**.

---

## Offline Model Evaluation (Verified Results)

Evaluated via `python evaluate.py` using a leak-free leave-one-user-out 80/20 holdout split on liked films (`rating >= 4★`, seed `42`, **1,129 held-out likes** across **75 synthetic seed profiles**, **422-film pool**):

| Model | Prec@5 | Rec@5 | F1@5 | NDCG@5 | Hit@5 | Cov@5 |
|---|---:|---:|---:|---:|---:|---:|
| Rating Baseline (Non-Personalized) | 0.061 | 0.019 | 0.029 | 0.060 | 28.0% | 2.6% |
| Content-Based (TF-IDF) | 0.235 | 0.088 | 0.128 | 0.249 | 70.7% | 28.2% |
| Collaborative Filtering (CF) | 0.205 | 0.075 | 0.110 | 0.220 | 68.0% | 27.7% |
| **Hybrid AI (55% CB · 35% CF · 10% Q)** | **0.251** | **0.096** | **0.138** | **0.251** | **78.7%** | 25.6% |

> **Data Transparency:** Collaborative filtering uses **75 synthetic sample seed profiles** (~7,484 generated ratings across the 422 curated films). These are **sample taste archetypes, not actual FlixMatch users**. Content-based TF-IDF adapts directly to your own ratings across the entire local catalog (including IMDb bulk imports).

---

## Quick Start

```powershell
cd C:\Users\Lenovo\.gemini\antigravity\scratch\ai-movie-recommender
python -m pip install -r requirements.txt
# Optional: copy .env.example to .env and add OMDB_API_KEY / TMDB_API_KEY
python main.py
```

Open **http://127.0.0.1:8000** in your browser.

### Run Evaluation & Tests

```powershell
python evaluate.py
python -m pytest -v
```

### Project Structure

- `main.py` — FastAPI server, `/api/rows`, `/api/recommendations`, `/api/evaluation`, `/api/onboarding`, `/api/posters/batch`, `/api/universal/discover`, `/api/library/*`, `/api/omdb/*`, `/api/tmdb/*`
- `recommender.py` — Two-stage sparse CSR TF-IDF + signed item/user CF + structured explanations + vibe search
- `evaluate.py` — Reproducible offline RecSys benchmark (`Precision@K`, `Recall@K`, `F1@K`, `NDCG@K`, `Hit Rate@K`, `Coverage@K`)
- `catalog_db.py` — SQLite WAL + B-tree indexes + FTS5 full-text search
- `imdb_importer.py` — Constant-memory streaming `.tsv.gz` IMDb bulk importer
- `omdb_client.py` / `tmdb_client.py` — Optional live movie search & poster caching
- `static/` — `index.html`, `styles.css`, `app.js`, `velvet.js` (space-particle title engine)
- `tests/test_recommender.py` — Automated pytest suite

> **Attribution:** If you deploy FlixMatch publicly with a TMDB key, include TMDB's notice (*"This product uses the TMDB API but is not endorsed or certified by TMDB."*).
