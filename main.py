"""
FastAPI backend for the AI Movie Recommendation System (FlixMatch).
Serves both the REST API and the static offline-ready web interface.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


def _load_dotenv(env_path: Path) -> None:
    """Tiny zero-dependency .env loader so users can store API keys locally outside Git."""
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


_load_dotenv(Path(__file__).parent / ".env")

from evaluate import evaluate_models
from imdb_importer import IMDbBulkImporter
from omdb_client import OMDbClient
from recommender import HybridMovieRecommender
from tmdb_client import TMDBClient

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

DATA_DIR = BASE_DIR / "data"
engine = HybridMovieRecommender(data_dir=DATA_DIR)
tmdb = TMDBClient(data_dir=DATA_DIR)
omdb = OMDbClient(data_dir=DATA_DIR)
imdb_importer = IMDbBulkImporter(
    db=engine.db,
    on_complete=lambda: engine.reload_catalog(sync_base=False),
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Lightweight IMDb-style startup: 0 MB downloaded on boot!
    # Opens instantaneously with the curated catalog + live OMDb/TMDB search on demand.
    # (Optional bulk offline import still available by setting AUTO_IMPORT_IMDB=1.)
    auto_import = os.environ.get("AUTO_IMPORT_IMDB", "0").lower() in ("1", "true", "yes")
    if auto_import:
        max_titles = int(os.environ.get("IMDB_MAX_TITLES", "50000"))
        min_votes = int(os.environ.get("IMDB_MIN_VOTES", "300"))
        include_dirs = os.environ.get("IMDB_INCLUDE_DIRECTORS", "0").lower() in ("1", "true", "yes")
        counts = engine.db.get_counts()
        if counts["imdb"] == 0:
            imdb_importer.start_import(
                min_votes=min_votes,
                max_movies=max_titles,
                include_directors=include_dirs,
                series_only=False,
            )
        elif counts["series_count"] == 0:
            series_cap = int(os.environ.get("IMDB_SERIES_UPGRADE_MAX", "15000"))
            imdb_importer.start_import(
                min_votes=min_votes,
                max_movies=series_cap,
                include_directors=include_dirs,
                series_only=True,
            )
    yield


app = FastAPI(
    title="FlixMatch — Scalable Hybrid Movie & Series Recommender",
    description="Two-stage SQLite FTS5 + scipy.sparse TF-IDF + collaborative filtering recommender for movies, TV series, web series & dramas with IMDb bulk import and optional OMDb/TMDB live search.",
    version="3.0.0",
    lifespan=lifespan,
)


class RateRequest(BaseModel):
    movie_id: str
    rating: int = Field(..., ge=1, le=5)


class VibeSearchRequest(BaseModel):
    query: str
    limit: int = Field(16, ge=1, le=40)


class PresetRequest(BaseModel):
    preset_id: str


class TMDBConfigRequest(BaseModel):
    api_key: str = ""


class TMDBSyncRequest(BaseModel):
    category: str = Field("top_rated", pattern="^(top_rated|popular|trending)$")
    pages: int = Field(2, ge=1, le=10)


class TMDBEnrichRequest(BaseModel):
    limit: int = Field(40, ge=1, le=200)


class IMDbImportRequest(BaseModel):
    min_votes: int = Field(1000, ge=0, le=500000)
    max_movies: int = Field(25000, ge=100, le=500000)
    include_directors: bool = True


class PosterBatchRequest(BaseModel):
    movie_ids: list[str] = Field(..., max_length=24)


@app.get("/api/meta")
def get_meta():
    return engine.get_meta()


@app.get("/api/movies")
def list_movies(
    search: str = Query(""),
    genre: str = Query(""),
    mood: str = Query(""),
    decade: str = Query(""),
    language: str = Query(""),
    source: str = Query(""),
    media_type: str = Query(""),
    min_rating: float = Query(0.0, ge=0.0, le=10.0),
    sort_by: str = Query("rating"),
    limit: int = Query(48, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    total, movies = engine.list_movies(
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
    return {"total": total, "count": len(movies), "limit": limit, "offset": offset, "movies": movies}


@app.get("/api/universal/discover")
def universal_discover(
    search: str = Query(""),
    genre: str = Query(""),
    mood: str = Query(""),
    decade: str = Query(""),
    language: str = Query(""),
    source: str = Query(""),
    media_type: str = Query(""),
    min_rating: float = Query(0.0, ge=0.0, le=10.0),
    sort_by: str = Query("rating"),
    live: bool = Query(True),
    page: int = Query(1, ge=1, le=500),
    limit: int = Query(48, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    """Netflix-style universal search/browse: merges local SQLite FTS5 + live TMDB/OMDb."""
    tmdb_connected = bool(tmdb.get_api_key())
    omdb_connected = bool(omdb.get_api_key())
    use_tmdb_live = live and tmdb_connected and not mood and source in ("", "tmdb_live", "tmdb")
    use_omdb_live = live and (not tmdb_connected) and omdb_connected and bool(search.strip()) and not mood and source in ("", "omdb_live", "tmdb")

    # If filtering strictly local or no live provider is active, serve SQLite FTS5 directly
    if not use_tmdb_live and not use_omdb_live:
        total, movies = engine.list_movies(
            search=search,
            genre=genre,
            mood=mood,
            decade=decade,
            language=language,
            source="" if source in ("tmdb_live", "omdb_live") else source,
            media_type=media_type,
            min_rating=min_rating,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        return {
            "mode": "local",
            "tmdb_connected": tmdb_connected or omdb_connected,
            "total": total,
            "page": page,
            "total_pages": max(1, (total + limit - 1) // limit),
            "has_more": (offset + len(movies)) < total,
            "movies": movies,
        }

    # Live OMDb search (works for movies, TV series, web series & dramas!)
    if use_omdb_live:
        try:
            live_data = omdb.search_movies_page(search.strip(), page=page, media_type=media_type)
            local_by_ty = {engine._title_year_key(m["title"], m["year"]): m for m in engine.movies}
            merged = []
            seen_ty = set()
            if page == 1:
                _, local_hits = engine.list_movies(
                    search=search, genre=genre, decade=decade, language=language,
                    media_type=media_type,
                    min_rating=min_rating, sort_by=sort_by, limit=12, offset=0,
                )
                for lm in local_hits:
                    ty = engine._title_year_key(lm["title"], lm["year"])
                    seen_ty.add(ty)
                    merged.append(lm)
            for om in live_data["results"]:
                ty = engine._title_year_key(om["title"], om["year"])
                if ty in seen_ty:
                    continue
                seen_ty.add(ty)
                # Prefer OMDb series badge if not a local movie match
                merged.append(
                    engine._serialize_movie(local_by_ty[ty])
                    if (ty in local_by_ty and om.get("media_type") != "series")
                    else om
                )
            return {
                "mode": "universal_live",
                "provider": "omdb",
                "tmdb_connected": True,
                "total": live_data["total_results"],
                "page": live_data["page"],
                "total_pages": live_data["total_pages"],
                "has_more": live_data["page"] < live_data["total_pages"],
                "movies": merged,
            }
        except RuntimeError as exc:
            total, movies = engine.list_movies(
                search=search, genre=genre, mood=mood, decade=decade,
                language=language, media_type=media_type, min_rating=min_rating,
                sort_by=sort_by, limit=limit, offset=offset,
            )
            return {
                "mode": "local_fallback",
                "error": str(exc),
                "tmdb_connected": True,
                "total": total,
                "page": 1,
                "total_pages": max(1, (total + limit - 1) // limit),
                "has_more": (offset + len(movies)) < total,
                "movies": movies,
            }

    # Live TMDB universal search or browse (movies AND TV/web series!)
    try:
        if search.strip():
            live_data = tmdb.search_movies_page(search.strip(), page=page, media_type=media_type)
            live_movies = live_data["results"]
            if min_rating > 0:
                live_movies = [m for m in live_movies if m["rating"] >= min_rating]
            if genre:
                live_movies = [m for m in live_movies if genre in m["genres"]]
            if language:
                live_movies = [m for m in live_movies if m["language"].lower() == language.lower()]
        else:
            live_data = tmdb.discover_movies(
                genre=genre,
                decade=decade,
                language=language,
                min_rating=min_rating,
                sort_by=sort_by,
                page=page,
                media_type=media_type,
            )
            live_movies = live_data["results"]

        # Map any already-local matches so user ratings/watchlist/curated details shine through
        local_by_ty = {
            engine._title_year_key(m["title"], m["year"]): m
            for m in engine.movies
        }
        merged = []
        seen_ty = set()
        # On page 1 of a search query, put local hits first so curated/rated items show immediately
        if page == 1 and search.strip():
            _, local_hits = engine.list_movies(
                search=search, genre=genre, decade=decade, language=language,
                media_type=media_type,
                min_rating=min_rating, sort_by=sort_by, limit=12, offset=0,
            )
            for lm in local_hits:
                ty = engine._title_year_key(lm["title"], lm["year"])
                seen_ty.add(ty)
                merged.append(lm)

        for tm in live_movies:
            ty = engine._title_year_key(tm["title"], tm["year"])
            if ty in seen_ty:
                continue
            seen_ty.add(ty)
            if ty in local_by_ty and tm.get("media_type") != "series":
                merged.append(engine._serialize_movie(local_by_ty[ty]))
            else:
                merged.append(tm)

        return {
            "mode": "universal_live",
            "tmdb_connected": True,
            "total": live_data["total_results"],
            "page": live_data["page"],
            "total_pages": live_data["total_pages"],
            "has_more": live_data["page"] < live_data["total_pages"],
            "movies": merged,
        }
    except RuntimeError as exc:
        # Graceful fallback to local catalog if TMDB is temporarily unreachable
        total, movies = engine.list_movies(
            search=search, genre=genre, mood=mood, decade=decade,
            language=language, media_type=media_type, min_rating=min_rating,
            sort_by=sort_by, limit=limit, offset=offset,
        )
        return {
            "mode": "local_fallback",
            "error": str(exc),
            "tmdb_connected": tmdb_connected,
            "total": total,
            "page": 1,
            "total_pages": max(1, (total + limit - 1) // limit),
            "has_more": (offset + len(movies)) < total,
            "movies": movies,
        }


@app.get("/api/movies/{movie_id}")
def get_movie(movie_id: str):
    # Support opening ANY live OMDb movie directly — auto-imports into local AI catalog!
    if movie_id.startswith("omdb-live-"):
        imdb_id = movie_id.replace("omdb-live-", "").strip()
        try:
            imported = omdb.import_movie_by_imdb_id(imdb_id)
            engine.reload_catalog()
            detail = engine.get_movie_detail(imported["id"])
            if detail:
                return detail
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # Support opening ANY live TMDB TV / web series directly — auto-imports into local AI catalog!
    if movie_id.startswith("tmdb-tv-live-"):
        raw_tid = movie_id.replace("tmdb-tv-live-", "").strip()
        if raw_tid.isdigit():
            tid = int(raw_tid)
            try:
                imported = tmdb.import_tv_by_id(tid)
                engine.reload_catalog()
                detail = engine.get_movie_detail(imported["id"])
                if detail:
                    live_recs = tmdb.get_live_tv_recommendations(tid, limit=8)
                    if live_recs:
                        detail["similar"] = live_recs
                    return detail
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    # Support opening ANY live TMDB movie directly — auto-imports into local AI catalog!
    if movie_id.startswith("tmdb-live-"):
        raw_tid = movie_id.replace("tmdb-live-", "").strip()
        if raw_tid.isdigit():
            tid = int(raw_tid)
            try:
                imported = tmdb.import_movie_by_id(tid)
                engine.reload_catalog()
                detail = engine.get_movie_detail(imported["id"])
                if detail:
                    # Enrich "More Like This" with live TMDB recommendations when available
                    live_recs = tmdb.get_live_recommendations(tid, limit=8)
                    if live_recs:
                        detail["similar"] = live_recs
                    return detail
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    detail = engine.get_movie_detail(movie_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Movie not found")
    return detail


@app.get("/api/recommendations")
def get_recommendations(
    mode: str = Query("hybrid", pattern="^(hybrid|content|collaborative)$"),
    content_weight: float = Query(0.55, ge=0.0, le=1.0),
    collab_weight: float = Query(0.35, ge=0.0, le=1.0),
    quality_weight: float = Query(0.10, ge=0.0, le=1.0),
    genre: str = Query(""),
    mood: str = Query(""),
    decade: str = Query(""),
    media_type: str = Query(""),
    max_runtime: Optional[int] = Query(None, ge=60, le=240),
    min_rating: float = Query(0.0, ge=0.0, le=10.0),
    exclude_watched: bool = Query(True),
    limit: int = Query(18, ge=1, le=50),
):
    return engine.recommend(
        mode=mode,
        content_weight=content_weight,
        collab_weight=collab_weight,
        quality_weight=quality_weight,
        genre=genre,
        mood=mood,
        decade=decade,
        media_type=media_type,
        max_runtime=max_runtime,
        min_rating=min_rating,
        exclude_watched=exclude_watched,
        limit=limit,
    )


@app.post("/api/search/vibe")
def search_vibe(payload: VibeSearchRequest):
    return engine.search_vibe(payload.query, limit=payload.limit)


def _ensure_local_movie_id(movie_id: str) -> str:
    """If a user clicks Rate/Watchlist/Dismiss on a live TMDB/OMDb card, auto-import it into SQLite first."""
    if movie_id.startswith("omdb-live-"):
        imdb_id = movie_id.replace("omdb-live-", "").strip()
        try:
            imported = omdb.import_movie_by_imdb_id(imdb_id)
            engine.reload_catalog()
            return imported["id"]
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if movie_id.startswith("tmdb-tv-live-"):
        raw_tid = movie_id.replace("tmdb-tv-live-", "").strip()
        if not raw_tid.isdigit():
            raise HTTPException(status_code=404, detail="Invalid TMDB TV ID")
        try:
            imported = tmdb.import_tv_by_id(int(raw_tid))
            engine.reload_catalog()
            return imported["id"]
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if not movie_id.startswith("tmdb-live-"):
        return movie_id
    raw_tid = movie_id.replace("tmdb-live-", "").strip()
    if not raw_tid.isdigit():
        raise HTTPException(status_code=404, detail="Invalid TMDB movie ID")
    try:
        imported = tmdb.import_movie_by_id(int(raw_tid))
        engine.reload_catalog()
        return imported["id"]
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/rate")
def rate_movie(payload: RateRequest):
    try:
        local_id = _ensure_local_movie_id(payload.movie_id)
        return engine.rate_movie(local_id, payload.rating)
    except KeyError:
        raise HTTPException(status_code=404, detail="Movie not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/rate/{movie_id}")
def unrate_movie(movie_id: str):
    return engine.unrate_movie(movie_id)


@app.post("/api/watchlist/{movie_id}")
def add_to_watchlist(movie_id: str):
    try:
        local_id = _ensure_local_movie_id(movie_id)
        return engine.toggle_watchlist(local_id, add=True)
    except KeyError:
        raise HTTPException(status_code=404, detail="Movie not found")


@app.delete("/api/watchlist/{movie_id}")
def remove_from_watchlist(movie_id: str):
    try:
        return engine.toggle_watchlist(movie_id, add=False)
    except KeyError:
        raise HTTPException(status_code=404, detail="Movie not found")


@app.post("/api/dismiss/{movie_id}")
def dismiss_movie(movie_id: str):
    try:
        local_id = _ensure_local_movie_id(movie_id)
        return engine.dismiss_movie(local_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Movie not found")


@app.get("/api/profile")
def get_profile():
    return engine.get_profile()


@app.post("/api/preset")
def apply_preset(payload: PresetRequest):
    try:
        return engine.apply_preset(payload.preset_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Preset not found")


@app.post("/api/reset")
def reset_profile():
    return engine.reset_state()


# ------------------------------------------------------------------
# Optional TMDB Live Sync & Poster Endpoints
# ------------------------------------------------------------------
@app.get("/api/tmdb/status")
def tmdb_status():
    return tmdb.get_status()


@app.post("/api/tmdb/config")
def tmdb_set_config(payload: TMDBConfigRequest):
    try:
        status = tmdb.set_api_key(payload.api_key)
        return {"status": status, "meta": engine.get_meta()}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tmdb/sync")
def tmdb_sync(payload: TMDBSyncRequest):
    try:
        existing_ty = {
            engine._title_year_key(m["title"], m["year"])
            for m in engine.movies
            if m.get("source") != "tmdb"
        }
        result = tmdb.sync_catalog(
            category=payload.category,
            pages=payload.pages,
            existing_title_years=existing_ty,
        )
        meta = engine.reload_catalog()
        return {"sync": result, "meta": meta, "status": tmdb.get_status()}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/tmdb/search")
def tmdb_search(q: str = Query(..., min_length=1)):
    try:
        return {"results": tmdb.search_movies(q, limit=12)}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tmdb/import/{tmdb_id}")
def tmdb_import(tmdb_id: int):
    try:
        movie = tmdb.import_movie_by_id(tmdb_id)
        meta = engine.reload_catalog()
        return {"movie": movie, "meta": meta, "status": tmdb.get_status()}
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tmdb/enrich-posters")
def tmdb_enrich_posters(payload: TMDBEnrichRequest):
    try:
        result = tmdb.enrich_existing_posters(engine.movies, limit=payload.limit)
        meta = engine.reload_catalog()
        return {"enrich": result, "meta": meta, "status": tmdb.get_status()}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tmdb/clear")
def tmdb_clear():
    removed = tmdb.clear_synced_movies()
    meta = engine.reload_catalog()
    return {"removed": removed, "meta": meta, "status": tmdb.get_status()}


# ------------------------------------------------------------------
# Optional OMDb Live Search & Posters (works when TMDB is ISP-blocked!)
# ------------------------------------------------------------------
@app.get("/api/omdb/status")
def omdb_status():
    return omdb.get_status()


@app.post("/api/omdb/config")
def omdb_set_config(payload: TMDBConfigRequest):
    try:
        status = omdb.set_api_key(payload.api_key)
        return {"status": status, "meta": engine.get_meta()}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/omdb/enrich-posters")
def omdb_enrich_posters(payload: TMDBEnrichRequest):
    try:
        result = omdb.enrich_existing_posters(engine.movies, limit=payload.limit)
        meta = engine.reload_catalog()
        return {"enrich": result, "meta": meta, "status": omdb.get_status()}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------------------------------------------
# Giant Library & Scalable Engine Endpoints (SQLite FTS5 + IMDb Bulk)
# ------------------------------------------------------------------
@app.get("/api/rows")
def get_netflix_rows():
    """Returns curated horizontal Netflix-style rows powered by the live catalog & AI engine."""
    rec_top = engine.recommend(mode="hybrid", limit=18)
    featured = rec_top["results"][:5]

    rows = []
    rows.append({
        "id": "top-10",
        "title": "Top 10 Picks For You" if not rec_top["cold_start"] else "Top 10 All-Time Must-Watches",
        "style": "top10",
        "movies": rec_top["results"][:10],
    })

    # Add personalized genre row if user has ratings
    profile = engine.get_profile()
    top_genres = profile.get("taste", {}).get("top_genres", [])
    if top_genres:
        fav_g = top_genres[0]["name"]
        fav_rec = engine.recommend(mode="hybrid", genre=fav_g, limit=14)
        if len(fav_rec["results"]) >= 6:
            rows.append({
                "id": "fav-genre",
                "title": f"Because You Love {fav_g}",
                "style": "standard",
                "movies": fav_rec["results"],
            })

    # Curated thematic shelves pulling across ALL indexed movies, TV series & web series
    _, series_row = engine.list_movies(media_type="series", min_rating=7.0, sort_by="popular", limit=14)
    if series_row:
        rows.append({"id": "series", "title": "TV Series, Web Series & Dramas", "style": "standard", "movies": series_row})

    _, acclaimed = engine.list_movies(min_rating=8.4, sort_by="popular", limit=14)
    if acclaimed:
        rows.append({"id": "acclaimed", "title": "Critically Acclaimed Legends (8.4+)", "style": "standard", "movies": acclaimed})

    _, dramas = engine.list_movies(genre="Drama", min_rating=7.8, sort_by="popular", limit=14)
    if dramas:
        rows.append({"id": "dramas", "title": "Gripping Dramas", "style": "standard", "movies": dramas})

    _, scifi = engine.list_movies(genre="Sci-Fi", min_rating=7.4, sort_by="popular", limit=14)
    if scifi:
        rows.append({"id": "scifi", "title": "Mind-Bending Sci-Fi", "style": "standard", "movies": scifi})

    _, thrillers = engine.list_movies(genre="Thriller", min_rating=7.5, sort_by="popular", limit=14)
    if thrillers:
        rows.append({"id": "thrillers", "title": "Edge-of-Your-Seat Thrillers", "style": "standard", "movies": thrillers})

    _, cozy = engine.list_movies(mood="Cozy", min_rating=7.2, sort_by="rating", limit=14)
    if cozy:
        rows.append({"id": "cozy", "title": "Cozy & Feel-Good Comforts", "style": "standard", "movies": cozy})

    _, anime = engine.list_movies(genre="Animation", min_rating=7.6, sort_by="popular", limit=14)
    if anime:
        rows.append({"id": "animation", "title": "Animated Worlds & Anime", "style": "standard", "movies": anime})

    _, quick = engine.list_movies(mood="Funny", min_rating=7.2, sort_by="popular", limit=14)
    if quick:
        rows.append({"id": "comedy", "title": "Smart Comedies & Crowd-Pleasers", "style": "standard", "movies": quick})

    _, recent = engine.list_movies(decade="2020s", min_rating=7.2, sort_by="popular", limit=14)
    if recent:
        rows.append({"id": "recent", "title": "Standouts of the 2020s", "style": "standard", "movies": recent})

    return {
        "featured": featured,
        "cold_start": rec_top["cold_start"],
        "pipeline": rec_top["pipeline"],
        "taste_twins": rec_top["taste_twins"],
        "rows": rows,
    }


@app.post("/api/posters/batch")
def fetch_posters_batch(payload: PosterBatchRequest):
    """Lazily fetch & permanently cache real movie/series posters via OMDb/TMDB."""
    has_omdb = bool(omdb.get_api_key())
    has_tmdb = bool(tmdb.get_api_key())
    found: dict[str, str] = {}
    if not has_omdb and not has_tmdb:
        return {"posters": found, "provider": "none", "quota_exceeded": False}

    from concurrent.futures import ThreadPoolExecutor

    cache = omdb._load_json(omdb.cache_path, {})
    to_fetch: list[dict] = []
    for mid in payload.movie_ids[:24]:
        # Also allow filling missing posters on live OMDb search cards via direct imdb_id lookup
        if mid.startswith("omdb-live-"):
            imdb_id = mid.replace("omdb-live-", "").strip()
            if imdb_id:
                to_fetch.append({
                    "id": mid,
                    "imdb_id": imdb_id,
                    "title": "",
                    "year": "",
                    "media_type": "movie",
                    "_live": True,
                })
            continue
        m = engine.movie_by_id.get(mid)
        if not m:
            continue
        if m.get("poster_url"):
            found[mid] = m["poster_url"]
            continue
        ty = engine._title_year_key(m["title"], m["year"])
        cached = cache.get(ty, {})
        if cached.get("poster_url"):
            found[mid] = cached["poster_url"]
            m["poster_url"] = cached["poster_url"]
            engine.db.update_artwork(mid, poster_url=cached["poster_url"])
        elif cached.get("poster_missing"):
            continue
        else:
            to_fetch.append(m)

    if not to_fetch:
        return {"posters": found, "provider": "cache", "quota_exceeded": False}

    def lookup_one(movie: dict) -> tuple[str, str, str, str]:
        """Returns (movie_id, ty_key, poster_url, status) where status in {'found','missing','error','quota'}."""
        ty = "" if movie.get("_live") else engine._title_year_key(movie["title"], movie["year"])
        saw_explicit_miss = False
        if has_omdb:
            try:
                data = None
                if movie.get("imdb_id"):
                    data = omdb._request({"i": movie["imdb_id"]})
                if (not data or data.get("Response") != "True" or not data.get("Poster") or data.get("Poster") == "N/A") and movie.get("title"):
                    q = {"t": movie["title"], "y": str(movie["year"])}
                    if movie.get("media_type") == "series":
                        q["type"] = "series"
                    data = omdb._request(q)
                    # Retry without year (festival/international year differences or series run years)
                    if data.get("Response") != "True" or not data.get("Poster") or data.get("Poster") == "N/A":
                        q2 = {"t": movie["title"]}
                        if movie.get("media_type") == "series":
                            q2["type"] = "series"
                        data = omdb._request(q2)
                    # Final retry without type restriction in case of mini-series/movie mismatch
                    if data.get("Response") != "True" or not data.get("Poster") or data.get("Poster") == "N/A":
                        data = omdb._request({"t": movie["title"]})
                if data:
                    err_txt = str(data.get("Error") or "").lower()
                    if "limit" in err_txt:
                        return movie["id"], ty, "", "quota"
                    poster = data.get("Poster") or ""
                    if data.get("Response") == "True" and poster and poster != "N/A":
                        return movie["id"], ty, poster, "found"
                    if data.get("Response") == "True":
                        saw_explicit_miss = True
            except RuntimeError as exc:
                if "limit" in str(exc).lower() or "429" in str(exc):
                    return movie["id"], ty, "", "quota"
            except Exception:
                pass
        if has_tmdb and movie.get("title"):
            try:
                endpoint = "/search/tv" if movie.get("media_type") == "series" else "/search/movie"
                params = {"query": movie["title"], "include_adult": "false"}
                if movie.get("media_type") != "series" and movie.get("year"):
                    params["year"] = movie["year"]
                res = tmdb._request(endpoint, params)
                hits = res.get("results") or []
                if hits and hits[0].get("poster_path"):
                    return movie["id"], ty, f"https://image.tmdb.org/t/p/w500{hits[0]['poster_path']}", "found"
            except Exception:
                pass
        return movie["id"], ty, "", ("missing" if saw_explicit_miss else "error")

    cache_dirty = False
    quota_exceeded = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mid, ty, poster_url, status in pool.map(lookup_one, to_fetch):
            if status == "quota":
                quota_exceeded = True
                continue
            if status == "found" and poster_url:
                found[mid] = poster_url
                if not mid.startswith("omdb-live-"):
                    m = engine.movie_by_id.get(mid)
                    if m:
                        m["poster_url"] = poster_url
                    entry = cache.get(ty, {})
                    entry["poster_url"] = poster_url
                    entry.pop("poster_missing", None)
                    cache[ty] = entry
                    engine.db.update_artwork(mid, poster_url=poster_url)
                    cache_dirty = True
            elif status == "missing" and ty:
                # Only cache explicit OMDb "Poster: N/A" misses — NEVER transient errors or rate limits!
                entry = cache.get(ty, {})
                entry["poster_missing"] = True
                cache[ty] = entry
                cache_dirty = True

    if cache_dirty:
        omdb._save_json(omdb.cache_path, cache)

    return {"posters": found, "provider": "omdb" if has_omdb else "tmdb", "quota_exceeded": quota_exceeded}


@app.post("/api/omdb/clear-cache")
def omdb_clear_cache():
    return {"ok": True}


@app.get("/api/onboarding")
def get_onboarding():
    """Return 12 diverse starter films + live top 4 AI preview for interactive onboarding."""
    profile = engine.get_profile()
    preview = engine.recommend(mode="hybrid", limit=4)
    return {
        "starters": engine.get_onboarding_movies(),
        "total_rated": profile["total_rated"],
        "target_count": 3,
        "preview": preview["results"],
        "cold_start": preview["cold_start"],
    }


_eval_cache: dict[str, object] = {"n_movies": -1, "report": None}


@app.get("/api/evaluation")
def get_evaluation(refresh: bool = Query(False)):
    """Run (and cache) reproducible offline Precision@K / Recall@K / NDCG@K evaluation."""
    if refresh or _eval_cache["report"] is None or _eval_cache["n_movies"] != engine.n_movies:
        _eval_cache["report"] = evaluate_models(engine, ks=(5, 10, 20), test_ratio=0.20, seed=42)
        _eval_cache["n_movies"] = engine.n_movies
    return _eval_cache["report"]


@app.get("/api/library/status")
def library_status():
    return {
        "meta": engine.get_meta(),
        "counts": engine.db.get_counts(),
        "imdb_import": imdb_importer.get_progress(),
    }


@app.post("/api/library/import-imdb")
def library_import_imdb(payload: IMDbImportRequest):
    progress = imdb_importer.start_import(
        min_votes=payload.min_votes,
        max_movies=payload.max_movies,
        include_directors=payload.include_directors,
    )
    return {"imdb_import": progress}


@app.get("/api/library/import-progress")
def library_import_progress():
    progress = imdb_importer.get_progress()
    return {
        "imdb_import": progress,
        "meta": engine.get_meta() if not progress["running"] else None,
    }


@app.post("/api/library/clear-imdb")
def library_clear_imdb():
    removed = engine.db.clear_imdb()
    meta = engine.reload_catalog(sync_base=False)
    return {"removed": removed, "meta": meta, "counts": engine.db.get_counts()}


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
