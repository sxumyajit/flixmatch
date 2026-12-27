"""
Scalable Two-Stage Hybrid AI Movie Recommendation Engine (ReelSense AI).

Architecture (mirrors real production recommenders like Netflix / YouTube):
- Storage: SQLite + FTS5 indexed catalog (`catalog_db.py`) supporting 422 curated
  films up to 500,000+ IMDb/TMDB films.
- Stage 1 (Candidate Retrieval): SQLite aisle filters + on-the-fly `scipy.sparse`
  CSR TF-IDF matrix-vector multiply narrows the entire catalog down to the top
  ~500 candidates in milliseconds — NO giant N x N matrix in RAM!
- Stage 2 (Fine Ranking & Reranking): Runs hybrid Content + Collaborative
  Filtering (computed cleanly over rated seed items), MMR director diversity,
  calibrated match percentages, and human-readable explanations ONLY on those
  ~500 candidates.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse

from catalog_db import DECADE_MAP, CatalogDB

STAGE1_POOL_SIZE = 500

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "has", "have", "he", "her", "his", "i", "in", "into", "is", "it", "its",
    "me", "movie", "movies", "film", "films", "watch", "want", "looking",
    "something", "like", "with", "about", "that", "the", "their", "them",
    "they", "this", "to", "was", "were", "what", "when", "where", "which",
    "who", "will", "would", "can", "could", "show", "recommend", "give",
    "good", "great", "best", "really", "very", "just", "some", "any", "or",
    "of", "on", "out", "over", "she", "him", "we", "our", "your", "you",
    "all", "one", "two", "more", "most", "after", "before", "while", "through",
    "between", "against", "during", "without", "under", "again", "then",
    "once", "here", "there", "been", "being", "than", "only", "also", "feel",
    "feels", "feeling", "vibe", "vibes", "night", "tonight", "mood", "make",
}

VIBE_SYNONYMS: dict[str, list[str]] = {
    "cozy": ["cozy", "comfort", "warm", "wholesome", "gentle", "peaceful", "slice of life", "feel-good", "heartwarming"],
    "comfort": ["cozy", "comfort", "warm", "feel-good", "heartwarming", "rewatchable"],
    "chill": ["cozy", "dreamy", "peaceful", "gentle", "feel-good", "breezy", "slice of life"],
    "relaxing": ["cozy", "peaceful", "dreamy", "feel-good", "gentle", "whimsical"],
    "mind-bending": ["mind-bending", "cerebral", "twisty", "nonlinear", "puzzle", "parallel universe", "simulation", "time loop"],
    "mindblowing": ["mind-bending", "cerebral", "twisty", "twist", "awe-inspiring", "epic"],
    "twist": ["twisty", "twist", "twist ending", "mind-bending", "mystery", "unreliable narrator", "manipulation"],
    "smart": ["clever", "cerebral", "thoughtful", "sharp writing", "dialogue", "puzzle"],
    "cry": ["emotional", "melancholic", "bittersweet", "tearjerker", "heartbreaking", "grief"],
    "sad": ["melancholic", "emotional", "bittersweet", "grief", "heartbreaking", "loneliness"],
    "emotional": ["emotional", "bittersweet", "melancholic", "moving", "heartwarming", "family"],
    "laugh": ["funny", "comedy", "witty", "parody", "dark comedy", "feel-good"],
    "hilarious": ["funny", "comedy", "witty", "absurdist", "parody"],
    "happy": ["feel-good", "uplifting", "joyful", "heartwarming", "inspiring", "cozy"],
    "uplifting": ["inspiring", "feel-good", "hope", "heartwarming", "redemption", "optimistic"],
    "scary": ["horror", "dark", "tense", "dread", "psychological horror", "creatures", "paranoia"],
    "creepy": ["horror", "dark", "atmospheric", "dread", "paranoia", "gothic"],
    "spooky": ["horror", "haunted", "dark", "mystery", "atmospheric", "gothic"],
    "rainy": ["rain", "atmospheric", "noir", "cozy", "melancholic", "monsoon", "mystery"],
    "autumn": ["autumn", "cozy", "mystery", "boarding school", "whodunit", "dark"],
    "summer": ["vacation", "sun", "coming of age", "dreamy", "nostalgic", "road trip"],
    "winter": ["snow", "winter", "christmas", "isolation", "cozy", "alps"],
    "romantic": ["romance", "love", "dreamy", "bittersweet", "longing", "first love", "intimate"],
    "love": ["romance", "love", "love story", "heartwarming", "bittersweet", "dreamy"],
    "date": ["romance", "comedy", "cozy", "stylish", "dreamy", "feel-good"],
    "intense": ["intense", "tense", "adrenaline", "dark", "suspense", "survival"],
    "action": ["action", "adrenaline", "fast paced", "chase", "stunts", "martial arts", "epic"],
    "adrenaline": ["adrenaline", "action", "fast paced", "car chase", "nonstop action", "heist"],
    "heist": ["heist", "crime", "capers", "con artist", "clever", "stylish", "ensemble"],
    "detective": ["detective", "investigation", "mystery", "whodunit", "noir", "procedural", "crime"],
    "noir": ["noir", "neo noir", "detective", "dark", "rain", "los angeles", "atmospheric"],
    "space": ["space", "sci-fi", "aliens", "wormhole", "mars", "cosmos", "first contact"],
    "cyberpunk": ["cyberpunk", "neon", "ai", "dystopia", "simulation", "future", "sci-fi"],
    "ai": ["ai", "artificial intelligence", "robots", "turing test", "consciousness", "technology"],
    "time": ["time loop", "time travel", "time", "nonlinear", "relativity", "sci-fi"],
    "anime": ["anime", "studio ghibli", "japanese cinema", "animation", "hand drawn"],
    "ghibli": ["studio ghibli", "anime", "animation", "whimsical", "cozy", "magic"],
    "family": ["family", "wholesome", "animation", "adventure", "feel-good", "heartwarming"],
    "food": ["food", "cooking", "bakery", "cozy", "feel-good", "paris"],
    "music": ["music", "jazz", "soundtrack", "musical", "drumming", "song"],
    "travel": ["travel", "road trip", "wanderlust", "adventure", "europe", "iceland"],
    "stylish": ["stylish", "neon", "cinematography", "cool", "soundtrack", "visual masterpiece"],
    "foreign": ["world cinema", "korean cinema", "japanese cinema", "french cinema", "indian cinema", "hong kong"],
    "korean": ["korean cinema", "south korea", "korean", "twist", "revenge"],
    "japanese": ["japanese cinema", "japan", "japanese", "anime", "tokyo", "studio ghibli"],
    "indian": ["indian cinema", "india", "hindi", "telugu", "friendship", "mythology"],
    "french": ["french cinema", "france", "french", "paris"],
    "friendship": ["friendship", "best friends", "brotherhood", "found family", "buddy"],
    "revenge": ["revenge", "thriller", "dark", "intense", "betrayal"],
    "survival": ["survival", "isolation", "tension", "nature", "post apocalyptic"],
    "inspiring": ["inspiring", "underdog", "ambition", "hope", "redemption", "true story"],
    "history": ["history", "true story", "biography", "ww2", "ww1", "period drama"],
    "art": ["visual masterpiece", "cinematography", "dreamy", "painting", "creativity", "surreal"],
}

TASTE_PRESETS: dict[str, dict[str, Any]] = {
    "scifi-mindbenders": {
        "name": "Sci-Fi Mind-Benders",
        "description": "Layered realities, time loops, aliens, and cerebral twists",
        "ratings": {
            "inception": 5,
            "arrival": 5,
            "blade-runner-2049": 5,
            "ex-machina": 4,
            "coherence": 5,
            "the-matrix": 4,
            "memento": 5,
        },
    },
    "cozy-feelgood": {
        "name": "Cozy & Feel-Good",
        "description": "Warm comfort watches, whimsical worlds, and pure heart",
        "ratings": {
            "spirited-away": 5,
            "amelie": 5,
            "grand-budapest-hotel": 5,
            "paddington-2": 5,
            "chef": 4,
            "my-neighbor-totoro": 5,
            "the-holdovers": 4,
        },
    },
    "noir-crime": {
        "name": "Dark Crime & Noir",
        "description": "Razor-sharp thrillers, rain-slicked mysteries, and twisty cons",
        "ratings": {
            "se7en": 5,
            "zodiac": 5,
            "parasite": 5,
            "memories-of-murder": 5,
            "no-country-for-old-men": 4,
            "chinatown": 4,
            "prisoners": 5,
        },
    },
    "world-cinema": {
        "name": "World Cinema Gems",
        "description": "Unforgettable stories from Korea, Japan, France, Hong Kong & India",
        "ratings": {
            "in-the-mood-for-love": 5,
            "parasite": 5,
            "city-of-god": 5,
            "oldboy": 4,
            "portrait-of-a-lady-on-fire": 5,
            "tumbbad": 4,
            "perfect-days": 5,
        },
    },
}


def _tokenize(text: str, use_bigrams: bool = True) -> list[str]:
    cleaned = re.sub(r"[^a-z0-9\s\-]", " ", text.lower())
    raw_tokens = [t.strip("-") for t in cleaned.split() if len(t.strip("-")) >= 2]
    tokens = [t for t in raw_tokens if t not in STOPWORDS]
    if not use_bigrams or len(tokens) < 2:
        return tokens
    bigrams = [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
    return tokens + bigrams


def _norm_token(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", val.lower()).strip("_")


class HybridMovieRecommender:
    """Two-stage SQLite FTS5 + scipy.sparse CSR TF-IDF + compact Collaborative Filtering."""

    def __init__(self, data_dir: Path | str | None = None):
        if data_dir is None:
            data_dir = Path(__file__).parent / "data"
        self.data_dir = Path(data_dir)
        self.movies_path = self.data_dir / "movies.json"
        self.tmdb_movies_path = self.data_dir / "movies_tmdb.json"
        self.tmdb_cache_path = self.data_dir / "tmdb_cache.json"
        self.sample_users_path = self.data_dir / "sample_users.json"
        self.state_path = self.data_dir / "user_state.json"

        self.db = CatalogDB(self.data_dir / "catalog.db")

        self.movies: list[dict[str, Any]] = []
        self.movie_by_id: dict[str, dict[str, Any]] = {}
        self.id_to_idx: dict[str, int] = {}
        self.n_movies: int = 0
        self.curated_count: int = 0
        self.synced_count: int = 0
        self.imdb_count: int = 0
        self.quality_priors: np.ndarray = np.array([], dtype=np.float32)

        # Sparse content model (NO dense N x N matrix!)
        self.vocab: dict[str, int] = {}
        self.idf: np.ndarray = np.array([], dtype=np.float32)
        self.tfidf_matrix: sparse.csr_matrix = sparse.csr_matrix((0, 0), dtype=np.float32)
        self.sparse_memory_mb: float = 0.0

        # Compact collaborative filtering model (only covers seed-rated items!)
        self.sample_users: list[dict[str, Any]] = []
        self.cf_movie_ids: list[str] = []
        self.cf_id_to_col: dict[str, int] = {}
        self.seed_matrix: np.ndarray = np.array([], dtype=np.float32)
        self.item_sim_cf: np.ndarray = np.array([], dtype=np.float32)
        self.item_coraters: np.ndarray = np.array([], dtype=np.float32)
        self.item_means: np.ndarray = np.array([], dtype=np.float32)
        self.global_cf_mean: float = 3.5

        self.user_state: dict[str, Any] = self._default_state()
        self.reload_catalog()

    def _title_year_key(self, title: str, year: int | str) -> str:
        return f"{re.sub(r'[^a-z0-9]+', '', title.lower())}:{year}"

    def _load_json_safe(self, path: Path, default: Any) -> Any:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return default
        return default

    def reload_catalog(self, sync_base: bool = True) -> dict[str, Any]:
        """Sync curated/TMDB JSONs into SQLite (preserving IMDb rows), then rebuild sparse & CF indexes."""
        if sync_base:
            curated = self._load_json_safe(self.movies_path, [])
            tmdb_movies = self._load_json_safe(self.tmdb_movies_path, [])
            poster_cache = self._load_json_safe(self.tmdb_cache_path, {})
            self.db.sync_base_sources(curated, tmdb_movies, poster_cache)

        self.movies = self.db.iter_all_movies()
        self.movie_by_id = {m["id"]: m for m in self.movies}
        self.id_to_idx = {m["id"]: i for i, m in enumerate(self.movies)}
        self.n_movies = len(self.movies)

        counts = self.db.get_counts()
        self.curated_count = counts["curated"]
        self.synced_count = counts["tmdb"]
        self.imdb_count = counts["imdb"]

        # Vectorized quality prior (rating + slight vote confidence bonus for IMDb)
        q_vals = np.empty(self.n_movies, dtype=np.float32)
        for i, m in enumerate(self.movies):
            base_q = float(np.clip((m["rating"] - 6.0) / 3.4, 0.0, 1.0))
            votes = int(m.get("votes") or 0)
            if votes > 0:
                pop_boost = float(np.clip(math.log10(votes + 1) / 6.5, 0.0, 1.0))
                q_vals[i] = 0.78 * base_q + 0.22 * pop_boost
            else:
                # Curated/TMDB titles already passed editorial bar
                q_vals[i] = float(np.clip((m["rating"] - 6.6) / 2.8, 0.0, 1.0))
        self.quality_priors = q_vals

        self.sample_users = self._load_json_safe(self.sample_users_path, [])
        self._build_sparse_content_model()
        self._build_compact_collab_model()
        self.user_state = self._load_state()
        return self.get_meta()

    # ------------------------------------------------------------------
    # State Persistence
    # ------------------------------------------------------------------
    def _default_state(self) -> dict[str, Any]:
        return {"ratings": {}, "watchlist": [], "dismissed": []}

    def _load_state(self) -> dict[str, Any]:
        data = self._load_json_safe(self.state_path, {})
        state = self._default_state()
        for mid, score in data.get("ratings", {}).items():
            if mid in self.movie_by_id and 1 <= int(score) <= 5:
                state["ratings"][mid] = int(score)
        state["watchlist"] = [
            mid for mid in data.get("watchlist", []) if mid in self.movie_by_id
        ]
        state["dismissed"] = [
            mid for mid in data.get("dismissed", []) if mid in self.movie_by_id
        ]
        return state

    def _save_state(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.user_state, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Sparse TF-IDF Content Model (NO N x N dense similarity matrix!)
    # ------------------------------------------------------------------
    def _movie_weighted_tokens(self, m: dict[str, Any]) -> Counter[str]:
        counts: Counter[str] = Counter()

        def add_terms(terms: list[str], weight: float) -> None:
            for t in terms:
                if t:
                    counts[t] += weight

        genres = [f"genre_{_norm_token(g)}" for g in m["genres"]]
        genres_plain = [_norm_token(g) for g in m["genres"]]
        add_terms(genres + genres_plain, 3.2)

        moods = [f"mood_{_norm_token(mo)}" for mo in m["moods"]]
        moods_plain = [tok for mo in m["moods"] for tok in _tokenize(mo, use_bigrams=False)]
        add_terms(moods, 3.2)
        add_terms(moods_plain, 1.8)

        # Keep bigrams for rich curated/TMDB docs; skip noisy bigrams on templated IMDb stubs
        use_bg = m.get("source") != "imdb"
        kw_tokens: list[str] = []
        for kw in m["keywords"]:
            kw_tokens.extend(_tokenize(kw, use_bigrams=use_bg))
        add_terms(kw_tokens, 2.2)

        director = m.get("director") or "Unknown"
        if director != "Unknown":
            add_terms([f"dir_{_norm_token(director)}"], 2.6)
            add_terms(_tokenize(director, use_bigrams=False), 1.0)

        for actor in m.get("cast") or []:
            add_terms([f"cast_{_norm_token(actor)}"], 1.4)

        add_terms([f"lang_{_norm_token(m['language'])}"], 1.1)
        add_terms([f"country_{_norm_token(m['country'])}"], 0.9)

        add_terms(_tokenize(m["title"], use_bigrams=False), 1.3)
        if use_bg:
            add_terms(_tokenize(m.get("tagline", ""), use_bigrams=True), 0.9)
            add_terms(_tokenize(m.get("overview", ""), use_bigrams=True), 1.0)
        return counts

    def _build_sparse_content_model(self) -> None:
        if not self.movies:
            self.vocab = {}
            self.idf = np.array([], dtype=np.float32)
            self.tfidf_matrix = sparse.csr_matrix((0, 0), dtype=np.float32)
            self.sparse_memory_mb = 0.0
            return

        doc_counters = [self._movie_weighted_tokens(m) for m in self.movies]
        df: Counter[str] = Counter()
        for c in doc_counters:
            for tok in c.keys():
                df[tok] += 1

        # For large catalogs (>10k), prune ultra-rare singleton typos to keep vocab crisp
        min_df = 2 if self.n_movies > 10000 else 1
        terms = sorted(t for t, freq in df.items() if freq >= min_df)
        self.vocab = {t: i for i, t in enumerate(terms)}
        n_terms = len(terms)

        self.idf = np.array(
            [math.log((1.0 + self.n_movies) / (1.0 + df[t])) + 1.0 for t in terms],
            dtype=np.float32,
        )

        rows: list[int] = []
        cols: list[int] = []
        data: list[float] = []
        for i, c in enumerate(doc_counters):
            for tok, raw_tf in c.items():
                j = self.vocab.get(tok)
                if j is None:
                    continue
                rows.append(i)
                cols.append(j)
                data.append((1.0 + math.log1p(raw_tf)) * float(self.idf[j]))

        mat = sparse.csr_matrix(
            (np.array(data, dtype=np.float32), (np.array(rows, dtype=np.int32), np.array(cols, dtype=np.int32))),
            shape=(self.n_movies, n_terms),
            dtype=np.float32,
        )
        # L2-normalize each movie row in CSR format
        row_norms = np.sqrt(mat.multiply(mat).sum(axis=1)).A1
        row_norms[row_norms == 0] = 1.0
        inv_norms = sparse.diags(1.0 / row_norms, dtype=np.float32)
        self.tfidf_matrix = (inv_norms @ mat).tocsr()

        total_bytes = (
            self.tfidf_matrix.data.nbytes
            + self.tfidf_matrix.indices.nbytes
            + self.tfidf_matrix.indptr.nbytes
        )
        self.sparse_memory_mb = round(total_bytes / (1024 * 1024), 2)

    # ------------------------------------------------------------------
    # Compact Collaborative Filtering (scales independently of catalog size!)
    # ------------------------------------------------------------------
    def _build_compact_collab_model(self) -> None:
        cf_ids = sorted(
            {
                mid
                for u in self.sample_users
                for mid in u.get("ratings", {}).keys()
                if mid in self.movie_by_id
            }
        )
        self.cf_movie_ids = cf_ids
        self.cf_id_to_col = {mid: i for i, mid in enumerate(cf_ids)}
        n_users = len(self.sample_users)
        n_cf = len(cf_ids)

        if n_users == 0 or n_cf == 0:
            self.seed_matrix = np.zeros((0, 0), dtype=np.float32)
            self.item_sim_cf = np.zeros((0, 0), dtype=np.float32)
            self.item_coraters = np.zeros((0, 0), dtype=np.float32)
            self.item_means = np.zeros(0, dtype=np.float32)
            return

        mat = np.zeros((n_users, n_cf), dtype=np.float32)
        for u_idx, u in enumerate(self.sample_users):
            for mid, score in u.get("ratings", {}).items():
                col = self.cf_id_to_col.get(mid)
                if col is not None:
                    mat[u_idx, col] = float(score)
        self.seed_matrix = mat

        rated_mask = mat > 0
        user_counts = rated_mask.sum(axis=1, keepdims=True)
        user_sums = mat.sum(axis=1, keepdims=True)
        user_means = np.divide(
            user_sums, user_counts, out=np.full_like(user_sums, 3.0), where=user_counts > 0
        )

        centered = np.where(rated_mask, mat - user_means, 0.0).astype(np.float32)
        item_counts = rated_mask.sum(axis=0)
        item_sums = mat.sum(axis=0)
        self.item_means = np.divide(
            item_sums, item_counts, out=np.full(n_cf, 3.5, dtype=np.float32), where=item_counts > 0
        )
        self.global_cf_mean = float(np.mean(self.item_means))

        norms = np.linalg.norm(centered, axis=0, keepdims=True)
        norms[norms == 0] = 1.0
        normalized = centered / norms
        raw_sim = normalized.T @ normalized

        mask_f = rated_mask.astype(np.float32)
        coraters = mask_f.T @ mask_f
        shrinkage = coraters / (coraters + 5.0)
        self.item_coraters = coraters
        self.item_sim_cf = np.clip(raw_sim * shrinkage, -1.0, 1.0)
        np.fill_diagonal(self.item_sim_cf, 1.0)

    # ------------------------------------------------------------------
    # Query Encoding & Natural Language Cue Parsing
    # ------------------------------------------------------------------
    def _parse_vibe_query(self, query: str) -> dict[str, Any]:
        q_low = query.lower()
        max_runtime: int | None = None
        min_runtime: int | None = None
        year_range: tuple[int, int] | None = None
        negated_terms: set[str] = set()

        m_under = re.search(r"(?:under|less than|shorter than|max)\s+(\d{2,3})\s*(?:m|min|mins|minutes)?", q_low)
        if m_under:
            max_runtime = int(m_under.group(1))
        elif re.search(r"\b(short|quick|under 2 hours?|tight|breezy|not long)\b", q_low):
            max_runtime = 110 if "under 2" not in q_low else 120
        elif re.search(r"\b(long|epic saga|sweeping|marathon)\b", q_low):
            min_runtime = 140

        decade_match = re.search(r"\b(19[2-9]0|20[0-2]0)s?\b", q_low)
        short_dec = re.search(r"\b([2-9]0)s\b", q_low)
        if decade_match:
            d = int(decade_match.group(1))
            year_range = (d, d + 9)
        elif short_dec:
            d = 1900 + int(short_dec.group(1))
            year_range = (d, d + 9)
        elif re.search(r"\b(classic|old|vintage|retro|golden age)\b", q_low):
            year_range = (1920, 1989)
        elif re.search(r"\b(recent|modern|new|latest)\b", q_low):
            year_range = (2015, 2027)

        for neg_m in re.finditer(r"\b(?:no|not|without|avoid|except|never)\s+([a-z\-]+)", q_low):
            term = neg_m.group(1).strip()
            if term not in {"too", "very", "so", "long", "short", "boring", "a", "an", "the"}:
                negated_terms.add(term)

        base_tokens = _tokenize(query, use_bigrams=True)
        expanded: Counter[str] = Counter()
        for tok in base_tokens:
            if tok in negated_terms:
                continue
            expanded[tok] += 1.6
            if tok in VIBE_SYNONYMS:
                for syn in VIBE_SYNONYMS[tok]:
                    for st in _tokenize(syn, use_bigrams=True):
                        expanded[st] += 0.9
                    expanded[f"mood_{_norm_token(syn)}"] += 1.1
                    expanded[f"genre_{_norm_token(syn)}"] += 1.1

        known_genres = [
            "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime",
            "Documentary", "Drama", "Family", "Fantasy", "History", "Horror",
            "Music", "Musical", "Mystery", "Romance", "Sci-Fi", "Sport",
            "Thriller", "War", "Western",
        ]
        known_moods = [
            "Adrenaline", "Atmospheric", "Awe-Inspiring", "Bittersweet", "Cerebral",
            "Clever", "Cozy", "Dark", "Dreamy", "Emotional", "Epic", "Feel-Good",
            "Funny", "Inspiring", "Intense", "Melancholic", "Mind-Bending", "Noir",
            "Nostalgic", "Stylish", "Tense", "Thoughtful", "Twisty", "Whimsical",
        ]
        matched_genres = [g for g in known_genres if g.lower() in q_low and g.lower() not in negated_terms]
        matched_moods = [mo for mo in known_moods if mo.lower() in q_low and mo.lower() not in negated_terms]
        for g in matched_genres:
            expanded[f"genre_{_norm_token(g)}"] += 2.6
        for mo in matched_moods:
            expanded[f"mood_{_norm_token(mo)}"] += 2.6

        return {
            "tokens": expanded,
            "max_runtime": max_runtime,
            "min_runtime": min_runtime,
            "year_range": year_range,
            "negated_terms": negated_terms,
            "matched_genres": matched_genres,
            "matched_moods": matched_moods,
        }

    def _encode_query_sparse(self, token_weights: Counter[str]) -> np.ndarray:
        vec = np.zeros(len(self.vocab), dtype=np.float32)
        for tok, w in token_weights.items():
            j = self.vocab.get(tok)
            if j is not None:
                vec[j] = float(w) * float(self.idf[j])
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec

    # ------------------------------------------------------------------
    # Scoring Helpers (Sparse CB + Compact CF)
    # ------------------------------------------------------------------
    def _build_user_profile_vec(self, ratings: dict[str, int], watchlist: list[str]) -> tuple[np.ndarray, list[tuple[int, float]]]:
        n_terms = len(self.vocab)
        if (not ratings and not watchlist) or n_terms == 0:
            return np.zeros(n_terms, dtype=np.float32), []

        profile = np.zeros(n_terms, dtype=np.float32)
        pos_items: list[tuple[int, float]] = []
        for mid, r in ratings.items():
            idx = self.id_to_idx.get(mid)
            if idx is None:
                continue
            w = float(r) - 2.8
            row = self.tfidf_matrix.getrow(idx)
            profile[row.indices] += w * row.data
            if r >= 4:
                pos_items.append((idx, float(r) - 2.5))

        for mid in watchlist:
            if mid not in ratings:
                idx = self.id_to_idx.get(mid)
                if idx is not None:
                    row = self.tfidf_matrix.getrow(idx)
                    profile[row.indices] += 0.35 * row.data

        norm = float(np.linalg.norm(profile))
        if norm > 0:
            profile /= norm
        return profile, pos_items

    def _compute_cf_scores_for_candidates(
        self, candidate_indices: list[int], ratings: dict[str, int]
    ) -> tuple[dict[int, float], dict[int, float], list[dict[str, Any]]]:
        """Compute CF scores only for Stage-2 candidates (fast even at 500K catalog scale!)."""
        n_cf = len(self.cf_movie_ids)
        if not ratings or n_cf == 0:
            out_s = {}
            out_c = {}
            for idx in candidate_indices:
                mid = self.movies[idx]["id"]
                col = self.cf_id_to_col.get(mid)
                if col is not None:
                    out_s[idx] = float(np.clip((self.item_means[col] - 2.5) / 2.5, 0.0, 1.0))
                else:
                    out_s[idx] = float(self.quality_priors[idx] * 0.75)
                out_c[idx] = 0.0
            return out_s, out_c, []

        rated_cols = []
        rated_strengths_list = []
        for mid, r in ratings.items():
            col = self.cf_id_to_col.get(mid)
            if col is not None:
                rated_cols.append(col)
                rated_strengths_list.append(float(r) - 3.0)

        rated_strengths = np.array(rated_strengths_list, dtype=np.float32)
        has_contrast = len(set(ratings.values())) > 1 and (len(rated_strengths) > 0 and float(np.min(rated_strengths)) < 0)

        # User-neighbor weights (taste twins)
        u_weights = np.zeros(len(self.sample_users), dtype=np.float32)
        twins: list[dict[str, Any]] = []
        for u_idx, u in enumerate(self.sample_users):
            shared = [mid for mid in ratings if mid in u["ratings"]]
            if not shared:
                continue
            u_vec = np.array([float(ratings[mid]) - 2.8 for mid in shared], dtype=np.float32)
            v_vec = np.array([float(u["ratings"][mid]) - 2.8 for mid in shared], dtype=np.float32)
            denom = float(np.linalg.norm(u_vec) * np.linalg.norm(v_vec))
            if denom > 1e-6:
                sim = float(np.dot(u_vec, v_vec) / denom) * (len(shared) / (len(shared) + 2.5))
                if sim > 0.05:
                    u_weights[u_idx] = sim ** 1.5
                if len(shared) >= 2 and sim > 0.15:
                    label = u["user_id"].split("_", 2)[-1].replace("_", " ").title()
                    twins.append({"profile": label, "similarity": round(sim, 3), "shared": len(shared)})
        twins.sort(key=lambda x: x["similarity"], reverse=True)
        total_u_w = float(u_weights.sum())

        preds: dict[int, float] = {}
        conf: dict[int, float] = {}
        for idx in candidate_indices:
            mid = self.movies[idx]["id"]
            col = self.cf_id_to_col.get(mid)
            if col is None or not rated_cols:
                # Non-seed movie (e.g. IMDb bulk or newly synced TMDB): soft prior based on quality
                preds[idx] = 2.8 + float(self.quality_priors[idx]) * 1.15
                conf[idx] = 0.0
                continue

            signed_sims = self.item_sim_cf[col, rated_cols]
            item_bias = float(self.item_means[col] - self.global_cf_mean)
            if has_contrast:
                denom = float(np.sum(np.abs(signed_sims))) + 0.4
                dev = float(np.dot(signed_sims, rated_strengths) / denom)
                ib_score = 3.2 + dev * 1.4 + item_bias * 0.2
            else:
                love_w = np.clip(rated_strengths, 0.25, 2.0)
                weighted_signed_sim = float(np.dot(signed_sims, love_w) / (np.sum(love_w) + 1e-6))
                ib_score = 3.0 + weighted_signed_sim * 5.2 + item_bias * 0.2

            if total_u_w > 1e-4:
                watched = self.seed_matrix[:, col] > 0
                w_j = u_weights[watched]
                denom_j = float(w_j.sum())
                if denom_j > 1e-4:
                    raw_ub = float(np.dot(w_j, self.seed_matrix[watched, col]) / denom_j)
                    shrink = denom_j / (denom_j + 0.35)
                    ub_score = shrink * raw_ub + (1.0 - shrink) * self.item_means[col]
                else:
                    ub_score = float(self.item_means[col])
                preds[idx] = 0.62 * ib_score + 0.38 * ub_score
            else:
                preds[idx] = ib_score

            pos_mass = float(np.sum(np.clip(signed_sims, 0.0, 1.0)))
            conf[idx] = float(np.clip(pos_mass / (len(rated_cols) * 0.22 + 0.5), 0.0, 1.0))

        # Normalize smoothly across candidate pool
        vals = np.array(list(preds.values()), dtype=np.float32) if preds else np.array([3.0], dtype=np.float32)
        lo_p = float(np.percentile(vals, 5))
        hi_p = float(np.percentile(vals, 99))
        span_p = max(hi_p - lo_p, 0.8)
        scores = {
            idx: float(np.clip((p - lo_p) / (span_p * 1.06), 0.0, 0.99))
            for idx, p in preds.items()
        }
        return scores, conf, twins[:5]

    def _compute_taste_summary(self, ratings: dict[str, int]) -> dict[str, Any]:
        genre_scores: dict[str, list[float]] = defaultdict(list)
        mood_scores: dict[str, list[float]] = defaultdict(list)
        dir_scores: dict[str, list[float]] = defaultdict(list)
        decade_counts: Counter[str] = Counter()

        for mid, r in ratings.items():
            m = self.movie_by_id.get(mid)
            if not m:
                continue
            for g in m["genres"]:
                genre_scores[g].append(float(r))
            for mo in m["moods"]:
                mood_scores[mo].append(float(r))
            if m.get("director") and m["director"] != "Unknown":
                dir_scores[m["director"]].append(float(r))
            dec = f"{(m['year'] // 10) * 10}s"
            decade_counts[dec] += 1

        def rank_dict(d: dict[str, list[float]], limit: int) -> list[dict[str, Any]]:
            items = []
            for k, vals in d.items():
                avg = sum(vals) / len(vals)
                strength = (avg - 2.0) * math.log1p(len(vals))
                items.append({"name": k, "avg_rating": round(avg, 2), "count": len(vals), "strength": round(strength, 3)})
            items.sort(key=lambda x: (x["strength"], x["avg_rating"], x["count"]), reverse=True)
            return items[:limit]

        return {
            "top_genres": rank_dict(genre_scores, 8),
            "top_moods": rank_dict(mood_scores, 8),
            "top_directors": rank_dict(dir_scores, 6),
            "decades": [{"name": k, "count": v} for k, v in sorted(decade_counts.items())],
        }

    def _anchors_for_candidate(self, idx: int, pos_items: list[tuple[int, float]]) -> list[str]:
        if not pos_items:
            return []
        p_indices = [p_idx for p_idx, _ in pos_items if p_idx != idx]
        if not p_indices:
            return []
        row = self.tfidf_matrix.getrow(idx)
        sims = (self.tfidf_matrix[p_indices] @ row.T).toarray().ravel()
        contribs = []
        pos_w_map = dict(pos_items)
        for p_idx, sim in zip(p_indices, sims):
            if sim > 0.14:
                contribs.append((self.movies[p_idx]["title"], float(sim) * pos_w_map[p_idx]))
        contribs.sort(key=lambda x: x[1], reverse=True)
        return [t for t, _ in contribs[:2]]

    def _build_explanation(
        self,
        m: dict[str, Any],
        idx: int,
        pos_items: list[tuple[int, float]],
        taste: dict[str, Any],
        cb_score: float,
        cf_score: float,
        cf_conf: float,
        mode: str,
        ratings: dict[str, int],
        query_info: dict[str, Any] | None = None,
    ) -> tuple[list[str], dict[str, Any]]:
        """Build BOTH human-readable reason strings AND structured explanation details."""
        reasons: list[str] = []
        top_genres = {g["name"] for g in taste["top_genres"][:5] if g["avg_rating"] >= 3.5}
        top_moods = {mo["name"] for mo in taste["top_moods"][:5] if mo["avg_rating"] >= 3.5}
        fav_dirs = {d["name"] for d in taste["top_directors"] if d["avg_rating"] >= 4.0}

        shared_genres = [g for g in m["genres"] if g in top_genres]
        shared_moods = [mo for mo in m["moods"] if mo in top_moods]

        # Find shared keywords/themes from the user's positively rated films
        user_kw_counts: Counter[str] = Counter()
        for mid, r in ratings.items():
            if r >= 4:
                rm = self.movie_by_id.get(mid)
                if rm:
                    for kw in rm.get("keywords", []):
                        user_kw_counts[kw.lower()] += 1
        shared_themes = [
            kw for kw in m.get("keywords", [])
            if kw.lower() in user_kw_counts
            and kw.lower() not in {g.lower() for g in m["genres"]}
            and kw.lower() not in {mo.lower() for mo in m["moods"]}
        ][:3]

        anchor_titles = (
            self._anchors_for_candidate(idx, pos_items)
            if mode in ("hybrid", "content") and pos_items
            else []
        )
        dir_match = m.get("director") if (m.get("director") in fav_dirs and mode in ("hybrid", "content")) else ""

        # Sample-profile collaborative summary
        cf_summary = ""
        col = self.cf_id_to_col.get(m["id"])
        if col is not None and mode in ("hybrid", "collaborative"):
            n_raters = int((self.seed_matrix[:, col] > 0).sum())
            avg_seed = round(float(self.item_means[col]), 1)
            if cf_score >= 0.62 and cf_conf >= 0.15:
                cf_summary = f"Liked by similar sample seed profiles (avg {avg_seed}/5 across {n_raters} profiles)"
            elif n_raters > 0 and mode == "collaborative":
                cf_summary = f"Avg {avg_seed}/5 across {n_raters} synthetic seed profiles"

        # Assemble concise human-readable reasons
        if query_info:
            mg = [g for g in m["genres"] if g in query_info["matched_genres"]]
            mm = [mo for mo in m["moods"] if mo in query_info["matched_moods"]]
            if mm or mg:
                reasons.append(f"Fits your vibe: {' · '.join(mm[:2] + mg[:2])}")
            elif query_info.get("max_runtime") and m["runtime"] <= query_info["max_runtime"]:
                reasons.append(f"Tight {m['runtime']} min runtime")

        if anchor_titles:
            reasons.append(
                f"Similar to {anchor_titles[0]}"
                if len(anchor_titles) == 1
                else f"Similar to {anchor_titles[0]} & {anchor_titles[1]}"
            )
        if shared_genres:
            reasons.append(f"Shared genre: {' · '.join(shared_genres[:2])}")
        if shared_themes:
            reasons.append(f"Similar themes: {', '.join(shared_themes[:2])}")
        elif shared_moods:
            reasons.append(f"Matches mood: {' · '.join(shared_moods[:2])}")
        if dir_match:
            reasons.append(f"Director you enjoy: {dir_match}")
        if cf_summary and (cf_score >= 0.62 or mode == "collaborative"):
            reasons.append("Popular with similar sample profiles")

        if not reasons:
            if m["rating"] >= 8.4:
                reasons.append(f"Highly rated classic ({m['rating']}/10)")
            else:
                reasons.append(f"{' · '.join(m['moods'][:2])} standout ({m['rating']}/10)")

        summary_chips: list[str] = []
        if shared_genres:
            summary_chips.append(f"Genre: {shared_genres[0]}")
        if shared_themes:
            summary_chips.append(f"Theme: {shared_themes[0]}")
        elif shared_moods:
            summary_chips.append(f"Mood: {shared_moods[0]}")
        if anchor_titles:
            summary_chips.append(f"Like {anchor_titles[0]}")
        elif cf_summary and cf_score >= 0.62:
            summary_chips.append("Similar sample profiles")

        explanation = {
            "shared_genres": shared_genres[:3],
            "shared_moods": shared_moods[:3],
            "shared_themes": shared_themes[:3],
            "anchor_movies": anchor_titles,
            "director_match": dir_match,
            "cf_summary": cf_summary,
            "chips": summary_chips[:3],
        }
        return reasons[:4], explanation

    def get_onboarding_movies(self) -> list[dict[str, Any]]:
        """Curated 12 diverse iconic films for interactive first-time taste onboarding."""
        starter_ids = [
            "inception",
            "spirited-away",
            "parasite",
            "the-dark-knight",
            "la-la-land",
            "grand-budapest-hotel",
            "se7en",
            "interstellar",
            "get-out",
            "knives-out",
            "in-the-mood-for-love",
            "paddington-2",
        ]
        out = []
        for mid in starter_ids:
            m = self.movie_by_id.get(mid)
            if m:
                out.append(self._serialize_movie(m))
        return out

    def _serialize_movie(self, m: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
        mid = m["id"]
        out = dict(m)
        out["user_rating"] = self.user_state["ratings"].get(mid)
        out["in_watchlist"] = mid in self.user_state["watchlist"]
        out["dismissed"] = mid in self.user_state["dismissed"]
        if extra:
            out.update(extra)
        return out

    # ------------------------------------------------------------------
    # Public API Methods
    # ------------------------------------------------------------------
    def get_meta(self) -> dict[str, Any]:
        genres = sorted({g for m in self.movies for g in m["genres"]})
        moods = sorted({mo for m in self.movies for mo in m["moods"]})
        decades = sorted({f"{(m['year'] // 10) * 10}s" for m in self.movies})
        languages = sorted({m["language"] for m in self.movies})
        counts = self.db.get_counts()
        return {
            "total_movies": self.n_movies,
            "curated_movies": self.curated_count,
            "tmdb_synced_movies": self.synced_count,
            "imdb_movies": self.imdb_count,
            "movies_only": counts["movies_only"],
            "series_count": counts["series_count"],
            "movies_with_posters": counts["with_posters"],
            "total_seed_users": len(self.sample_users),
            "total_seed_ratings": int((self.seed_matrix > 0).sum()) if self.seed_matrix.size else 0,
            "vocab_size": len(self.vocab),
            "sparse_nnz": int(self.tfidf_matrix.nnz),
            "sparse_memory_mb": self.sparse_memory_mb,
            "db_size_mb": counts["db_size_mb"],
            "fts_enabled": counts["fts_enabled"],
            "stage1_pool_size": STAGE1_POOL_SIZE,
            "index_mode": "sparse_csr",
            "genres": genres,
            "moods": moods,
            "decades": decades,
            "languages": languages,
            "data_transparency": {
                "curated_count": self.curated_count,
                "imdb_count": self.imdb_count,
                "seed_profiles_count": len(self.sample_users),
                "seed_profiles_note": "Collaborative filtering uses 75 synthetic sample taste profiles (~7,484 generated ratings), not real FlixMatch user accounts.",
            },
            "presets": [
                {"id": k, "name": v["name"], "description": v["description"], "count": len(v["ratings"])}
                for k, v in TASTE_PRESETS.items()
            ],
        }

    def list_movies(
        self,
        search: str = "",
        genre: str = "",
        mood: str = "",
        decade: str = "",
        language: str = "",
        source: str = "",
        media_type: str = "",
        min_rating: float = 0.0,
        sort_by: str = "rating",
        limit: int = 48,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        total, rows = self.db.query_movies(
            search=search,
            genre=genre,
            mood=mood,
            decade=decade,
            language=language,
            source=source,
            media_type=media_type,
            min_rating=min_rating,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        return total, [self._serialize_movie(m) for m in rows]

    def get_movie_detail(self, movie_id: str) -> dict[str, Any] | None:
        m = self.movie_by_id.get(movie_id)
        if not m:
            return None
        similar = self.get_similar_movies(movie_id, limit=8)
        detail = self._serialize_movie(m, {"similar": similar})
        col = self.cf_id_to_col.get(movie_id)
        if col is not None:
            detail["community_avg"] = round(float(self.item_means[col]), 2)
            detail["community_ratings_count"] = int((self.seed_matrix[:, col] > 0).sum())
        else:
            detail["community_avg"] = round(m["rating"] / 2.0, 2)
            detail["community_ratings_count"] = int(m.get("votes") or 0)
        return detail

    def get_similar_movies(self, movie_id: str, limit: int = 8) -> list[dict[str, Any]]:
        """On-demand sparse cosine similarity — ZERO N x N matrix stored!"""
        idx = self.id_to_idx.get(movie_id)
        if idx is None or self.n_movies <= 1:
            return []
        src = self.movies[idx]
        src_row = self.tfidf_matrix.getrow(idx)
        cb_all = (self.tfidf_matrix @ src_row.T).toarray().ravel()
        cb_all[idx] = -1.0

        # Stage 1: grab top 40 content neighbors via argpartition (O(N))
        k = min(40, self.n_movies - 1)
        top_idx = np.argpartition(cb_all, -k)[-k:]
        src_col = self.cf_id_to_col.get(movie_id)

        scored = []
        for j in top_idx:
            j = int(j)
            if j == idx:
                continue
            cb = float(np.clip(cb_all[j], 0.0, 1.0))
            cand = self.movies[j]
            cand_col = self.cf_id_to_col.get(cand["id"])
            if src_col is not None and cand_col is not None:
                cf = float(np.clip((self.item_sim_cf[src_col, cand_col] + 1.0) / 2.0, 0.0, 1.0))
                corate_w = float(np.clip(self.item_coraters[src_col, cand_col] / 12.0, 0.0, 1.0))
                hybrid = (0.72 * cb) + (0.28 * cf * corate_w) + 0.08 * float(self.quality_priors[j])
            else:
                cf = 0.0
                hybrid = (0.88 * cb) + 0.12 * float(self.quality_priors[j])
            scored.append((j, hybrid, cb, cf))

        scored.sort(key=lambda x: x[1], reverse=True)
        out = []
        for j, h, cb, cf in scored[:limit]:
            cand = self.movies[j]
            shared_g = [g for g in cand["genres"] if g in src["genres"]]
            shared_mo = [mo for mo in cand["moods"] if mo in src["moods"]]
            reason_parts = (shared_mo[:1] + shared_g[:2]) or [cand["director"]]
            match_pct = int(np.clip(round(58 + h * 46), 60, 99))
            out.append(self._serialize_movie(cand, {
                "match_percent": match_pct,
                "reasons": [f"Shared: {' · '.join(reason_parts)}"],
                "score_breakdown": {"content": round(cb, 3), "collaborative": round(cf, 3)},
            }))
        return out

    def recommend(
        self,
        mode: str = "hybrid",
        content_weight: float = 0.55,
        collab_weight: float = 0.35,
        quality_weight: float = 0.10,
        genre: str = "",
        mood: str = "",
        decade: str = "",
        max_runtime: int | None = None,
        min_rating: float = 0.0,
        source: str = "",
        media_type: str = "",
        exclude_watched: bool = True,
        limit: int = 18,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        ratings = self.user_state["ratings"]
        watchlist = self.user_state["watchlist"]
        dismissed = set(self.user_state["dismissed"])
        taste = self._compute_taste_summary(ratings)

        # Configure weights
        if mode == "content":
            w_cb, w_cf, w_q = 0.88, 0.0, 0.12
        elif mode == "collaborative":
            w_cb, w_cf, w_q = 0.0, 0.88, 0.12
        else:
            total_w = max(content_weight + collab_weight + quality_weight, 1e-6)
            w_cb = content_weight / total_w
            w_cf = collab_weight / total_w
            w_q = quality_weight / total_w

        cold_start = len(ratings) == 0
        if cold_start:
            w_cb, w_cf, w_q = 0.15, 0.25, 0.60

        # ---- STAGE 1: SQLite aisle filter + sparse neighborhood retrieval ----
        filtered_ids = self.db.filter_movie_ids(
            genre=genre,
            mood=mood,
            decade=decade,
            source=source,
            media_type=media_type,
            max_runtime=max_runtime,
            min_rating=min_rating,
        )
        filtered_indices = [
            self.id_to_idx[mid]
            for mid in filtered_ids
            if mid in self.id_to_idx
            and mid not in dismissed
            and (not exclude_watched or mid not in ratings)
        ]

        user_vec, pos_items = self._build_user_profile_vec(ratings, watchlist)
        has_profile_vec = float(np.linalg.norm(user_vec)) > 0

        if filtered_indices:
            idx_arr = np.array(filtered_indices, dtype=np.int32)
            if has_profile_vec:
                raw_cb = self.tfidf_matrix[idx_arr] @ user_vec
                pos_max = float(max(raw_cb.max(), 0.25))
                cb_arr = np.clip((raw_cb + 0.12) / (pos_max + 0.12), 0.0, 1.0)
            else:
                raw_cb = np.zeros(len(filtered_indices), dtype=np.float32)
                cb_arr = np.zeros(len(filtered_indices), dtype=np.float32)

            if len(filtered_indices) > STAGE1_POOL_SIZE:
                # Take union of top content neighbors, top quality films, and CF-tracked seeds
                q_arr = self.quality_priors[idx_arr]
                fast_score = (w_cb * cb_arr) + ((w_q + w_cf) * q_arr)
                half = STAGE1_POOL_SIZE // 2
                top_fast = np.argpartition(fast_score, -half)[-half:]
                top_cb = np.argpartition(cb_arr, -half)[-half:] if has_profile_vec else np.array([], dtype=np.int32)
                if mode == "collaborative":
                    # In pure CF mode, always include every filtered seed-rated item
                    chosen_pos = {
                        pos for pos, g_idx in enumerate(filtered_indices)
                        if self.movies[g_idx]["id"] in self.cf_id_to_col
                    }
                    if not chosen_pos:
                        chosen_pos = set(top_fast.tolist())
                else:
                    chosen_pos = set(top_fast.tolist()) | set(top_cb.tolist())
                    if mode == "hybrid":
                        for pos, g_idx in enumerate(filtered_indices):
                            if self.movies[g_idx]["id"] in self.cf_id_to_col and len(chosen_pos) < STAGE1_POOL_SIZE + 80:
                                chosen_pos.add(pos)
                pool_pos = list(chosen_pos)
            else:
                pool_pos = list(range(len(filtered_indices)))

            pool_indices = [filtered_indices[p] for p in pool_pos]
            cb_map = {filtered_indices[p]: float(cb_arr[p]) for p in pool_pos}
        else:
            pool_indices = []
            cb_map = {}

        # ---- STAGE 2: Fine hybrid ranking ONLY on Stage-1 candidate pool ----
        cf_map, cf_conf_map, twins = self._compute_cf_scores_for_candidates(pool_indices, ratings)
        candidates: list[dict[str, Any]] = []
        for idx in pool_indices:
            cb = cb_map[idx]
            cf = cf_map[idx]
            q = float(self.quality_priors[idx])
            combined = float(w_cb * cb + w_cf * cf + w_q * q)
            candidates.append({
                "idx": idx,
                "movie": self.movies[idx],
                "combined": combined,
                "cb": cb,
                "cf": cf,
                "cf_conf": cf_conf_map[idx],
                "q": q,
            })

        candidates.sort(key=lambda x: x["combined"], reverse=True)
        selected: list[dict[str, Any]] = []
        director_counts: Counter[str] = Counter()
        remaining = list(candidates)
        while remaining and len(selected) < limit:
            best_pos = 0
            best_adj = -1e9
            window = min(len(remaining), 20)
            for pos in range(window):
                c = remaining[pos]
                director = c["movie"].get("director", "Unknown")
                d_pen = director_counts[director] * 0.045 if director != "Unknown" else 0.0
                adj = c["combined"] - d_pen
                if adj > best_adj:
                    best_adj = adj
                    best_pos = pos
            chosen = remaining.pop(best_pos)
            d_name = chosen["movie"].get("director", "Unknown")
            if d_name != "Unknown":
                director_counts[d_name] += 1
            selected.append(chosen)

        raw_vals = [c["combined"] for c in selected]
        hi = max(raw_vals) if raw_vals else 1.0
        lo = min(raw_vals) if raw_vals else 0.0
        span = max(hi - lo, 0.12)

        results = []
        for c in selected:
            m = c["movie"]
            idx = c["idx"]
            rel = (c["combined"] - lo) / span
            if cold_start:
                match_pct = int(np.clip(round(78 + rel * 16), 74, 96))
            else:
                match_pct = int(np.clip(round(62 + c["combined"] * 30 + rel * 8), 60, 99))
            reasons, explanation = self._build_explanation(
                m, idx, pos_items, taste, c["cb"], c["cf"], c["cf_conf"], mode, ratings
            )
            results.append(self._serialize_movie(m, {
                "match_percent": match_pct,
                "score": round(c["combined"], 4),
                "reasons": reasons,
                "explanation": explanation,
                "score_breakdown": {
                    "content": round(c["cb"], 3),
                    "collaborative": round(c["cf"], 3),
                    "quality": round(c["q"], 3),
                },
            }))

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "mode": mode,
            "cold_start": cold_start,
            "weights": {"content": round(w_cb, 2), "collaborative": round(w_cf, 2), "quality": round(w_q, 2)},
            "taste_twins": twins,
            "total_candidates": len(filtered_indices),
            "pipeline": {
                "stage1_total": self.n_movies,
                "stage1_filtered": len(filtered_indices),
                "stage2_candidates": len(pool_indices),
                "final_returned": len(results),
                "elapsed_ms": elapsed_ms,
                "index_mode": "sparse_csr",
                "sparse_memory_mb": self.sparse_memory_mb,
            },
            "results": results,
        }

    def search_vibe(self, query: str, limit: int = 12) -> dict[str, Any]:
        t0 = time.perf_counter()
        q_clean = query.strip()
        if not q_clean:
            return {"query": "", "parsed": {}, "pipeline": {}, "results": []}

        parsed = self._parse_vibe_query(q_clean)
        q_vec = self._encode_query_sparse(parsed["tokens"])
        has_vec = float(np.linalg.norm(q_vec)) > 0

        dismissed = set(self.user_state["dismissed"])
        # Stage 1: sparse vector multiply across all N movies (super fast CSR dot product!)
        sim_all = (self.tfidf_matrix @ q_vec) if has_vec else np.zeros(self.n_movies, dtype=np.float32)

        # Pick top candidate pool before Stage 2 constraint/personalization reranking
        if self.n_movies > STAGE1_POOL_SIZE:
            # Blend vibe similarity with title hit check & quality
            pool_idx_set = set(np.argpartition(sim_all, -STAGE1_POOL_SIZE)[-STAGE1_POOL_SIZE:].tolist())
            q_low = q_clean.lower()
            # Also pull exact title matches via SQLite FTS5
            for mid in self.db.filter_movie_ids(search=q_clean)[:60]:
                idx = self.id_to_idx.get(mid)
                if idx is not None:
                    pool_idx_set.add(idx)
            # And top matches satisfying explicit runtime/decade hints
            if parsed["max_runtime"] or parsed["year_range"]:
                extra_ids = self.db.filter_movie_ids(
                    max_runtime=parsed["max_runtime"],
                    min_runtime=parsed["min_runtime"],
                    year_range=parsed["year_range"],
                )
                extra_indices = [self.id_to_idx[mid] for mid in extra_ids if mid in self.id_to_idx]
                if extra_indices:
                    e_arr = np.array(extra_indices, dtype=np.int32)
                    e_sims = sim_all[e_arr]
                    k_e = min(200, len(extra_indices))
                    for p in np.argpartition(e_sims, -k_e)[-k_e:]:
                        pool_idx_set.add(int(e_arr[p]))
            pool_indices = [i for i in pool_idx_set if self.movies[i]["id"] not in dismissed]
        else:
            pool_indices = [i for i in range(self.n_movies) if self.movies[i]["id"] not in dismissed]

        ratings = self.user_state["ratings"]
        watchlist = self.user_state["watchlist"]
        taste = self._compute_taste_summary(ratings)
        user_vec, pos_items = self._build_user_profile_vec(ratings, watchlist)
        has_user = float(np.linalg.norm(user_vec)) > 0
        cf_map, cf_conf_map, _ = self._compute_cf_scores_for_candidates(pool_indices, ratings)

        cb_user_map: dict[int, float] = {}
        if has_user and pool_indices:
            p_arr = np.array(pool_indices, dtype=np.int32)
            raw_u = self.tfidf_matrix[p_arr] @ user_vec
            pos_max = float(max(raw_u.max(), 0.25))
            u_norm = np.clip((raw_u + 0.12) / (pos_max + 0.12), 0.0, 1.0)
            cb_user_map = {pool_indices[k]: float(u_norm[k]) for k in range(len(pool_indices))}

        q_low = q_clean.lower()
        scored: list[dict[str, Any]] = []
        for idx in pool_indices:
            m = self.movies[idx]
            m_tags = {g.lower() for g in m["genres"]} | {mo.lower() for mo in m["moods"]}
            if any(
                neg in m_tags or any(neg in kw.lower() for kw in m["keywords"])
                for neg in parsed["negated_terms"]
            ):
                continue

            constraint_adj = 0.0
            if parsed["max_runtime"]:
                constraint_adj += 0.14 if m["runtime"] <= parsed["max_runtime"] else -0.25
            if parsed["min_runtime"]:
                constraint_adj += 0.12 if m["runtime"] >= parsed["min_runtime"] else -0.18
            if parsed["year_range"]:
                lo_y, hi_y = parsed["year_range"]
                constraint_adj += 0.16 if (lo_y <= m["year"] <= hi_y) else -0.22

            g_hits = sum(1 for g in m["genres"] if g in parsed["matched_genres"])
            mo_hits = sum(1 for mo in m["moods"] if mo in parsed["matched_moods"])
            tag_boost = g_hits * 0.12 + mo_hits * 0.13
            title_boost = 0.35 if q_low in m["title"].lower() else 0.0

            q_score = float(sim_all[idx]) + tag_boost + title_boost + constraint_adj
            q_part = float(np.clip(q_score, 0.0, 1.2))
            cb_u = cb_user_map.get(idx, 0.0)
            cf_u = cf_map.get(idx, 0.0)
            personal = (0.65 * cb_u + 0.35 * cf_u) if ratings else 0.0
            qual = float(self.quality_priors[idx])

            combined = (0.72 * q_part) + (0.18 * personal) + (0.10 * qual)
            scored.append({
                "idx": idx,
                "movie": m,
                "combined": combined,
                "q_sim": float(np.clip(float(sim_all[idx]) + tag_boost, 0.0, 1.0)),
                "cb": cb_u,
                "cf": cf_u,
                "cf_conf": cf_conf_map.get(idx, 0.0),
                "qual": qual,
            })

        scored.sort(key=lambda x: x["combined"], reverse=True)
        top = scored[:limit]
        hi = max((c["combined"] for c in top), default=1.0)
        lo = min((c["combined"] for c in top), default=0.0)
        span = max(hi - lo, 0.15)

        results = []
        for c in top:
            rel = (c["combined"] - lo) / span
            match_pct = int(np.clip(round(68 + rel * 29), 64, 99))
            reasons, explanation = self._build_explanation(
                c["movie"], c["idx"], pos_items, taste, c["cb"], c["cf"], c["cf_conf"],
                mode="hybrid", ratings=ratings, query_info=parsed,
            )
            results.append(self._serialize_movie(c["movie"], {
                "match_percent": match_pct,
                "score": round(c["combined"], 4),
                "reasons": reasons,
                "explanation": explanation,
                "score_breakdown": {
                    "query": round(c["q_sim"], 3),
                    "content": round(c["cb"], 3),
                    "collaborative": round(c["cf"], 3),
                    "quality": round(c["qual"], 3),
                },
            }))

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": q_clean,
            "parsed": {
                "matched_genres": parsed["matched_genres"],
                "matched_moods": parsed["matched_moods"],
                "max_runtime": parsed["max_runtime"],
                "min_runtime": parsed["min_runtime"],
                "year_range": list(parsed["year_range"]) if parsed["year_range"] else None,
                "negated": sorted(parsed["negated_terms"]),
            },
            "pipeline": {
                "stage1_total": self.n_movies,
                "stage1_filtered": len(pool_indices),
                "stage2_candidates": len(scored),
                "final_returned": len(results),
                "elapsed_ms": elapsed_ms,
                "index_mode": "sparse_csr",
                "sparse_memory_mb": self.sparse_memory_mb,
            },
            "results": results,
        }

    # ------------------------------------------------------------------
    # User Feedback Mutations
    # ------------------------------------------------------------------
    def rate_movie(self, movie_id: str, rating: int) -> dict[str, Any]:
        if movie_id not in self.movie_by_id:
            raise KeyError(f"Unknown movie_id: {movie_id}")
        if not (1 <= rating <= 5):
            raise ValueError("Rating must be between 1 and 5")
        self.user_state["ratings"][movie_id] = int(rating)
        if movie_id in self.user_state["dismissed"]:
            self.user_state["dismissed"].remove(movie_id)
        self._save_state()
        return self.get_profile()

    def unrate_movie(self, movie_id: str) -> dict[str, Any]:
        self.user_state["ratings"].pop(movie_id, None)
        self._save_state()
        return self.get_profile()

    def toggle_watchlist(self, movie_id: str, add: bool) -> dict[str, Any]:
        if movie_id not in self.movie_by_id:
            raise KeyError(f"Unknown movie_id: {movie_id}")
        wl = self.user_state["watchlist"]
        if add and movie_id not in wl:
            wl.append(movie_id)
        elif not add and movie_id in wl:
            wl.remove(movie_id)
        self._save_state()
        return self.get_profile()

    def dismiss_movie(self, movie_id: str) -> dict[str, Any]:
        if movie_id not in self.movie_by_id:
            raise KeyError(f"Unknown movie_id: {movie_id}")
        if movie_id not in self.user_state["dismissed"]:
            self.user_state["dismissed"].append(movie_id)
        self._save_state()
        return self.get_profile()

    def apply_preset(self, preset_id: str) -> dict[str, Any]:
        preset = TASTE_PRESETS.get(preset_id)
        if not preset:
            raise KeyError(f"Unknown preset_id: {preset_id}")
        self.user_state["ratings"] = dict(preset["ratings"])
        self.user_state["dismissed"] = []
        self._save_state()
        return self.get_profile()

    def reset_state(self) -> dict[str, Any]:
        self.user_state = self._default_state()
        self._save_state()
        return self.get_profile()

    def get_profile(self) -> dict[str, Any]:
        ratings = self.user_state["ratings"]
        wl = self.user_state["watchlist"]
        dismissed = self.user_state["dismissed"]
        taste = self._compute_taste_summary(ratings)
        _, _, twins = self._compute_cf_scores_for_candidates([], ratings)

        rated_movies = [
            self._serialize_movie(self.movie_by_id[mid])
            for mid in ratings
            if mid in self.movie_by_id
        ]
        rated_movies.sort(key=lambda x: (x["user_rating"], x["rating"]), reverse=True)

        watchlist_movies = [
            self._serialize_movie(self.movie_by_id[mid])
            for mid in wl
            if mid in self.movie_by_id
        ]
        avg_rating = round(sum(ratings.values()) / len(ratings), 2) if ratings else None
        return {
            "total_rated": len(ratings),
            "avg_rating": avg_rating,
            "watchlist_count": len(watchlist_movies),
            "dismissed_count": len(dismissed),
            "personalization_level": (
                "Starter" if len(ratings) == 0
                else "Warming Up" if len(ratings) < 4
                else "Personalized" if len(ratings) < 8
                else "Dialed In"
            ),
            "taste": taste,
            "taste_twins": twins,
            "rated_movies": rated_movies,
            "watchlist": watchlist_movies,
        }
