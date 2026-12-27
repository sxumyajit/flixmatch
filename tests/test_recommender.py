"""Tests for the HybridMovieRecommender engine."""

from __future__ import annotations

import gzip
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from evaluate import evaluate_models
from imdb_importer import IMDbBulkImporter
from omdb_client import OMDbClient
from recommender import HybridMovieRecommender
from tmdb_client import TMDBClient


@pytest.fixture
def engine(tmp_path: Path) -> HybridMovieRecommender:
    data_copy = tmp_path / "data"
    data_copy.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PROJECT_ROOT / "data" / "movies.json", data_copy / "movies.json")
    shutil.copy2(PROJECT_ROOT / "data" / "sample_users.json", data_copy / "sample_users.json")
    return HybridMovieRecommender(data_dir=data_copy)


def test_metadata_and_dataset_integrity(engine: HybridMovieRecommender):
    meta = engine.get_meta()
    assert meta["total_movies"] >= 400
    assert meta["curated_movies"] >= 400
    assert meta["total_seed_users"] >= 70
    assert meta["vocab_size"] > 5000
    assert "Sci-Fi" in meta["genres"]
    assert "Cozy" in meta["moods"]


def test_cold_start_recommendations(engine: HybridMovieRecommender):
    res = engine.recommend(mode="hybrid", limit=12)
    assert res["cold_start"] is True
    assert len(res["results"]) == 12
    # Should be high quality and unique
    ids = [m["id"] for m in res["results"]]
    assert len(set(ids)) == 12
    assert res["results"][0]["rating"] >= 8.0


def test_scifi_personalization_adapts_hybrid_content_and_cf(engine: HybridMovieRecommender):
    engine.apply_preset("scifi-mindbenders")
    for mode in ("hybrid", "content", "collaborative"):
        res = engine.recommend(mode=mode, limit=10)
        assert res["cold_start"] is False
        assert len(res["results"]) == 10
        # Rated movies should be excluded by default
        rated_ids = set(engine.user_state["ratings"].keys())
        assert not (rated_ids & {m["id"] for m in res["results"]})
        # Sci-Fi / Mystery / Thriller should dominate top picks
        relevant = sum(
            1 for m in res["results"]
            if set(m["genres"]) & {"Sci-Fi", "Mystery", "Thriller"}
        )
        assert relevant >= 6, f"Mode {mode} returned only {relevant}/10 relevant movies"


def test_cozy_preset_shifts_recommendations(engine: HybridMovieRecommender):
    engine.apply_preset("cozy-feelgood")
    res = engine.recommend(mode="hybrid", limit=10)
    cozy_hits = sum(
        1 for m in res["results"]
        if set(m["moods"]) & {"Cozy", "Feel-Good", "Whimsical", "Dreamy"}
    )
    assert cozy_hits >= 7


def test_vibe_search_parses_cues_and_negations(engine: HybridMovieRecommender):
    res = engine.search_vibe("short cozy 90s comedy, not horror", limit=10)
    parsed = res["parsed"]
    assert parsed["max_runtime"] == 110
    assert parsed["year_range"] == [1990, 1999]
    assert "horror" in parsed["negated"]
    assert len(res["results"]) == 10
    for m in res["results"]:
        assert "Horror" not in m["genres"]
    # Top match should respect short runtime & cozy vibe
    assert res["results"][0]["runtime"] <= 110


def test_rating_watchlist_dismiss_persistence(engine: HybridMovieRecommender):
    engine.rate_movie("arrival", 5)
    engine.toggle_watchlist("dune-part-two", add=True)
    engine.dismiss_movie("the-shining")

    # Reload from disk
    reloaded = HybridMovieRecommender(data_dir=engine.data_dir)
    profile = reloaded.get_profile()
    assert profile["total_rated"] == 1
    assert profile["watchlist_count"] == 1
    assert profile["dismissed_count"] == 1
    assert reloaded.user_state["ratings"]["arrival"] == 5

    # Dismissed movie must not appear in recommendations
    rec_ids = {m["id"] for m in reloaded.recommend(limit=50)["results"]}
    assert "the-shining" not in rec_ids


