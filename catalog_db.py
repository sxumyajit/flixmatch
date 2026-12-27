"""
SQLite + FTS5 indexed movie catalog store for ReelSense AI.

Replaces loading the entire catalog from a flat JSON file so the app scales
smoothly from 422 curated films to 50,000 - 500,000+ IMDb/TMDB films with:
- Instant B-tree index filtering (year, runtime, rating, votes, source, language)
- Instant FTS5 full-text search across title, director, cast, genres, moods, keywords
- Constant low memory usage and paginated Discover queries
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

DECADE_MAP = {
    "1920s": (1920, 1929),
    "1930s": (1930, 1939),
    "1940s": (1940, 1949),
    "1950s": (1950, 1959),
    "1960s": (1960, 1969),
    "1970s": (1970, 1979),
    "1980s": (1980, 1989),
    "1990s": (1990, 1999),
    "2000s": (2000, 2009),
    "2010s": (2010, 2019),
    "2020s": (2020, 2029),
}


def norm_title_year(title: str, year: int | str) -> str:
    return f"{re.sub(r'[^a-z0-9]+', '', title.lower())}:{year}"


class CatalogDB:
    """Indexed SQLite + FTS5 storage backend for large movie catalogs."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.fts_enabled = False
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-32768;")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS movies (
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
                    source TEXT NOT NULL DEFAULT 'curated',
                    media_type TEXT NOT NULL DEFAULT 'movie'
                )
                """
            )
            # Safe schema migration for existing catalog.db files created before media_type existed
            cols = {r[1] for r in conn.execute("PRAGMA table_info(movies)").fetchall()}
            if "media_type" not in cols:
                conn.execute("ALTER TABLE movies ADD COLUMN media_type TEXT NOT NULL DEFAULT 'movie'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_ty ON movies(title_year_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_year ON movies(year)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_runtime ON movies(runtime)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_rating ON movies(rating DESC, votes DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_source ON movies(source)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_lang ON movies(language)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_media_type ON movies(media_type)")
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS movies_fts USING fts5(
                        id UNINDEXED,
                        title,
                        director,
                        cast_text,
                        genres_text,
                        moods_text,
                        keywords_text,
                        overview,
                        tokenize='porter unicode61'
                    )
                    """
                )
                self.fts_enabled = True
            except sqlite3.OperationalError:
                self.fts_enabled = False
            conn.commit()

    def _row_to_movie(self, row: sqlite3.Row) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "year": row["year"],
            "runtime": row["runtime"],
            "rating": float(row["rating"]),
            "votes": int(row["votes"] or 0),
            "genres": json.loads(row["genres_json"]),
            "moods": json.loads(row["moods_json"]),
            "director": row["director"],
            "cast": json.loads(row["cast_json"]),
            "country": row["country"],
            "language": row["language"],
            "tagline": row["tagline"],
            "overview": row["overview"],
            "keywords": json.loads(row["keywords_json"]),
            "palette": json.loads(row["palette_json"]),
            "source": row["source"],
            "media_type": row["media_type"] if "media_type" in row.keys() and row["media_type"] else "movie",
        }
        if row["poster_url"]:
            out["poster_url"] = row["poster_url"]
        if row["backdrop_url"]:
            out["backdrop_url"] = row["backdrop_url"]
        if row["trailer_url"]:
            out["trailer_url"] = row["trailer_url"]
        if row["tmdb_id"] is not None:
            out["tmdb_id"] = int(row["tmdb_id"])
        if row["imdb_id"]:
            out["imdb_id"] = row["imdb_id"]
        return out

    def _movie_to_tuple(self, m: dict[str, Any]) -> tuple[Any, ...]:
        return (
            m["id"],
            m["title"],
            norm_title_year(m["title"], m["year"]),
            int(m["year"]),
            int(m.get("runtime") or 100),
            float(m.get("rating") or 7.0),
            int(m.get("votes") or 0),
            json.dumps(m.get("genres") or ["Drama"], ensure_ascii=False),
            json.dumps(m.get("moods") or ["Thoughtful"], ensure_ascii=False),
            m.get("director") or "Unknown",
            json.dumps(m.get("cast") or [], ensure_ascii=False),
            m.get("country") or "International",
            m.get("language") or "English",
            m.get("tagline") or "",
            m.get("overview") or "",
            json.dumps(m.get("keywords") or [], ensure_ascii=False),
            json.dumps(m.get("palette") or ["#2b3440", "#0c0f14", "#e8a849"]),
            m.get("poster_url") or "",
            m.get("backdrop_url") or "",
            m.get("trailer_url") or "",
            m.get("tmdb_id"),
            m.get("imdb_id"),
            m.get("source") or "curated",
            m.get("media_type") or "movie",
        )

    def sync_base_sources(
        self,
        curated_movies: list[dict[str, Any]],
        tmdb_movies: list[dict[str, Any]],
        poster_cache: dict[str, dict[str, Any]],
    ) -> dict[str, int]:
        """Upsert curated and TMDB-synced movies while preserving IMDb bulk entries."""
        with self.connect() as conn:
            # Remove prior curated/tmdb rows cleanly so edits/clears reflect immediately
            conn.execute("DELETE FROM movies WHERE source IN ('curated', 'tmdb')")

            seen_ty: set[str] = set()
            rows: list[tuple[Any, ...]] = []
            cur_count = 0
            tmdb_count = 0

            for raw in curated_movies:
                m = dict(raw)
                m["source"] = "curated"
                ty = norm_title_year(m["title"], m["year"])
                art = poster_cache.get(ty, {})
                if art:
                    if art.get("poster_url"):
                        m["poster_url"] = art["poster_url"]
                    if art.get("backdrop_url"):
                        m["backdrop_url"] = art["backdrop_url"]
                    if art.get("trailer_url"):
                        m["trailer_url"] = art["trailer_url"]
                    if art.get("tmdb_id"):
                        m["tmdb_id"] = art["tmdb_id"]
                rows.append(self._movie_to_tuple(m))
                seen_ty.add(ty)
                cur_count += 1

            for raw in tmdb_movies:
                m = dict(raw)
                ty = norm_title_year(m.get("title", ""), m.get("year", ""))
                if ty in seen_ty:
                    continue
                m["source"] = "tmdb"
                art = poster_cache.get(ty, {})
                if art:
                    m.setdefault("poster_url", art.get("poster_url", ""))
                    m.setdefault("backdrop_url", art.get("backdrop_url", ""))
                    m.setdefault("trailer_url", art.get("trailer_url", ""))
                rows.append(self._movie_to_tuple(m))
                seen_ty.add(ty)
                tmdb_count += 1

            conn.executemany(
                """
                INSERT OR REPLACE INTO movies (
                    id, title, title_year_key, year, runtime, rating, votes,
                    genres_json, moods_json, director, cast_json, country, language,
                    tagline, overview, keywords_json, palette_json,
                    poster_url, backdrop_url, trailer_url, tmdb_id, imdb_id, source, media_type
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )

            # Remove any IMDb duplicates that overlap curated/TMDB titles
            if seen_ty:
                placeholders = ",".join("?" for _ in seen_ty)
                conn.execute(
                    f"DELETE FROM movies WHERE source='imdb' AND title_year_key IN ({placeholders})",
                    list(seen_ty),
                )

            # Attach cached posters to IMDb rows too so already-fetched artwork appears instantly!
            if poster_cache:
                poster_updates = [
                    (art["poster_url"], ty)
                    for ty, art in poster_cache.items()
                    if art.get("poster_url")
                ]
                if poster_updates:
                    conn.executemany(
                        "UPDATE movies SET poster_url = ? WHERE title_year_key = ? AND poster_url = ''",
                        poster_updates,
                    )

            conn.commit()
        self.rebuild_fts()
        return {"curated": cur_count, "tmdb": tmdb_count}

    def bulk_insert_imdb(self, movies: list[dict[str, Any]], existing_ty: set[str]) -> int:
        """Fast batched insert of IMDb-imported movies."""
        rows = []
        for m in movies:
            ty = norm_title_year(m["title"], m["year"])
            if ty in existing_ty:
                continue
            existing_ty.add(ty)
            rows.append(self._movie_to_tuple(m))
        if not rows:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO movies (
                    id, title, title_year_key, year, runtime, rating, votes,
                    genres_json, moods_json, director, cast_json, country, language,
                    tagline, overview, keywords_json, palette_json,
                    poster_url, backdrop_url, trailer_url, tmdb_id, imdb_id, source, media_type
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )
            conn.commit()
        return len(rows)

    def get_existing_title_years(self) -> set[str]:
        with self.connect() as conn:
            return {r[0] for r in conn.execute("SELECT title_year_key FROM movies")}

    def clear_imdb(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM movies WHERE source='imdb'")
            removed = cur.rowcount
            conn.commit()
        self.rebuild_fts()
        return removed

    def rebuild_fts(self) -> None:
        if not self.fts_enabled:
            return
        with self.connect() as conn:
            conn.execute("PRAGMA cache_size=-65536;")
            conn.execute("DELETE FROM movies_fts")
            conn.execute(
                """
                INSERT INTO movies_fts (
                    id, title, director, cast_text, genres_text, moods_text, keywords_text, overview
                )
                SELECT
                    id, title, director, cast_json, genres_json, moods_json, keywords_json, overview
                FROM movies
                """
            )
            conn.commit()

    def iter_all_movies(self) -> list[dict[str, Any]]:
        """Load movies ordered consistently: curated first, then tmdb, then imdb by rating/votes."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM movies
                ORDER BY
                    CASE source WHEN 'curated' THEN 0 WHEN 'tmdb' THEN 1 ELSE 2 END,
                    rating DESC, votes DESC, year DESC
                """
            ).fetchall()
            return [self._row_to_movie(r) for r in rows]

    def get_movie(self, movie_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
            return self._row_to_movie(row) if row else None

    def update_artwork(
        self,
        movie_id: str,
        poster_url: str = "",
        backdrop_url: str = "",
        trailer_url: str = "",
    ) -> None:
        """Persist lazily fetched poster/backdrop/trailer URLs permanently into SQLite."""
        sets = []
        params: list[Any] = []
        if poster_url:
            sets.append("poster_url = ?")
            params.append(poster_url)
        if backdrop_url:
            sets.append("backdrop_url = ?")
            params.append(backdrop_url)
        if trailer_url:
            sets.append("trailer_url = ?")
            params.append(trailer_url)
        if not sets:
            return
        params.append(movie_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE movies SET {', '.join(sets)} WHERE id = ?", params)
            conn.commit()

    def _build_fts_query(self, raw: str) -> str:
        tokens = re.findall(r"[a-zA-Z0-9]+", raw.strip())
        if not tokens:
            return ""
        return " AND ".join(f"{tok}*" for tok in tokens[:8])

    def filter_movie_ids(
        self,
        search: str = "",
        genre: str = "",
        mood: str = "",
        decade: str = "",
        language: str = "",
        source: str = "",
        media_type: str = "",
        max_runtime: int | None = None,
        min_runtime: int | None = None,
        min_rating: float = 0.0,
        year_range: tuple[int, int] | None = None,
    ) -> list[str]:
        """Stage 1 indexed aisle filter: quickly narrows catalog via SQLite + FTS5."""
        clauses: list[str] = []
        params: list[Any] = []

        use_fts = bool(search.strip()) and self.fts_enabled
        if use_fts:
            fts_q = self._build_fts_query(search)
            if fts_q:
                clauses.append("m.id IN (SELECT id FROM movies_fts WHERE movies_fts MATCH ?)")
                params.append(fts_q)
            else:
                use_fts = False

        if search.strip() and not use_fts:
            like = f"%{search.strip()}%"
            clauses.append(
                "(m.title LIKE ? OR m.director LIKE ? OR m.cast_json LIKE ? OR m.overview LIKE ? OR m.keywords_json LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        if genre:
            clauses.append("m.genres_json LIKE ?")
            params.append(f'%"{genre}"%')
        if mood:
            clauses.append("m.moods_json LIKE ?")
            params.append(f'%"{mood}"%')
        if language:
            clauses.append("LOWER(m.language) = LOWER(?)")
            params.append(language)
        if source:
            clauses.append("m.source = ?")
            params.append(source)
        if media_type:
            clauses.append("m.media_type = ?")
            params.append(media_type)
        if max_runtime is not None:
            clauses.append("m.runtime <= ?")
            params.append(int(max_runtime))
        if min_runtime is not None:
            clauses.append("m.runtime >= ?")
            params.append(int(min_runtime))
        if min_rating:
            clauses.append("m.rating >= ?")
            params.append(float(min_rating))

        dec_range = year_range or DECADE_MAP.get(decade)
        if dec_range:
            clauses.append("m.year BETWEEN ? AND ?")
            params.extend([int(dec_range[0]), int(dec_range[1])])

        sql = "SELECT m.id FROM movies m"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        with self.connect() as conn:
            return [r[0] for r in conn.execute(sql, params)]

    def query_movies(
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
        """Fast paginated Discover query backed by SQLite indexes + FTS5."""
        clauses: list[str] = []
        params: list[Any] = []

        use_fts = bool(search.strip()) and self.fts_enabled
        if use_fts:
            fts_q = self._build_fts_query(search)
            if fts_q:
                clauses.append("m.id IN (SELECT id FROM movies_fts WHERE movies_fts MATCH ?)")
                params.append(fts_q)
            else:
                use_fts = False

        if search.strip() and not use_fts:
            like = f"%{search.strip()}%"
            clauses.append(
                "(m.title LIKE ? OR m.director LIKE ? OR m.cast_json LIKE ? OR m.overview LIKE ? OR m.keywords_json LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        if genre:
            clauses.append("m.genres_json LIKE ?")
            params.append(f'%"{genre}"%')
        if mood:
            clauses.append("m.moods_json LIKE ?")
            params.append(f'%"{mood}"%')
        if language:
            clauses.append("LOWER(m.language) = LOWER(?)")
            params.append(language)
        if source:
            clauses.append("m.source = ?")
            params.append(source)
        if media_type:
            clauses.append("m.media_type = ?")
            params.append(media_type)
        if min_rating and float(min_rating) > 0:
            clauses.append("m.rating >= ?")
            params.append(float(min_rating))

        dec_range = DECADE_MAP.get(decade)
        if dec_range:
            clauses.append("m.year BETWEEN ? AND ?")
            params.extend([int(dec_range[0]), int(dec_range[1])])

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        order_map = {
            "year_desc": "m.year DESC, m.rating DESC, m.votes DESC",
            "year_asc": "m.year ASC, m.rating DESC",
            "runtime_asc": "m.runtime ASC, m.rating DESC",
            "title": "m.title COLLATE NOCASE ASC",
            "popular": "m.votes DESC, m.rating DESC",
        }
        order_sql = order_map.get(sort_by, "m.rating DESC, m.votes DESC, m.year DESC")

        with self.connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM movies m{where_sql}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT m.* FROM movies m{where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                params + [int(limit), int(offset)],
            ).fetchall()
            return total, [self._row_to_movie(r) for r in rows]

    def get_counts(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT source, COUNT(*) FROM movies GROUP BY source").fetchall()
            by_source = {r[0]: int(r[1]) for r in rows}
            total = sum(by_source.values())
            posters = int(
                conn.execute("SELECT COUNT(*) FROM movies WHERE poster_url != ''").fetchone()[0]
            )
            mt_rows = conn.execute("SELECT media_type, COUNT(*) FROM movies GROUP BY media_type").fetchall()
            by_type = {r[0]: int(r[1]) for r in mt_rows}
        db_size_mb = (
            round(self.db_path.stat().st_size / (1024 * 1024), 2)
            if self.db_path.exists()
            else 0.0
        )
        return {
            "total": total,
            "curated": by_source.get("curated", 0),
            "tmdb": by_source.get("tmdb", 0),
            "imdb": by_source.get("imdb", 0),
            "movies_only": by_type.get("movie", 0),
            "series_count": by_type.get("series", 0),
            "with_posters": posters,
            "fts_enabled": self.fts_enabled,
            "db_size_mb": db_size_mb,
        }
