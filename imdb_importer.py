"""
Streaming IMDb Non-Commercial Dataset bulk importer for ReelSense AI.

Streams official public IMDb TSV.GZ files from https://datasets.imdbws.com/
in constant low memory and inserts qualifying feature films into SQLite + FTS5:
- title.ratings.tsv.gz  (averageRating, numVotes)
- title.basics.tsv.gz   (titleType, primaryTitle, startYear, runtimeMinutes, genres)
- title.crew.tsv.gz     (optional: director tconst IDs)
- name.basics.tsv.gz    (optional: human director names)

Runs in a background thread with live progress updates so the web UI stays
snappy while importing 10,000 - 250,000+ movies!
"""

from __future__ import annotations

import gzip
import io
import re
import threading
import time
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable

from catalog_db import CatalogDB

IMDB_BASE = "https://datasets.imdbws.com"

GENRE_MAP = {
    "Sci-Fi": "Sci-Fi",
    "Film-Noir": "Crime",
    "Short": "Drama",
}

GENRE_MOODS = {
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
    "Western": ["Atmospheric", "Epic"],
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


def _slugify(title: str, tconst: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "film"
    return f"imdb-{base}-{tconst}"


def _infer_moods(genres: list[str], rating: float, year: int, runtime: int) -> list[str]:
    moods: list[str] = []
    for g in genres:
        for mo in GENRE_MOODS.get(g, []):
            if mo not in moods:
                moods.append(mo)
    if year <= 1989 and "Nostalgic" not in moods and len(moods) < 4:
        moods.append("Nostalgic")
    if rating >= 8.0 and "Epic" not in moods and len(moods) < 4:
        moods.append("Epic")
    if runtime <= 98 and "Feel-Good" in moods and "Cozy" not in moods:
        moods.append("Cozy")
    return moods[:3] or ["Thoughtful", "Atmospheric"]


def _open_stream(source_url_or_path: str):
    if source_url_or_path.startswith("http"):
        req = urllib.request.Request(
            source_url_or_path, headers={"User-Agent": "FlixMatch/3.0"}
        )
        return urllib.request.urlopen(req, timeout=60)
    return open(source_url_or_path, "rb")


def _iter_gzip_lines_fast(raw_stream, chunk_size: int = 1 << 20, on_progress: Callable[[int], None] | None = None):
    """High-speed buffered streaming gzip line reader using zlib directly (~3-5x faster than gzip.GzipFile)."""
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    buf = b""
    bytes_read = 0
    last_report = 0
    reader = io.BufferedReader(raw_stream, buffer_size=chunk_size) if not isinstance(raw_stream, io.BufferedReader) else raw_stream
    while True:
        chunk = reader.read(chunk_size)
        if not chunk:
            break
        bytes_read += len(chunk)
        if on_progress and (bytes_read - last_report >= (4 << 20)):
            last_report = bytes_read
            on_progress(bytes_read)
        data = decomp.decompress(chunk)
        if not data:
            continue
        buf += data
        lines = buf.split(b"\n")
        buf = lines.pop()
        if lines:
            yield lines
    tail = decomp.flush()
    if tail:
        buf += tail
    if buf:
        yield [buf]
    if on_progress:
        on_progress(bytes_read)


class IMDbBulkImporter:
    """Downloads and streams IMDb feature-film datasets into CatalogDB."""

    def __init__(self, db: CatalogDB, on_complete: Callable[[], Any] | None = None):
        self.db = db
        self.on_complete = on_complete
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.progress: dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "message": "Ready to import IMDb bulk archive.",
            "percent": 0,
            "scanned": 0,
            "imported": 0,
            "error": None,
        }

    def get_progress(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.progress)

    def _set_progress(self, **kwargs: Any) -> None:
        with self._lock:
            self.progress.update(kwargs)

    def start_import(
        self,
        min_votes: int = 300,
        max_movies: int = 50000,
        include_directors: bool = False,
        local_dir: Path | str | None = None,
        series_only: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if self.progress["running"]:
                return dict(self.progress)
            label = "TV series, web series & mini-series" if series_only else "movies, TV series & mini-series"
            self.progress = {
                "running": True,
                "stage": "ratings",
                "message": f"Auto-loading IMDb {label}...",
                "percent": 2,
                "scanned": 0,
                "imported": 0,
                "error": None,
            }

        self._thread = threading.Thread(
            target=self._run_import,
            args=(int(min_votes), int(max_movies), bool(include_directors), local_dir, bool(series_only)),
            daemon=True,
        )
        self._thread.start()
        return self.get_progress()

    def _source(self, filename: str, local_dir: Path | str | None) -> str:
        if local_dir:
            p = Path(local_dir) / filename
            if p.exists():
                return str(p)
        return f"{IMDB_BASE}/{filename}"

    def _run_import(
        self,
        min_votes: int,
        max_movies: int,
        include_directors: bool,
        local_dir: Path | str | None,
        series_only: bool = False,
    ) -> None:
        t_start = time.perf_counter()
        try:
            # 1) Stream ratings first (~8 MB — filters out low-vote noise cleanly!)
            self._set_progress(
                stage="ratings",
                message="Step 1/3: Reading IMDb ratings & vote counts…" if not include_directors else "Step 1/4: Reading IMDb ratings & vote counts…",
                percent=5,
            )
            ratings: dict[bytes, tuple[float, int]] = {}
            ratings_src = self._source("title.ratings.tsv.gz", local_dir)
            first_line = True
            with _open_stream(ratings_src) as raw:
                for batch_lines in _iter_gzip_lines_fast(raw, chunk_size=512 << 10):
                    for line in batch_lines:
                        if first_line:
                            first_line = False
                            continue
                        if not line:
                            continue
                        parts = line.split(b"\t")
                        if len(parts) < 3:
                            continue
                        try:
                            votes = int(parts[2])
                            if votes < min_votes:
                                continue
                            rating = float(parts[1])
                            ratings[parts[0]] = (rating, votes)
                        except ValueError:
                            continue

            # Keep a generous ratings pool so tvEpisode rows don't crowd out real movies & series
            pool_cap = max(max_movies * 8, 250000)
            if max_movies > 0 and len(ratings) > pool_cap:
                top_items = sorted(ratings.items(), key=lambda kv: kv[1][1], reverse=True)[:pool_cap]
                ratings = dict(top_items)

            # 2) Fast bytes-first scan of title.basics.tsv.gz — skips decode/split for ~97% of 11.5M rows!
            allowed_types = (b"tvSeries", b"tvMiniSeries") if series_only else (b"movie", b"tvSeries", b"tvMiniSeries")
            kind_desc = "TV & web series" if series_only else "movies, TV & web series"
            total_steps = 4 if include_directors else 3
            basics_pct_lo = 12
            basics_pct_hi = 56 if include_directors else 78
            self._set_progress(
                stage="basics",
                message=f"Step 2/{total_steps}: Streaming {kind_desc} ({len(ratings):,} rated candidates)…",
                percent=basics_pct_lo,
            )
            candidates: dict[bytes, dict[str, Any]] = {}
            basics_src = self._source("title.basics.tsv.gz", local_dir)
            scanned = 0
            first_line = True
            with _open_stream(basics_src) as raw:
                content_len = int(raw.headers.get("Content-Length") or 0) if hasattr(raw, "headers") else (Path(basics_src).stat().st_size if not basics_src.startswith("http") else 0)
                t_basics = time.perf_counter()

                def on_basics_bytes(b_read: int) -> None:
                    frac = min(1.0, b_read / content_len) if content_len > 0 else 0.0
                    pct = int(basics_pct_lo + frac * (basics_pct_hi - basics_pct_lo)) if content_len > 0 else basics_pct_lo + 10
                    mb = b_read / (1024 * 1024)
                    elapsed = max(time.perf_counter() - t_basics, 0.1)
                    speed = mb / elapsed
                    tot_mb_txt = f" / {content_len / (1024 * 1024):.0f} MB" if content_len > 0 else ""
                    self._set_progress(
                        percent=pct,
                        scanned=scanned,
                        message=f"Step 2/{total_steps}: Streaming {kind_desc} ({mb:.0f}{tot_mb_txt} · {speed:.1f} MB/s · {len(candidates):,} matched)…",
                    )

                for batch_lines in _iter_gzip_lines_fast(raw, chunk_size=1 << 20, on_progress=on_basics_bytes):
                    for line in batch_lines:
                        if first_line:
                            first_line = False
                            continue
                        scanned += 1
                        tab = line.find(b"\t")
                        if tab == -1:
                            continue
                        tc_b = line[:tab]
                        if tc_b not in ratings:
                            continue
                        # Only decode & split the ~3% of lines that actually passed min_votes!
                        parts = line.split(b"\t")
                        if len(parts) < 9:
                            continue
                        title_type_b = parts[1]
                        if title_type_b not in allowed_types:
                            continue
                        if parts[4] == b"1":  # skip adult titles
                            continue
                        year_b = parts[5]
                        if year_b == b"\\N" or not year_b.isdigit():
                            continue
                        year = int(year_b)
                        if year < 1915 or year > 2027:
                            continue
                        rt_b = parts[7]
                        is_series = title_type_b in (b"tvSeries", b"tvMiniSeries")
                        runtime = int(rt_b) if rt_b.isdigit() else (45 if is_series else 100)
                        min_rt = 18 if is_series else 45
                        if runtime < min_rt or runtime > 360:
                            continue
                        title = parts[2].decode("utf-8", errors="ignore").strip()
                        if not title:
                            continue
                        raw_genres = parts[8].decode("utf-8", errors="ignore")
                        genres = []
                        if raw_genres != "\\N":
                            for g in raw_genres.split(","):
                                g = GENRE_MAP.get(g.strip(), g.strip())
                                if g and g not in genres:
                                    genres.append(g)
                        if not genres:
                            genres = ["Drama"]

                        avg_r, votes = ratings[tc_b]
                        candidates[tc_b] = {
                            "tconst": tc_b.decode("ascii", errors="ignore"),
                            "tconst_b": tc_b,
                            "title": title,
                            "year": year,
                            "runtime": runtime,
                            "rating": round(avg_r, 1),
                            "votes": votes,
                            "genres": genres[:4],
                            "title_type": title_type_b.decode("ascii"),
                            "media_type": "series" if is_series else "movie",
                        }

            # Sort by votes descending and enforce max_movies cap
            selected = sorted(
                candidates.values(), key=lambda x: (x["votes"], x["rating"]), reverse=True
            )
            if max_movies > 0:
                selected = selected[:max_movies]
            selected_ids_b = {m["tconst_b"] for m in selected}

            # 3) Optionally map directors via title.crew + name.basics (~365 MB extra — off by default for 4x faster startup!)
            director_map: dict[bytes, str] = {}
            if include_directors and selected_ids_b:
                self._set_progress(
                    stage="directors",
                    message=f"Step 3/4: Fetching director/creator credits for {len(selected):,} titles…",
                    percent=62,
                    scanned=scanned,
                )
                needed_nconsts: dict[bytes, list[bytes]] = {}
                crew_src = self._source("title.crew.tsv.gz", local_dir)
                first_line = True
                with _open_stream(crew_src) as raw:
                    for batch_lines in _iter_gzip_lines_fast(raw, chunk_size=1 << 20):
                        for line in batch_lines:
                            if first_line:
                                first_line = False
                                continue
                            tab = line.find(b"\t")
                            if tab == -1:
                                continue
                            tc_b = line[:tab]
                            if tc_b not in selected_ids_b:
                                continue
                            tab2 = line.find(b"\t", tab + 1)
                            dirs = line[tab + 1:tab2] if tab2 != -1 else line[tab + 1:]
                            if dirs and dirs != b"\\N":
                                comma = dirs.find(b",")
                                first_dir = dirs[:comma].strip() if comma != -1 else dirs.strip()
                                needed_nconsts.setdefault(first_dir, []).append(tc_b)

                names_src = self._source("name.basics.tsv.gz", local_dir)
                first_line = True
                with _open_stream(names_src) as raw:
                    for batch_lines in _iter_gzip_lines_fast(raw, chunk_size=1 << 20):
                        for line in batch_lines:
                            if first_line:
                                first_line = False
                                continue
                            tab = line.find(b"\t")
                            if tab == -1:
                                continue
                            nc_b = line[:tab]
                            tids = needed_nconsts.get(nc_b)
                            if tids:
                                tab2 = line.find(b"\t", tab + 1)
                                name = (line[tab + 1:tab2] if tab2 != -1 else line[tab + 1:]).decode("utf-8", errors="ignore").strip()
                                for tid in tids:
                                    director_map[tid] = name

            # 4) Fast batched insert into SQLite + rebuild FTS5 + sparse TF-IDF index
            idx_step = total_steps
            self._set_progress(
                stage="indexing",
                message=f"Step {idx_step}/{total_steps}: Indexing {len(selected):,} {kind_desc} into SQLite & AI engine…",
                percent=84,
            )
            existing_ty = self.db.get_existing_title_years()
            batch: list[dict[str, Any]] = []
            imported = 0
            for item in selected:
                tconst = item["tconst"]
                genres = item["genres"]
                moods = _infer_moods(genres, item["rating"], item["year"], item["runtime"])
                director = director_map.get(item["tconst_b"], "Unknown")
                primary_g = genres[0]
                is_series = item.get("media_type") == "series"
                kind_label = (
                    "Mini-Series" if item.get("title_type") == "tvMiniSeries"
                    else "TV Series" if is_series
                    else "feature film"
                )
                extra_kw = ["tv series", "web series", "series"] if is_series else []
                movie = {
                    "id": _slugify(item["title"], tconst),
                    "imdb_id": tconst,
                    "title": item["title"],
                    "year": item["year"],
                    "runtime": item["runtime"],
                    "rating": item["rating"],
                    "votes": item["votes"],
                    "genres": genres,
                    "moods": moods,
                    "director": director,
                    "cast": [],
                    "country": "International",
                    "language": "English",
                    "tagline": f"{kind_label + ' · ' if is_series else ''}{' · '.join(genres[:2])} ({item['year']})",
                    "overview": f"{item['title']} is a {item['year']} {' / '.join(genres[:2]).lower()} {kind_label.lower()} rated {item['rating']}/10 from {item['votes']:,} IMDb viewer votes.",
                    "keywords": [g.lower() for g in genres] + [mo.lower() for mo in moods] + extra_kw,
                    "palette": GENRE_PALETTES.get(primary_g, ["#1c2d4a", "#090d16", "#5ea8e8"] if is_series else ["#2b3440", "#0c0f14", "#e8a849"]),
                    "source": "imdb",
                    "media_type": "series" if is_series else "movie",
                }
                batch.append(movie)
                if len(batch) >= 10000:
                    imported += self.db.bulk_insert_imdb(batch, existing_ty)
                    batch.clear()
            if batch:
                imported += self.db.bulk_insert_imdb(batch, existing_ty)

            self.db.rebuild_fts()
            if self.on_complete:
                self.on_complete()

            elapsed_s = time.perf_counter() - t_start
            self._set_progress(
                running=False,
                stage="done",
                message=f"Loaded {imported:,} IMDb {kind_desc} in {elapsed_s:.1f}s!",
                percent=100,
                imported=imported,
                scanned=scanned,
                error=None,
            )
        except Exception as exc:
            self._set_progress(
                running=False,
                stage="error",
                message=f"Import failed: {exc}",
                error=str(exc),
            )