def test_similar_movies_are_meaningful(engine: HybridMovieRecommender):
    detail = engine.get_movie_detail("inception")
    assert detail is not None
    sim_ids = {m["id"] for m in detail["similar"]}
    assert "inception" not in sim_ids
    assert sim_ids & {"memento", "the-prestige", "interstellar", "the-matrix", "shutter-island", "coherence"}


def test_reset_clears_state(engine: HybridMovieRecommender):
    engine.apply_preset("noir-crime")
    engine.toggle_watchlist("heat", add=True)
    profile = engine.reset_state()
    assert profile["total_rated"] == 0
    assert profile["watchlist_count"] == 0
    assert profile["personalization_level"] == "Starter"


def test_tmdb_merge_cache_and_reload(engine: HybridMovieRecommender):
    client = TMDBClient(data_dir=engine.data_dir)
    assert client.get_status()["configured"] is False

    # Normalize a realistic TMDB movie payload
    fake_detail = {
        "id": 999001,
        "title": "Orbital Echoes",
        "release_date": "2025-05-16",
        "runtime": 118,
        "vote_average": 8.3,
        "genres": [{"name": "Science Fiction"}, {"name": "Mystery"}],
        "tagline": "Every transmission remembers.",
        "overview": "A deep-space radio archivist intercepts a looping distress message tied to a forgotten moon colony and a shocking twist.",
        "poster_path": "/orbital_poster.jpg",
        "backdrop_path": "/orbital_bg.jpg",
        "original_language": "en",
        "production_countries": [{"name": "United States of America"}],
        "credits": {
            "crew": [{"job": "Director", "name": "Elena Vance"}],
            "cast": [{"name": "Actor One"}, {"name": "Actor Two"}],
        },
        "keywords": {"keywords": [{"name": "time loop"}, {"name": "space"}]},
        "videos": {
            "results": [
                {"site": "YouTube", "type": "Trailer", "official": True, "key": "abc123XYZ"}
            ]
        },
    }
    normalized = client._normalize_detail(fake_detail)
    assert normalized is not None
    assert "Sci-Fi" in normalized["genres"]
    assert "Mind-Bending" in normalized["moods"]
    assert normalized["poster_url"].endswith("/orbital_poster.jpg")
    assert normalized["trailer_url"] == "https://www.youtube.com/watch?v=abc123XYZ"

    # Persist synced movie + cached poster for existing curated movie Inception
    client._save_json(client.tmdb_movies_path, [normalized])
    client.cache["inception:2010"] = {
        "tmdb_id": 27205,
        "poster_url": "https://image.tmdb.org/t/p/w500/inception.jpg",
        "backdrop_url": "https://image.tmdb.org/t/p/w1280/inception_bg.jpg",
        "trailer_url": "https://www.youtube.com/watch?v=YoHD9XEInc0",
    }
    client._save_json(client.cache_path, client.cache)

    before = engine.get_meta()["total_movies"]
    meta_after = engine.reload_catalog()
    assert meta_after["total_movies"] == before + 1
    assert meta_after["tmdb_synced_movies"] == 1
    assert meta_after["movies_with_posters"] == 2

    # Ensure both the curated artwork and synced movie are live in recommendations/details
    inc = engine.get_movie_detail("inception")
    assert inc["poster_url"].endswith("/inception.jpg")
    assert inc["trailer_url"].startswith("https://www.youtube.com/watch?v=")
    synced_detail = engine.get_movie_detail(normalized["id"])
    assert synced_detail["source"] == "tmdb"
    assert len(synced_detail["similar"]) >= 5

    # Clearing synced movies reverts cleanly
    removed = client.clear_synced_movies()
    assert removed == 1
    assert engine.reload_catalog()["total_movies"] == before


