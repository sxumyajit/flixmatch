"""
Optional TMDB (The Movie Database) integration for ReelSense AI.

Features:
- Works with zero extra Python packages (uses stdlib urllib).
- Supports BOTH TMDB v3 API Keys (?api_key=...) and v4 Read Access Tokens (Bearer ...).
- Reads key from `TMDB_API_KEY` env var or locally persisted `data/config.json`.
- Syncs Popular, Top Rated, or Trending movies into `data/movies_tmdb.json` with
  full credits, runtime, keywords, overview, inferred moods, real posters,
  backdrops, and official YouTube trailer links.
- Upgrades existing built-in 422 movies with real TMDB posters, backdrops, and
  trailers cached in `data/tmdb_cache.json`.
- Gracefully stays dormant offline when no API key is configured.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMG_POSTER = "https://image.tmdb.org/t/p/w500"
TMDB_IMG_BACKDROP = "https://image.tmdb.org/t/p/w1280"

TMDB_GENRE_NORMALIZE = {
    "Science Fiction": "Sci-Fi",
    "TV Movie": "Drama",
    "Western": "Adventure",
}

TMDB_ID_TO_GENRE = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy",
    80: "Crime", 99: "Documentary", 18: "Drama", 10751: "Family",
    14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music",
    9648: "Mystery", 10749: "Romance", 878: "Sci-Fi", 53: "Thriller",
    10752: "War", 37: "Western",
}

GENRE_NAME_TO_TMDB_ID = {
    "Action": 28, "Adventure": 12, "Animation": 16, "Comedy": 35,
    "Crime": 80, "Documentary": 99, "Drama": 18, "Family": 10751,
    "Fantasy": 14, "History": 36, "Horror": 27, "Music": 10402,
    "Mystery": 9648, "Romance": 10749, "Sci-Fi": 878, "Thriller": 53,
    "War": 10752, "Western": 37,
}

LANGUAGE_NAMES = {
    "en": "English", "ko": "Korean", "ja": "Japanese", "fr": "French",
    "es": "Spanish", "hi": "Hindi", "zh": "Mandarin", "cn": "Cantonese",
    "de": "German", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
    "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fa": "Persian",
    "id": "Indonesian", "ta": "Tamil", "te": "Telugu", "bn": "Bengali",
    "ml": "Malayalam", "uk": "Ukrainian", "pl": "Polish", "tr": "Turkish",
    "th": "Thai", "ar": "Arabic", "nl": "Dutch", "el": "Greek",
}

GENRE_DEFAULT_MOODS = {
    "Sci-Fi": ["Cerebral", "Awe-Inspiring"],
    "Thriller": ["Tense", "Dark"],
    "Horror": ["Dark", "Tense"],
    "Mystery": ["Atmospheric", "Clever"],
    "Comedy": ["Funny", "Feel-Good"],
    "Romance": ["Emotional", "Dreamy"],
    "Drama": ["Emotional", "Thoughtful"],
    "Action": ["Adrenaline", "Epic"],
    "Adventure": ["Epic", "Awe-Inspiring"],
    "Animation": ["Whimsical", "Cozy"],
    "Family": ["Cozy", "Feel-Good"],
    "Fantasy": ["Dreamy", "Awe-Inspiring"],
    "Crime": ["Noir", "Tense"],
    "Documentary": ["Thoughtful", "Inspiring"],
    "Biography": ["Inspiring", "Emotional"],
    "History": ["Epic", "Thoughtful"],
    "War": ["Intense", "Epic"],
    "Music": ["Emotional", "Stylish"],
    "Sport": ["Inspiring", "Adrenaline"],
}

GENRE_PALETTES = {
    "Sci-Fi": ["#1b3a5c", "#0a1420", "#5ea8e8"],
    "Horror": ["#3d1e22", "#0f0809", "#e63946"],
    "Comedy": ["#b5652d", "#1c120b", "#f4d35e"],
    "Romance": ["#7a2b3e", "#1a0a10", "#f2a6b3"],
    "Animation": ["#35624a", "#101e17", "#f2cc8f"],
    "Fantasy": ["#3b2c6b", "#110c21", "#e3b257"],
    "Crime": ["#2b3440", "#0c0f14", "#d9a05b"],
    "Action": ["#7a3022", "#170b08", "#f4a261"],
    "Documentary": ["#205363", "#09191f", "#72efdd"],
    "War": ["#4b523d", "#141610", "#d97742"],
    "Music": ["#5b2a6e", "#14091a", "#ffbe0b"],
}

KEYWORD_MOOD_HINTS = {
    "time loop": "Mind-Bending",
    "time travel": "Mind-Bending",
    "dream": "Dreamy",
    "surreal": "Dreamy",
    "twist": "Twisty",
    "heist": "Clever",
    "detective": "Noir",
    "noir": "Noir",
    "cyberpunk": "Stylish",
    "dystopia": "Dark",
    "friendship": "Feel-Good",
    "coming of age": "Bittersweet",
    "grief": "Melancholic",
    "loneliness": "Melancholic",
    "cozy": "Cozy",
    "holiday": "Cozy",
    "christmas": "Cozy",
    "inspirational": "Inspiring",
    "survival": "Intense",
    "space": "Awe-Inspiring",
    "nostalgia": "Nostalgic",
}


def _slugify(title: str, year: int) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "movie"
    return f"tmdb-{base}-{year}" if year else f"tmdb-{base}"


def _norm_title_year(title: str, year: int | str | None) -> str:
    t = re.sub(r"[^a-z0-9]+", "", title.lower())
    return f"{t}:{year or ''}"


class TMDBClient:
    """Lightweight stdlib TMDB API client with local caching & sync."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "config.json"
        self.tmdb_movies_path = self.data_dir / "movies_tmdb.json"
        self.cache_path = self.data_dir / "tmdb_cache.json"
        self.cache: dict[str, dict[str, Any]] = self._load_json(self.cache_path, {})

    def _load_json(self, path: Path, default: Any) -> Any:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return default
        return default

    def _save_json(self, path: Path, data: Any) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------------
    # Key Management
    # ------------------------------------------------------------------
    def get_api_key(self) -> str:
        env_key = os.environ.get("TMDB_API_KEY", "").strip()
        if env_key:
            return env_key
        cfg = self._load_json(self.config_path, {})
        return str(cfg.get("tmdb_api_key", "")).strip()

    def _is_bearer_token(self, key: str) -> bool:
        return len(key) > 60 or "." in key

    def set_api_key(self, key: str) -> dict[str, Any]:
        clean = key.strip()
        if not clean:
            self.clear_api_key()
            return self.get_status()
        # Validate against TMDB before saving
        self._request("/genre/movie/list", api_key_override=clean)
        cfg = self._load_json(self.config_path, {})
        cfg["tmdb_api_key"] = clean
        self._save_json(self.config_path, cfg)
        return self.get_status()

    def clear_api_key(self) -> None:
        cfg = self._load_json(self.config_path, {})
        cfg.pop("tmdb_api_key", None)
        if cfg:
            self._save_json(self.config_path, cfg)
        elif self.config_path.exists():
            self.config_path.unlink()

    def get_status(self) -> dict[str, Any]:
        key = self.get_api_key()
        tmdb_movies = self._load_json(self.tmdb_movies_path, [])
        masked = ""
        if key:
            masked = f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "****"
        return {
            "configured": bool(key),
            "source": "env" if os.environ.get("TMDB_API_KEY", "").strip() else ("config" if key else "none"),
            "masked_key": masked,
            "auth_mode": ("bearer" if self._is_bearer_token(key) else "api_key") if key else "none",
            "synced_count": len(tmdb_movies),
            "cached_posters": sum(1 for v in self.cache.values() if v.get("poster_url")),
        }

    # ------------------------------------------------------------------
    # HTTP Helper
    # ------------------------------------------------------------------
    def _request(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        api_key_override: str | None = None,
    ) -> dict[str, Any]:
        key = api_key_override if api_key_override is not None else self.get_api_key()
        if not key:
            raise RuntimeError("TMDB API key is not configured.")

        q = dict(params or {})
        headers = {"Accept": "application/json", "User-Agent": "ReelSenseAI/1.0"}
        if self._is_bearer_token(key):
            headers["Authorization"] = f"Bearer {key}"
        else:
            q["api_key"] = key

        url = f"{TMDB_API_BASE}{endpoint}"
        if q:
            url += "?" + urllib.parse.urlencode(q)

        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.reason
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("status_message", detail)
            except Exception:
                pass
            raise RuntimeError(f"TMDB API error ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Could not reach TMDB: {exc.reason}") from exc

    # ------------------------------------------------------------------
    # Conversion Helpers
    # ------------------------------------------------------------------
    def _extract_trailer_url(self, detail: dict[str, Any]) -> str:
        videos = detail.get("videos", {}).get("results", []) or []
        # Prefer official YouTube trailers
        ranked = sorted(
            [v for v in videos if v.get("site") == "YouTube" and v.get("key")],
            key=lambda v: (
                0 if v.get("type") == "Trailer" else 1,
                0 if v.get("official") else 1,
            ),
        )
        if ranked:
            return f"https://www.youtube.com/watch?v={ranked[0]['key']}"
        return ""

    def _infer_moods(self, genres: list[str], keywords: list[str], overview: str) -> list[str]:
        moods: list[str] = []
        blob = (" ".join(keywords) + " " + overview).lower()
        for hint, mood in KEYWORD_MOOD_HINTS.items():
            if hint in blob and mood not in moods:
                moods.append(mood)
        for g in genres:
            for mo in GENRE_DEFAULT_MOODS.get(g, []):
                if mo not in moods:
                    moods.append(mo)
        return moods[:4] or ["Atmospheric", "Thoughtful"]

    def _pick_palette(self, genres: list[str]) -> list[str]:
        for g in genres:
            if g in GENRE_PALETTES:
                return GENRE_PALETTES[g]
        return ["#2c3a4f", "#0e131b", "#e8a849"]

    def _normalize_detail(self, detail: dict[str, Any]) -> dict[str, Any] | None:
        title = (detail.get("title") or "").strip()
        overview = (detail.get("overview") or "").strip()
        release = detail.get("release_date") or ""
        if not title or not overview or len(release) < 4:
            return None

        year = int(release[:4])
        runtime = int(detail.get("runtime") or 105)
        rating = round(float(detail.get("vote_average") or 7.0), 1)
        if rating < 5.5:
            rating = round(max(rating, 6.0), 1)

        genres = []
        for g in detail.get("genres", []):
            name = TMDB_GENRE_NORMALIZE.get(g.get("name", ""), g.get("name", ""))
            if name and name not in genres:
                genres.append(name)
        if not genres:
            genres = ["Drama"]

        credits = detail.get("credits", {}) or {}
        directors = [c["name"] for c in credits.get("crew", []) if c.get("job") == "Director"]
        director = directors[0] if directors else "Unknown"
        cast = [c["name"] for c in credits.get("cast", [])[:4] if c.get("name")]

        kw_raw = (detail.get("keywords", {}) or {}).get("keywords", []) or []
        keywords = [k["name"].lower() for k in kw_raw[:10] if k.get("name")]
        moods = self._infer_moods(genres, keywords, overview)

        lang_code = (detail.get("original_language") or "en").lower()
        language = LANGUAGE_NAMES.get(lang_code, lang_code.upper())
        countries = detail.get("production_countries", []) or []
        country = countries[0].get("name", "International") if countries else "International"
        if country == "United States of America":
            country = "USA"
        elif country == "United Kingdom":
            country = "UK"

        poster_path = detail.get("poster_path")
        backdrop_path = detail.get("backdrop_path")
        poster_url = f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else ""
        backdrop_url = f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else ""
        trailer_url = self._extract_trailer_url(detail)

        return {
            "id": _slugify(title, year),
            "tmdb_id": int(detail["id"]),
            "title": title,
            "year": year,
            "runtime": runtime,
            "rating": rating,
            "genres": genres[:4],
            "moods": moods,
            "director": director,
            "cast": cast,
            "country": country,
            "language": language,
            "tagline": (detail.get("tagline") or f"A {genres[0].lower()} experience from {year}.").strip(),
            "overview": overview,
            "keywords": keywords,
            "palette": self._pick_palette(genres),
            "poster_url": poster_url,
            "backdrop_url": backdrop_url,
            "trailer_url": trailer_url,
            "source": "tmdb",
        }

    # ------------------------------------------------------------------
    # Public Sync & Search Operations
    # ------------------------------------------------------------------
    def fetch_movie_detail(self, tmdb_id: int) -> dict[str, Any]:
        return self._request(
            f"/movie/{int(tmdb_id)}",
            {"append_to_response": "credits,keywords,videos"},
        )

    def fetch_tv_detail(self, tmdb_id: int) -> dict[str, Any]:
        return self._request(
            f"/tv/{int(tmdb_id)}",
            {"append_to_response": "credits,keywords,videos"},
        )

    def _normalize_tv_detail(self, detail: dict[str, Any]) -> dict[str, Any] | None:
        title = (detail.get("name") or detail.get("original_name") or "").strip()
        overview = (detail.get("overview") or "").strip()
        first_air = detail.get("first_air_date") or ""
        last_air = detail.get("last_air_date") or ""
        if not title or not overview or len(first_air) < 4:
            return None

        year = int(first_air[:4])
        end_year = last_air[:4] if len(last_air) >= 4 else ""
        status = (detail.get("status") or "").lower()
        year_display = f"{year}–{end_year}" if (end_year and end_year != str(year) and status in ("ended", "canceled")) else (f"{year}–" if status == "returning series" else str(year))

        ep_rts = detail.get("episode_run_time") or []
        runtime = int(ep_rts[0]) if (ep_rts and ep_rts[0]) else 45
        rating = round(float(detail.get("vote_average") or 7.0), 1)
        seasons = int(detail.get("number_of_seasons") or 0)

        genres = []
        for g in detail.get("genres", []):
            raw_name = g.get("name", "")
            # Split compound TMDB TV genres like "Sci-Fi & Fantasy" or "Action & Adventure"
            for part in raw_name.replace("&", ",").split(","):
                name = TMDB_GENRE_NORMALIZE.get(part.strip(), part.strip())
                if name and name not in genres:
                    genres.append(name)
        if not genres:
            genres = ["Drama"]

        creators = [c["name"] for c in (detail.get("created_by") or []) if c.get("name")]
        credits = detail.get("credits", {}) or {}
        if creators:
            director = ", ".join(creators[:2])
        else:
            writers = [c["name"] for c in credits.get("crew", []) if c.get("job") in ("Executive Producer", "Director", "Writer")]
            director = writers[0] if writers else "Unknown"
        cast = [c["name"] for c in credits.get("cast", [])[:4] if c.get("name")]

        kw_raw = (detail.get("keywords", {}) or {}).get("results", []) or (detail.get("keywords", {}) or {}).get("keywords", []) or []
        keywords = [k["name"].lower() for k in kw_raw[:10] if k.get("name")] + ["tv series", "web series", "series"]
        moods = self._infer_moods(genres, keywords, overview)

        lang_code = (detail.get("original_language") or "en").lower()
        language = LANGUAGE_NAMES.get(lang_code, lang_code.upper())
        countries = detail.get("origin_country") or []
        country = countries[0] if countries else "International"

        poster_path = detail.get("poster_path")
        backdrop_path = detail.get("backdrop_path")
        poster_url = f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else ""
        backdrop_url = f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else ""
        trailer_url = self._extract_trailer_url(detail)

        s_label = f" · {seasons} Season{'s' if seasons != 1 else ''}" if seasons else ""
        return {
            "id": f"tmdb-tv-{int(detail['id'])}",
            "tmdb_id": int(detail["id"]),
            "title": title,
            "year": year,
            "year_display": year_display,
            "runtime": runtime,
            "rating": rating,
            "votes": int(detail.get("vote_count") or 0),
            "genres": genres[:4],
            "moods": moods,
            "director": director,
            "cast": cast,
            "country": country,
            "language": language,
            "tagline": (detail.get("tagline") or f"TV Series · {' · '.join(genres[:2])}{s_label} ({year_display})").strip(),
            "overview": overview,
            "keywords": keywords,
            "palette": self._pick_palette(genres),
            "poster_url": poster_url,
            "backdrop_url": backdrop_url,
            "trailer_url": trailer_url,
            "media_type": "series",
            "source": "tmdb",
        }

    def search_movies(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        data = self.search_movies_page(query=query, page=1)
        return data["results"][:limit]

    def _normalize_summary_card(self, item: dict[str, Any]) -> dict[str, Any]:
        rel = item.get("release_date") or ""
        year = int(rel[:4]) if len(rel) >= 4 else 0
        genres = [
            TMDB_ID_TO_GENRE[gid]
            for gid in (item.get("genre_ids") or [])
            if gid in TMDB_ID_TO_GENRE
        ] or ["Drama"]
        lang_code = (item.get("original_language") or "en").lower()
        rating = round(float(item.get("vote_average") or 0), 1)
        moods = self._infer_moods(genres, [], item.get("overview") or "")
        tid = int(item["id"])
        return {
            "id": f"tmdb-live-{tid}",
            "tmdb_id": tid,
            "title": (item.get("title") or "Untitled").strip(),
            "year": year,
            "runtime": 0,
            "rating": rating,
            "votes": int(item.get("vote_count") or 0),
            "genres": genres[:3],
            "moods": moods[:2],
            "director": "Click to load details",
            "cast": [],
            "country": "",
            "language": LANGUAGE_NAMES.get(lang_code, lang_code.upper()),
            "tagline": "",
            "overview": (item.get("overview") or "").strip(),
            "keywords": [],
            "palette": self._pick_palette(genres),
            "poster_url": f"{TMDB_IMG_POSTER}{item['poster_path']}" if item.get("poster_path") else "",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{item['backdrop_path']}" if item.get("backdrop_path") else "",
            "trailer_url": "",
            "source": "tmdb_live",
        }

    def _normalize_tv_summary_card(self, item: dict[str, Any]) -> dict[str, Any]:
        first_air = item.get("first_air_date") or ""
        year = int(first_air[:4]) if len(first_air) >= 4 else 0
        genres = []
        tv_map = {**TMDB_ID_TO_GENRE, 10759: "Action", 10765: "Sci-Fi", 10768: "War", 10762: "Family", 10764: "Drama", 10766: "Drama"}
        for gid in (item.get("genre_ids") or []):
            gn = tv_map.get(gid)
            if gn and gn not in genres:
                genres.append(gn)
        if not genres:
            genres = ["Drama"]
        lang_code = (item.get("original_language") or "en").lower()
        rating = round(float(item.get("vote_average") or 0), 1)
        moods = self._infer_moods(genres, [], item.get("overview") or "")
        tid = int(item["id"])
        return {
            "id": f"tmdb-tv-live-{tid}",
            "tmdb_id": tid,
            "title": (item.get("name") or item.get("original_name") or "Untitled").strip(),
            "year": year,
            "runtime": 0,
            "rating": rating,
            "votes": int(item.get("vote_count") or 0),
            "genres": genres[:3],
            "moods": moods[:2],
            "director": "Click to load details",
            "cast": [],
            "country": "",
            "language": LANGUAGE_NAMES.get(lang_code, lang_code.upper()),
            "tagline": "",
            "overview": (item.get("overview") or "").strip(),
            "keywords": ["tv series", "web series"],
            "palette": self._pick_palette(genres),
            "poster_url": f"{TMDB_IMG_POSTER}{item['poster_path']}" if item.get("poster_path") else "",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{item['backdrop_path']}" if item.get("backdrop_path") else "",
            "trailer_url": "",
            "media_type": "series",
            "source": "tmdb_live",
        }

    def search_movies_page(self, query: str, page: int = 1, media_type: str = "") -> dict[str, Any]:
        q = query.strip()
        if not q:
            return {"page": 1, "total_pages": 0, "total_results": 0, "results": []}
        # Search BOTH movies and TV/web series by default via /search/multi!
        if media_type == "series":
            endpoint = "/search/tv"
        elif media_type == "movie":
            endpoint = "/search/movie"
        else:
            endpoint = "/search/multi"
        data = self._request(
            endpoint,
            {"query": q, "include_adult": "false", "page": max(1, int(page))},
        )
        results = []
        for item in data.get("results") or []:
            mt = item.get("media_type") or ("tv" if media_type == "series" else "movie")
            if mt == "tv" and (item.get("name") or item.get("original_name")):
                results.append(self._normalize_tv_summary_card(item))
            elif mt == "movie" and item.get("title"):
                results.append(self._normalize_summary_card(item))
        # Prioritize exact title matches & higher popularity so "Breaking Bad" / "The Mentalist" rank #1!
        q_low = q.lower()
        results.sort(
            key=lambda m: (
                0 if m["title"].lower() == q_low else (1 if q_low in m["title"].lower() else 2),
                -(m.get("votes") or 0),
                -(m.get("rating") or 0),
            )
        )
        return {
            "page": int(data.get("page") or page),
            "total_pages": int(data.get("total_pages") or 1),
            "total_results": int(data.get("total_results") or len(results)),
            "results": results,
        }

    def discover_movies(
        self,
        genre: str = "",
        decade: str = "",
        language: str = "",
        min_rating: float = 0.0,
        sort_by: str = "rating",
        page: int = 1,
        media_type: str = "",
    ) -> dict[str, Any]:
        """Query TMDB's live catalog of movies AND TV/web series by genre, decade, language, rating & sort."""
        is_tv = media_type == "series"
        params: dict[str, Any] = {
            "include_adult": "false",
            "page": max(1, int(page)),
        }
        if not is_tv:
            params["include_video"] = "false"
        if genre and genre in GENRE_NAME_TO_TMDB_ID:
            tv_genre_map = {"Action": 10759, "Adventure": 10759, "Sci-Fi": 10765, "Fantasy": 10765, "War": 10768}
            params["with_genres"] = tv_genre_map.get(genre, GENRE_NAME_TO_TMDB_ID[genre]) if is_tv else GENRE_NAME_TO_TMDB_ID[genre]
        if decade and len(decade) == 5 and decade[:4].isdigit():
            y0 = int(decade[:4])
            key_prefix = "first_air_date" if is_tv else "primary_release_date"
            params[f"{key_prefix}.gte"] = f"{y0}-01-01"
            params[f"{key_prefix}.lte"] = f"{y0 + 9}-12-31"
        if language:
            inv_lang = {v.lower(): k for k, v in LANGUAGE_NAMES.items()}
            code = inv_lang.get(language.lower())
            if code:
                params["with_original_language"] = code
        if min_rating and float(min_rating) > 0:
            params["vote_average.gte"] = float(min_rating)
            params["vote_count.gte"] = 50
        else:
            params["vote_count.gte"] = 25

        sort_map = {
            "rating": "vote_average.desc",
            "popular": "popularity.desc",
            "year_desc": "first_air_date.desc" if is_tv else "primary_release_date.desc",
            "year_asc": "first_air_date.asc" if is_tv else "primary_release_date.asc",
            "title": "name.asc" if is_tv else "original_title.asc",
        }
        params["sort_by"] = sort_map.get(sort_by, "popularity.desc")
        if params["sort_by"] == "vote_average.desc":
            params["vote_count.gte"] = max(params.get("vote_count.gte", 25), 150)

        endpoint = "/discover/tv" if is_tv else "/discover/movie"
        data = self._request(endpoint, params)
        results = [
            self._normalize_tv_summary_card(item) if is_tv else self._normalize_summary_card(item)
            for item in (data.get("results") or [])
            if (item.get("name") if is_tv else item.get("title"))
        ]
        return {
            "page": int(data.get("page") or page),
            "total_pages": min(int(data.get("total_pages") or 1), 500),
            "total_results": int(data.get("total_results") or len(results)),
            "results": results,
        }

    def get_live_recommendations(self, tmdb_id: int, limit: int = 8) -> list[dict[str, Any]]:
        try:
            data = self._request(f"/movie/{int(tmdb_id)}/recommendations", {"page": 1})
            items = data.get("results") or []
            if not items:
                data = self._request(f"/movie/{int(tmdb_id)}/similar", {"page": 1})
                items = data.get("results") or []
            return [self._normalize_summary_card(x) for x in items[:limit] if x.get("title")]
        except Exception:
            return []

    def get_live_tv_recommendations(self, tmdb_id: int, limit: int = 8) -> list[dict[str, Any]]:
        try:
            data = self._request(f"/tv/{int(tmdb_id)}/recommendations", {"page": 1})
            items = data.get("results") or []
            if not items:
                data = self._request(f"/tv/{int(tmdb_id)}/similar", {"page": 1})
                items = data.get("results") or []
            return [self._normalize_tv_summary_card(x) for x in items[:limit] if x.get("name")]
        except Exception:
            return []

    def import_tv_by_id(self, tmdb_id: int) -> dict[str, Any]:
        detail = self.fetch_tv_detail(tmdb_id)
        show = self._normalize_tv_detail(detail)
        if not show:
            raise ValueError("TV series is missing required TMDB metadata (overview or air date).")

        synced = self._load_json(self.tmdb_movies_path, [])
        synced_by_id = {m.get("id"): m for m in synced if m.get("id")}
        synced_by_id[show["id"]] = show
        self._save_json(self.tmdb_movies_path, list(synced_by_id.values()))

        self.cache[_norm_title_year(show["title"], show["year"])] = {
            "tmdb_id": show["tmdb_id"],
            "poster_url": show["poster_url"],
            "backdrop_url": show["backdrop_url"],
            "trailer_url": show["trailer_url"],
        }
        self._save_json(self.cache_path, self.cache)
        return show

    def import_movie_by_id(self, tmdb_id: int, existing_titles: set[str] | None = None) -> dict[str, Any]:
        detail = self.fetch_movie_detail(tmdb_id)
        movie = self._normalize_detail(detail)
        if not movie:
            raise ValueError("Movie is missing required TMDB metadata (overview or release date).")

        synced = self._load_json(self.tmdb_movies_path, [])
        synced_by_tmdb = {m.get("tmdb_id"): m for m in synced if m.get("tmdb_id")}
        synced_by_tmdb[movie["tmdb_id"]] = movie
        self._save_json(self.tmdb_movies_path, list(synced_by_tmdb.values()))

        # Update poster cache keyed by normalized title:year too
        self.cache[_norm_title_year(movie["title"], movie["year"])] = {
            "tmdb_id": movie["tmdb_id"],
            "poster_url": movie["poster_url"],
            "backdrop_url": movie["backdrop_url"],
            "trailer_url": movie["trailer_url"],
        }
        self._save_json(self.cache_path, self.cache)
        return movie

    def sync_catalog(
        self,
        category: str = "top_rated",
        pages: int = 2,
        existing_title_years: set[str] | None = None,
    ) -> dict[str, Any]:
        pages = max(1, min(int(pages), 10))
        if category == "trending":
            endpoint_tpl = "/trending/movie/week"
        elif category == "popular":
            endpoint_tpl = "/movie/popular"
        else:
            endpoint_tpl = "/movie/top_rated"

        synced = self._load_json(self.tmdb_movies_path, [])
        by_id: dict[int, dict[str, Any]] = {int(m["tmdb_id"]): m for m in synced if m.get("tmdb_id")}
        existing_ty = existing_title_years or set()

        added = 0
        updated = 0
        enriched_existing = 0

        for page in range(1, pages + 1):
            data = self._request(endpoint_tpl, {"page": page})
            for item in data.get("results") or []:
                tid = int(item["id"])
                title = (item.get("title") or "").strip()
                rel = item.get("release_date") or ""
                year = int(rel[:4]) if len(rel) >= 4 else 0
                ty = _norm_title_year(title, year)

                # If already in curated built-in catalog, enrich its poster/backdrop cache
                if ty in existing_ty:
                    if item.get("poster_path") or item.get("backdrop_path"):
                        entry = self.cache.get(ty, {})
                        entry["tmdb_id"] = tid
                        if item.get("poster_path"):
                            entry["poster_url"] = f"{TMDB_IMG_POSTER}{item['poster_path']}"
                        if item.get("backdrop_path"):
                            entry["backdrop_url"] = f"{TMDB_IMG_BACKDROP}{item['backdrop_path']}"
                        self.cache[ty] = entry
                        enriched_existing += 1
                    continue

                if tid in by_id:
                    updated += 1
                    continue

                try:
                    detail = self.fetch_movie_detail(tid)
                    movie = self._normalize_detail(detail)
                    if movie:
                        by_id[tid] = movie
                        self.cache[ty] = {
                            "tmdb_id": tid,
                            "poster_url": movie["poster_url"],
                            "backdrop_url": movie["backdrop_url"],
                            "trailer_url": movie["trailer_url"],
                        }
                        added += 1
                except Exception:
                    continue

        self._save_json(self.tmdb_movies_path, list(by_id.values()))
        self._save_json(self.cache_path, self.cache)
        return {
            "category": category,
            "pages": pages,
            "added": added,
            "skipped_existing_synced": updated,
            "enriched_curated_posters": enriched_existing,
            "total_synced": len(by_id),
        }

    def enrich_existing_posters(self, movies: list[dict[str, Any]], limit: int = 40) -> dict[str, Any]:
        """Look up real TMDB posters, backdrops & trailers for curated movies lacking them."""
        enriched = 0
        attempted = 0
        for m in movies:
            if attempted >= limit:
                break
            ty = _norm_title_year(m["title"], m["year"])
            cached = self.cache.get(ty, {})
            if cached.get("poster_url") and cached.get("trailer_url"):
                continue
            attempted += 1
            try:
                res = self._request(
                    "/search/movie",
                    {"query": m["title"], "year": m["year"], "include_adult": "false"},
                )
                hits = res.get("results") or []
                if not hits:
                    continue
                best = hits[0]
                tid = int(best["id"])
                poster_url = f"{TMDB_IMG_POSTER}{best['poster_path']}" if best.get("poster_path") else ""
                backdrop_url = f"{TMDB_IMG_BACKDROP}{best['backdrop_path']}" if best.get("backdrop_path") else ""
                trailer_url = cached.get("trailer_url", "")
                if not trailer_url:
                    try:
                        vid_data = self._request(f"/movie/{tid}/videos")
                        trailer_url = self._extract_trailer_url({"videos": vid_data})
                    except Exception:
                        pass
                self.cache[ty] = {
                    "tmdb_id": tid,
                    "poster_url": poster_url or cached.get("poster_url", ""),
                    "backdrop_url": backdrop_url or cached.get("backdrop_url", ""),
                    "trailer_url": trailer_url,
                }
                if poster_url:
                    enriched += 1
            except Exception:
                continue

        self._save_json(self.cache_path, self.cache)
        remaining = sum(
            1 for m in movies
            if not self.cache.get(_norm_title_year(m["title"], m["year"]), {}).get("poster_url")
        )
        return {
            "attempted": attempted,
            "enriched": enriched,
            "cached_posters": sum(1 for v in self.cache.values() if v.get("poster_url")),
            "remaining_without_poster": remaining,
        }

    def clear_synced_movies(self) -> int:
        synced = self._load_json(self.tmdb_movies_path, [])
        count = len(synced)
        if self.tmdb_movies_path.exists():
            self.tmdb_movies_path.unlink()
        return count

    def get_cached_artwork(self, title: str, year: int) -> dict[str, Any]:
        return self.cache.get(_norm_title_year(title, year), {})

    def load_synced_movies(self) -> list[dict[str, Any]]:
        return self._load_json(self.tmdb_movies_path, [])
