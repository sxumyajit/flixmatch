"""
Optional OMDb API (omdbapi.com) integration for FlixMatch.

Great fallback whenever api.themoviedb.org is blocked or times out on an ISP:
- Free key in 15 seconds via https://www.omdbapi.com/apikey.aspx (1,000 req/day)
- Zero extra Python packages (uses stdlib urllib)
- Live search across all IMDb feature films + real posters, full plot,
  director, cast, runtime, language, country, and IMDb rating/votes!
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

OMDB_BASE = "https://www.omdbapi.com/"

GENRE_MAP = {
    "Sci-Fi": "Sci-Fi",
    "Film-Noir": "Crime",
    "Short": "Drama",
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
    "Musical": ["Feel-Good", "Whimsical"],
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


def _norm_title_year(title: str, year: int | str) -> str:
    return f"{re.sub(r'[^a-z0-9]+', '', title.lower())}:{year}"


def _parse_int(val: Any, default: int = 0) -> int:
    if not val or val == "N/A":
        return default
    digits = re.sub(r"[^0-9]", "", str(val))
    return int(digits) if digits else default


def _parse_float(val: Any, default: float = 7.0) -> float:
    if not val or val == "N/A":
        return default
    try:
        return round(float(val), 1)
    except ValueError:
        return default


def _parse_year(val: Any) -> int:
    m = re.search(r"(\d{4})", str(val or ""))
    return int(m.group(1)) if m else 0


class OMDbClient:
    """Lightweight stdlib OMDb API client sharing local cache with FlixMatch."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "config.json"
        self.synced_movies_path = self.data_dir / "movies_tmdb.json"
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

    def get_api_key(self) -> str:
        env_key = os.environ.get("OMDB_API_KEY", "").strip()
        if env_key:
            return env_key
        cfg = self._load_json(self.config_path, {})
        return str(cfg.get("omdb_api_key", "")).strip()

    def set_api_key(self, key: str) -> dict[str, Any]:
        clean = key.strip()
        if not clean:
            self.clear_api_key()
            return self.get_status()
        # Validate against OMDb
        res = self._request({"t": "Inception", "y": "2010"}, api_key_override=clean)
        if res.get("Response") != "True":
            raise RuntimeError(res.get("Error") or "Invalid OMDb API key.")
        cfg = self._load_json(self.config_path, {})
        cfg["omdb_api_key"] = clean
        self._save_json(self.config_path, cfg)
        return self.get_status()

    def clear_api_key(self) -> None:
        cfg = self._load_json(self.config_path, {})
        cfg.pop("omdb_api_key", None)
        if cfg:
            self._save_json(self.config_path, cfg)
        elif self.config_path.exists():
            self.config_path.unlink()

    def get_status(self) -> dict[str, Any]:
        key = self.get_api_key()
        masked = f"{key[:3]}…{key[-2:]}" if key and len(key) > 6 else ("****" if key else "")
        return {
            "configured": bool(key),
            "source": "env" if os.environ.get("OMDB_API_KEY", "").strip() else ("config" if key else "none"),
            "masked_key": masked,
        }

    def _request(self, params: dict[str, Any], api_key_override: str | None = None) -> dict[str, Any]:
        key = api_key_override if api_key_override is not None else self.get_api_key()
        if not key:
            raise RuntimeError("OMDb API key is not configured.")
        q = dict(params)
        q["apikey"] = key
        url = f"{OMDB_BASE}?{urllib.parse.urlencode(q)}"
        req = urllib.request.Request(url, headers={"User-Agent": "FlixMatch/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.reason
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("Error", detail)
            except Exception:
                pass
            raise RuntimeError(f"OMDb API error ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Could not reach OMDb: {exc.reason}") from exc

    def _infer_moods(self, genres: list[str]) -> list[str]:
        moods: list[str] = []
        for g in genres:
            for mo in GENRE_DEFAULT_MOODS.get(g, []):
                if mo not in moods:
                    moods.append(mo)
        return moods[:3] or ["Thoughtful", "Atmospheric"]

    def _pick_palette(self, genres: list[str]) -> list[str]:
        for g in genres:
            if g in GENRE_PALETTES:
                return GENRE_PALETTES[g]
        return ["#2c3a4f", "#0e131b", "#e8a849"]

    def search_movies_page(self, query: str, page: int = 1, media_type: str = "") -> dict[str, Any]:
        q = query.strip()
        if not q:
            return {"page": 1, "total_pages": 0, "total_results": 0, "results": []}
        # Supports filtering: "" (all), "movie", or "series" (TV & web series & dramas!)
        params: dict[str, Any] = {"s": q, "page": max(1, int(page))}
        if media_type in ("movie", "series"):
            params["type"] = media_type
        data = self._request(params)
        if data.get("Response") != "True":
            return {"page": page, "total_pages": 0, "total_results": 0, "results": []}

        total = _parse_int(data.get("totalResults"), 0)
        results = []
        for item in data.get("Search") or []:
            item_type = (item.get("Type") or "movie").lower()
            if item_type == "game":
                continue
            imdb_id = item.get("imdbID") or ""
            title = (item.get("Title") or "").strip()
            year = _parse_year(item.get("Year"))
            poster = item.get("Poster") or ""
            if poster == "N/A":
                poster = ""
            if not imdb_id or not title:
                continue
            is_series = item_type == "series"
            results.append({
                "id": f"omdb-live-{imdb_id}",
                "imdb_id": imdb_id,
                "title": title,
                "year": year,
                "year_display": item.get("Year") or str(year),
                "runtime": 0,
                "rating": 7.0,
                "votes": 0,
                "genres": ["TV Series"] if is_series else ["Movie"],
                "moods": ["Binge-Worthy"] if is_series else ["Thoughtful"],
                "director": "Click for full details & rating",
                "cast": [],
                "country": "",
                "language": "English",
                "tagline": "",
                "overview": f"Live {'TV series' if is_series else 'movie'} via OMDb ({item.get('Year') or year}). Click to fetch plot, rating, cast & more.",
                "keywords": ["tv series"] if is_series else [],
                "palette": ["#1c2d4a", "#090d16", "#5ea8e8"] if is_series else ["#2b3440", "#0c0f14", "#e8a849"],
                "poster_url": poster,
                "media_type": "series" if is_series else "movie",
                "source": "omdb_live",
            })
        # Prioritize exact title matches so "Breaking Bad" / "The Mentalist" always rank at the top!
        q_low = q.lower()
        results.sort(
            key=lambda m: (
                0 if m["title"].lower() == q_low else (1 if q_low in m["title"].lower() else 2),
                0 if m.get("media_type") == "series" else 1,
            )
        )
        return {
            "page": int(page),
            "total_pages": max(1, (total + 9) // 10),
            "total_results": total,
            "results": results,
        }

    def _normalize_detail(self, data: dict[str, Any]) -> dict[str, Any] | None:
        if data.get("Response") != "True":
            return None
        imdb_id = (data.get("imdbID") or "").strip()
        title = (data.get("Title") or "").strip()
        if not imdb_id or not title:
            return None
        year = _parse_year(data.get("Year"))
        runtime = _parse_int(data.get("Runtime"), 100)
        rating = _parse_float(data.get("imdbRating"), 7.0)
        votes = _parse_int(data.get("imdbVotes"), 0)

        item_type = (data.get("Type") or "movie").lower()
        is_series = item_type == "series"
        seasons = _parse_int(data.get("totalSeasons"), 0) if is_series else 0
        raw_genres = data.get("Genre") or ""
        genres = []
        if raw_genres and raw_genres != "N/A":
            for g in raw_genres.split(","):
                gn = GENRE_MAP.get(g.strip(), g.strip())
                if gn and gn not in genres:
                    genres.append(gn)
        if not genres:
            genres = ["Drama"]

        director = data.get("Director") or "Unknown"
        if director == "N/A":
            writer = data.get("Writer") or ""
            director = writer.split(",")[0].strip() if (is_series and writer and writer != "N/A") else "Unknown"
        raw_cast = data.get("Actors") or ""
        cast = [a.strip() for a in raw_cast.split(",") if a.strip() and a.strip() != "N/A"][:4]
        overview = data.get("Plot") or ""
        if overview == "N/A":
            overview = f"{title} ({year}) — {' / '.join(genres[:2])} {'TV series' if is_series else 'feature film'}."
        lang = (data.get("Language") or "English").split(",")[0].strip()
        if lang == "N/A":
            lang = "English"
        country = (data.get("Country") or "International").split(",")[0].strip()
        if country == "N/A":
            country = "International"
        poster = data.get("Poster") or ""
        if poster == "N/A":
            poster = ""
        moods = self._infer_moods(genres)
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "film"
        tag_extra = f" · {seasons} Season{'s' if seasons != 1 else ''}" if seasons else ""
        return {
            "id": f"omdb-{slug}-{imdb_id}",
            "imdb_id": imdb_id,
            "title": title,
            "year": year,
            "runtime": runtime,
            "rating": rating,
            "votes": votes,
            "genres": genres[:4],
            "moods": moods,
            "director": director,
            "cast": cast,
            "country": country,
            "language": lang,
            "tagline": f"{'TV Series · ' if is_series else ''}{' · '.join(genres[:2])}{tag_extra} ({data.get('Year') or year})",
            "overview": overview,
            "keywords": [g.lower() for g in genres] + [mo.lower() for mo in moods] + (["tv series"] if is_series else []),
            "palette": self._pick_palette(genres),
            "poster_url": poster,
            "media_type": "series" if is_series else "movie",
            "source": "tmdb",  # persists cleanly alongside synced movies & gets cleared if desired
        }

    def import_movie_by_imdb_id(self, imdb_id: str) -> dict[str, Any]:
        data = self._request({"i": imdb_id.strip(), "plot": "full"})
        movie = self._normalize_detail(data)
        if not movie:
            raise ValueError(data.get("Error") or "Could not fetch movie details from OMDb.")

        synced = self._load_json(self.synced_movies_path, [])
        by_key = {m.get("imdb_id") or m.get("id"): m for m in synced}
        by_key[movie["imdb_id"]] = movie
        self._save_json(self.synced_movies_path, list(by_key.values()))

        # Save poster into shared cache
        if movie.get("poster_url"):
            self.cache = self._load_json(self.cache_path, {})
            ty = _norm_title_year(movie["title"], movie["year"])
            entry = self.cache.get(ty, {})
            entry["poster_url"] = movie["poster_url"]
            self.cache[ty] = entry
            self._save_json(self.cache_path, self.cache)
        return movie

    def enrich_existing_posters(self, movies: list[dict[str, Any]], limit: int = 30) -> dict[str, Any]:
        self.cache = self._load_json(self.cache_path, {})
        enriched = 0
        attempted = 0
        for m in movies:
            if attempted >= limit:
                break
            ty = _norm_title_year(m["title"], m["year"])
            if self.cache.get(ty, {}).get("poster_url"):
                continue
            attempted += 1
            try:
                params = {"i": m["imdb_id"]} if m.get("imdb_id") else {"t": m["title"], "y": str(m["year"])}
                data = self._request(params)
                poster = data.get("Poster") or ""
                if data.get("Response") == "True" and poster and poster != "N/A":
                    entry = self.cache.get(ty, {})
                    entry["poster_url"] = poster
                    self.cache[ty] = entry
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