def test_two_stage_sparse_pipeline_and_imdb_bulk_import(engine: HybridMovieRecommender, tmp_path: Path):
    meta = engine.get_meta()
    assert meta["index_mode"] == "sparse_csr"
    assert meta["fts_enabled"] is True
    assert meta["sparse_memory_mb"] < 5.0

    # Build synthetic local IMDb .tsv.gz archive (1,200 movies)
    imdb_dir = tmp_path / "imdb_files"
    imdb_dir.mkdir()

    def write_gz(name: str, lines: list[str]) -> None:
        with gzip.open(imdb_dir / name, "wt", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    ratings_lines = ["tconst\taverageRating\tnumVotes"]
    basics_lines = ["tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres"]
    crew_lines = ["tconst\tdirectors\twriters"]
    names_lines = ["nconst\tprimaryName\tbirthYear\tdeathYear\tprimaryProfession\tknownForTitles"]

    genre_combos = ["Sci-Fi,Thriller", "Comedy,Romance", "Crime,Drama", "Horror,Mystery", "Action,Adventure", "Drama"]
    for i in range(1200):
        tc = f"tt{9000000 + i}"
        nc = f"nm{8000000 + (i % 50)}"
        yr = 1950 + (i % 75)
        rt = 85 + (i % 65)
        rating = round(6.2 + (i % 28) * 0.1, 1)
        votes = 1200 + (i * 37)
        g = genre_combos[i % len(genre_combos)]
        ratings_lines.append(f"{tc}\t{rating}\t{votes}")
        basics_lines.append(f"{tc}\tmovie\tArchive Film {i}\tArchive Film {i}\t0\t{yr}\t\\N\t{rt}\t{g}")
        crew_lines.append(f"{tc}\t{nc}\t\\N")
    for k in range(50):
        names_lines.append(f"nm{8000000 + k}\tDirector Sample {k}\t1960\t\\N\tdirector\t\\N")

    write_gz("title.ratings.tsv.gz", ratings_lines)
    write_gz("title.basics.tsv.gz", basics_lines)
    write_gz("title.crew.tsv.gz", crew_lines)
    write_gz("name.basics.tsv.gz", names_lines)

    before = engine.get_meta()["total_movies"]
    importer = IMDbBulkImporter(
        db=engine.db,
        on_complete=lambda: engine.reload_catalog(sync_base=False),
    )
    importer._run_import(min_votes=1000, max_movies=1200, include_directors=True, local_dir=imdb_dir)
    prog = importer.get_progress()
    assert prog["stage"] == "done"
    assert prog["imported"] == 1200

    meta_after = engine.get_meta()
    assert meta_after["total_movies"] == before + 1200
    assert meta_after["imdb_movies"] == 1200
    assert meta_after["sparse_memory_mb"] < 5.0

    # Verify FTS5 Discover search & pagination
    total, page = engine.list_movies(search="Archive Film 1199", limit=10, offset=0)
    assert total >= 1
    assert page[0]["title"] == "Archive Film 1199"
    assert page[0]["director"].startswith("Director Sample ")

    # Verify two-stage retrieval funnel caps Stage 2 candidates cleanly
    rec = engine.recommend(mode="hybrid", limit=18)
    pipe = rec["pipeline"]
    assert pipe["stage1_total"] == before + 1200
    assert pipe["stage2_candidates"] <= 600
    assert pipe["final_returned"] == 18
    assert pipe["index_mode"] == "sparse_csr"

    # Verify clear_imdb reverts cleanly
    removed = engine.db.clear_imdb()
    assert removed == 1200
    assert engine.reload_catalog(sync_base=False)["total_movies"] == before


def test_min_rating_filter_and_tmdb_live_card(engine: HybridMovieRecommender):
    total_all, _ = engine.list_movies(genre="Sci-Fi", min_rating=0.0, limit=100)
    total_high, high = engine.list_movies(genre="Sci-Fi", min_rating=8.2, limit=100)
    assert 0 < total_high < total_all
    assert all(m["rating"] >= 8.2 for m in high)

    client = TMDBClient(data_dir=engine.data_dir)
    card = client._normalize_summary_card({
        "id": 424242,
        "title": "Dune: Messiah",
        "release_date": "2026-12-18",
        "vote_average": 8.6,
        "vote_count": 1200,
        "genre_ids": [878, 12],
        "original_language": "en",
        "overview": "Paul Atreides faces the weight of empire across Arrakis.",
        "poster_path": "/dune3.jpg",
    })
    assert card["id"] == "tmdb-live-424242"
    assert card["source"] == "tmdb_live"
    assert "Sci-Fi" in card["genres"]
    assert card["poster_url"].endswith("/dune3.jpg")


def test_omdb_normalization_and_merge(engine: HybridMovieRecommender):
    client = OMDbClient(data_dir=engine.data_dir)
    assert client.get_status()["configured"] is False
    norm = client._normalize_detail({
        "Response": "True",
        "imdbID": "tt15239678",
        "Title": "Dune: Part Two",
        "Year": "2024",
        "Runtime": "166 min",
        "imdbRating": "8.5",
        "imdbVotes": "550,000",
        "Genre": "Action, Adventure, Drama",
        "Director": "Denis Villeneuve",
        "Actors": "Timothée Chalamet, Zendaya, Rebecca Ferguson",
        "Plot": "Paul Atreides unites with the Fremen on Arrakis.",
        "Language": "English",
        "Country": "United States",
        "Poster": "https://m.media-amazon.com/images/dune2.jpg",
    })
    assert norm is not None
    assert norm["imdb_id"] == "tt15239678"
    assert norm["runtime"] == 166
    assert norm["votes"] == 550000
    assert norm["poster_url"].endswith("dune2.jpg")


def test_structured_explanations_and_onboarding(engine: HybridMovieRecommender):
    starters = engine.get_onboarding_movies()
    assert len(starters) == 12
    assert len({m["id"] for m in starters}) == 12

    engine.apply_preset("scifi-mindbenders")
    rec = engine.recommend(mode="hybrid", limit=10)
    first = rec["results"][0]
    exp = first["explanation"]
    assert isinstance(exp, dict)
    assert exp["shared_genres"] or exp["shared_moods"] or exp["anchor_movies"]
    assert len(exp["chips"]) >= 1
    assert "sample" in (exp["cf_summary"] or "sample").lower()


def test_offline_evaluation_beats_baseline(engine: HybridMovieRecommender):
    report = evaluate_models(engine, ks=(5, 10), test_ratio=0.20, seed=42)
    assert report["evaluated_profiles"] == 75
    assert "synthetic" in report["data_note"].lower()
    by_id = {m["id"]: m["metrics"] for m in report["models"]}
    assert by_id["hybrid"]["5"]["precision"] > by_id["baseline"]["5"]["precision"] * 2.5
    assert by_id["hybrid"]["5"]["ndcg"] > by_id["baseline"]["5"]["ndcg"] * 2.5
    assert by_id["content"]["10"]["recall"] > by_id["baseline"]["10"]["recall"] * 2.5


def test_media_type_series_import_filter_and_migration(engine: HybridMovieRecommender, tmp_path: Path):
    import sqlite3
    from catalog_db import CatalogDB

    # 1) Legacy DB migration: table without media_type column upgrades safely
    legacy_db_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(legacy_db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE movies (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                title_year_key TEXT NOT NULL,
                year INTEGER NOT NULL,
                runtime INTEGER NOT NULL DEFAULT 100,
                rating REAL NOT NULL DEFAULT 7.0,
                votes INTEGER NOT NULL DEFAULT 0,
                genres_json TEXT NOT NULL,
                moods_json TEXT NOT NULL,
                director TEXT NOT NULL DEFAULT 'Unknown',
                cast_json TEXT NOT NULL DEFAULT '[]',
                country TEXT NOT NULL DEFAULT 'International',
                language TEXT NOT NULL DEFAULT 'English',
                tagline TEXT NOT NULL DEFAULT '',
                overview TEXT NOT NULL DEFAULT '',
                keywords_json TEXT NOT NULL DEFAULT '[]',
                palette_json TEXT NOT NULL DEFAULT '["#2b3440","#0c0f14","#e8a849"]',
                poster_url TEXT NOT NULL DEFAULT '',
                backdrop_url TEXT NOT NULL DEFAULT '',
                trailer_url TEXT NOT NULL DEFAULT '',
                tmdb_id INTEGER,
                imdb_id TEXT,
                source TEXT NOT NULL DEFAULT 'curated'
            )
            """
        )
        conn.execute(
            "INSERT INTO movies (id, title, title_year_key, year, genres_json, moods_json) VALUES (?,?,?,?,?,?)",
            ("legacy-1", "Legacy Film", "legacyfilm:2001", 2001, '["Drama"]', '["Thoughtful"]'),
        )
        conn.commit()
    migrated = CatalogDB(legacy_db_path)
    legacy_item = migrated.get_movie("legacy-1")
    assert legacy_item is not None
    assert legacy_item["media_type"] == "movie"
    assert migrated.get_counts()["movies_only"] == 1
    assert migrated.get_counts()["series_count"] == 0

    # 2) IMDb bulk import accepts movie, tvSeries, tvMiniSeries (with shorter episode runtimes)
    imdb_dir = tmp_path / "imdb_mixed"
    imdb_dir.mkdir()

    def write_gz(name: str, lines: list[str]) -> None:
        with gzip.open(imdb_dir / name, "wt", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    write_gz("title.ratings.tsv.gz", [
        "tconst\taverageRating\tnumVotes",
        "tt1000001\t8.4\t50000",
        "tt1000002\t8.9\t200000",
        "tt1000003\t8.7\t120000",
        "tt1000004\t7.5\t10000",
    ])
    write_gz("title.basics.tsv.gz", [
        "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
        "tt1000001\tmovie\tSample Feature Film\tSample Feature Film\t0\t2021\t\\N\t118\tDrama,Thriller",
        "tt1000002\ttvSeries\tThe Mentalist Sample\tThe Mentalist Sample\t0\t2008\t2015\t43\tCrime,Drama,Mystery",
        "tt1000003\ttvMiniSeries\tLimited Web Drama\tLimited Web Drama\t0\t2022\t2022\t25\tDrama,Mystery",
        "tt1000004\tvideoGame\tIgnored Game\tIgnored Game\t0\t2020\t\\N\t\\N\tAction",
    ])
    write_gz("title.crew.tsv.gz", ["tconst\tdirectors\twriters"])
    write_gz("name.basics.tsv.gz", ["nconst\tprimaryName\tbirthYear\tdeathYear\tprimaryProfession\tknownForTitles"])

    importer = IMDbBulkImporter(
        db=engine.db,
        on_complete=lambda: engine.reload_catalog(sync_base=False),
    )
    importer._run_import(min_votes=1000, max_movies=50, include_directors=False, local_dir=imdb_dir)
    assert importer.get_progress()["stage"] == "done"
    assert importer.get_progress()["imported"] == 3

    meta = engine.get_meta()
    assert meta["series_count"] == 2
    assert meta["movies_only"] == meta["curated_movies"] + 1

    # 3) Filtering by media_type in list_movies and recommend
    s_total, s_rows = engine.list_movies(media_type="series", limit=20)
    assert s_total == 2
    assert all(r["media_type"] == "series" for r in s_rows)
    assert {r["title"] for r in s_rows} == {"The Mentalist Sample", "Limited Web Drama"}

    rec_series = engine.recommend(mode="hybrid", media_type="series", limit=10)
    assert len(rec_series["results"]) == 2
    assert all(r["media_type"] == "series" for r in rec_series["results"])

    # 4) OMDb series normalization keeps media_type='series' and season count
    omdb = OMDbClient(data_dir=engine.data_dir)
    series_norm = omdb._normalize_detail({
        "Response": "True",
        "imdbID": "tt1196946",
        "Title": "The Mentalist",
        "Year": "2008–2015",
        "Type": "series",
        "totalSeasons": "7",
        "Runtime": "43 min",
        "imdbRating": "8.2",
        "imdbVotes": "210,000",
        "Genre": "Crime, Drama, Mystery",
        "Director": "N/A",
        "Writer": "Bruno Heller",
        "Actors": "Simon Baker, Robin Tunney",
        "Plot": "A former psychic helps the CBI solve crimes.",
        "Language": "English",
        "Country": "United States",
        "Poster": "https://m.media-amazon.com/images/mentalist.jpg",
    })
    assert series_norm is not None
    assert series_norm["media_type"] == "series"
    assert series_norm["director"] == "Bruno Heller"
    assert "7 Seasons" in series_norm["tagline"]

    # 5) Additive series_only=True auto-upgrade keeps existing movies and adds only series
    imdb_dir_2 = tmp_path / "imdb_series_only"
    imdb_dir_2.mkdir()

    def write_gz2(name: str, lines: list[str]) -> None:
        with gzip.open(imdb_dir_2 / name, "wt", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    write_gz2("title.ratings.tsv.gz", [
        "tconst\taverageRating\tnumVotes",
        "tt2000001\t8.8\t900000",
        "tt2000002\t9.5\t2100000",
    ])
    write_gz2("title.basics.tsv.gz", [
        "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
        "tt2000001\tmovie\tShould Be Skipped Movie\tShould Be Skipped Movie\t0\t2023\t\\N\t120\tAction",
        "tt2000002\ttvSeries\tBreaking Bad Sample\tBreaking Bad Sample\t0\t2008\t2013\t49\tCrime,Drama,Thriller",
    ])
    write_gz2("title.crew.tsv.gz", ["tconst\tdirectors\twriters"])
    write_gz2("name.basics.tsv.gz", ["nconst\tprimaryName\tbirthYear\tdeathYear\tprimaryProfession\tknownForTitles"])

    importer._run_import(min_votes=1000, max_movies=50, include_directors=False, local_dir=imdb_dir_2, series_only=True)
    assert importer.get_progress()["stage"] == "done"
    assert importer.get_progress()["imported"] == 1
    meta2 = engine.get_meta()
    assert meta2["series_count"] == 3
    assert meta2["movies_only"] == meta["movies_only"]

    # 6) TMDB TV series summary & detail normalization (supports /search/multi on Render!)
    tmdb = TMDBClient(data_dir=engine.data_dir)
    tv_card = tmdb._normalize_tv_summary_card({
        "id": 1396,
        "name": "Breaking Bad",
        "first_air_date": "2008-01-20",
        "vote_average": 8.9,
        "vote_count": 14500,
        "genre_ids": [18, 80],
        "original_language": "en",
        "overview": "A chemistry teacher diagnosed with terminal cancer turns to cooking meth.",
        "poster_path": "/bb.jpg",
        "backdrop_path": "/bb_bg.jpg",
    })
    assert tv_card["id"] == "tmdb-tv-live-1396"
    assert tv_card["media_type"] == "series"
    assert tv_card["year"] == 2008
    assert tv_card["poster_url"].endswith("/bb.jpg")
    tv_detail = tmdb._normalize_tv_detail({
        "id": 5920,
        "name": "The Mentalist",
        "first_air_date": "2008-09-23",
        "last_air_date": "2015-02-18",
        "status": "Ended",
        "episode_run_time": [43],
        "vote_average": 8.2,
        "vote_count": 4200,
        "number_of_seasons": 7,
        "genres": [{"name": "Crime"}, {"name": "Drama"}, {"name": "Mystery"}],
        "created_by": [{"name": "Bruno Heller"}],
        "credits": {"cast": [{"name": "Simon Baker"}, {"name": "Robin Tunney"}], "crew": []},
        "keywords": {"results": [{"name": "detective"}]},
        "videos": {"results": []},
        "original_language": "en",
        "origin_country": ["US"],
        "overview": "A former psychic assists the California Bureau of Investigation.",
        "poster_path": "/mentalist.jpg",
        "backdrop_path": "/mentalist_bg.jpg",
    })
    assert tv_detail is not None
    assert tv_detail["id"] == "tmdb-tv-5920"
    assert tv_detail["media_type"] == "series"
    assert tv_detail["director"] == "Bruno Heller"
    assert "7 Seasons" in tv_detail["tagline"]
    assert tv_detail["year_display"] == "2008–2015"



