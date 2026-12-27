"""
Offline Recommendation Evaluation Suite for FlixMatch.

Runs a reproducible 80/20 holdout evaluation across the 75 synthetic sample
seed profiles (clearly NOT real FlixMatch users!) to compare four models:
1. Popularity / Rating Baseline (non-personalized)
2. Content-Based Filtering (Weighted TF-IDF cosine similarity)
3. Collaborative Filtering (Signed item-based + user-neighbor CF)
4. Hybrid AI (55% Content + 35% Collaborative + 10% Quality)

Metrics computed at K = 5, 10, 20:
- Precision@K: Fraction of top-K picks the profile actually liked (>= 4 stars)
- Recall@K:    Fraction of held-out liked films recovered in top-K
- F1@K:        Harmonic mean of Precision@K and Recall@K
- NDCG@K:      Ranking quality rewarding relevant films ranked higher
- Hit Rate@K:  % of profiles with at least one relevant hit in top-K
- Coverage@K:  % of candidate pool recommended at least once (diversity)

Run directly via CLI:
    python evaluate.py
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any

import numpy as np


def _ndcg_at_k(hits: list[int], total_relevant: int, k: int) -> float:
    if total_relevant <= 0:
        return 0.0
    dcg = sum(1.0 / math.log2(rank + 2) for rank, h in enumerate(hits[:k]) if h)
    ideal_hits = min(total_relevant, k)
    idcg = sum(1.0 / math.log2(rank + 2) for rank in range(ideal_hits))
    return dcg / idcg if idcg > 0 else 0.0


def evaluate_models(
    engine: Any,
    ks: tuple[int, ...] = (5, 10, 20),
    test_ratio: float = 0.20,
    seed: int = 42,
) -> dict[str, Any]:
    """Evaluate 4 recommendation strategies using leak-free holdout splits on seed profiles."""
    rng = random.Random(seed)
    max_k = max(ks)
    pool_ids = list(engine.cf_movie_ids)
    n_pool = len(pool_ids)

    if n_pool < 20 or len(engine.sample_users) < 5:
        return {
            "error": "Not enough seed profiles or rated items to run evaluation.",
            "models": [],
        }

    pool_idx = np.array([engine.id_to_idx[mid] for mid in pool_ids], dtype=np.int32)
    id_to_pool_col = {mid: c for c, mid in enumerate(pool_ids)}
    pool_tfidf = engine.tfidf_matrix[pool_idx]
    pool_quality = engine.quality_priors[pool_idx]

    # Build raw user-item matrix over the evaluated pool
    n_users = len(engine.sample_users)
    raw_mat = np.zeros((n_users, n_pool), dtype=np.float32)
    for u_i, u in enumerate(engine.sample_users):
        for mid, r in u.get("ratings", {}).items():
            col = id_to_pool_col.get(mid)
            if col is not None:
                raw_mat[u_i, col] = float(r)

    # Accumulators per model per K
    model_names = [
        ("baseline", "Rating Baseline (Non-Personalized)"),
        ("content", "Content-Based (TF-IDF)"),
        ("collaborative", "Collaborative Filtering (CF)"),
        ("hybrid", "Hybrid AI (55% CB · 35% CF · 10% Q)"),
    ]
    accum: dict[str, dict[int, dict[str, float]]] = {
        key: {k: {"p": 0.0, "r": 0.0, "ndcg": 0.0, "hit": 0.0} for k in ks}
        for key, _ in model_names
    }
    recommended_sets: dict[str, dict[int, set[int]]] = {
        key: {k: set() for k in ks} for key, _ in model_names
    }
    eval_users = 0
    total_heldout = 0

    # For each profile, hold out 20% of liked ratings (>=4) to prevent data leakage
    for u_i, u in enumerate(engine.sample_users):
        all_ratings = {
            mid: int(r)
            for mid, r in u.get("ratings", {}).items()
            if mid in id_to_pool_col
        }
        liked = [mid for mid, r in all_ratings.items() if r >= 4]
        if len(liked) < 5:
            continue

        n_test = max(2, int(round(len(liked) * test_ratio)))
        test_ids = set(rng.sample(liked, n_test))
        train_ratings = {mid: r for mid, r in all_ratings.items() if mid not in test_ids}
        if len(train_ratings) < 3:
            continue

        eval_users += 1
        total_heldout += len(test_ids)
        train_cols = {id_to_pool_col[mid] for mid in train_ratings}
        test_cols = {id_to_pool_col[mid] for mid in test_ids}

        # Leave-one-user-out CF similarity matrix (excludes current profile completely!)
        other_mask = np.ones(n_users, dtype=bool)
        other_mask[u_i] = False
        other_mat = raw_mat[other_mask]
        rated_mask = other_mat > 0
        u_counts = rated_mask.sum(axis=1, keepdims=True)
        u_sums = other_mat.sum(axis=1, keepdims=True)
        u_means = np.divide(u_sums, u_counts, out=np.full_like(u_sums, 3.0), where=u_counts > 0)
        centered = np.where(rated_mask, other_mat - u_means, 0.0).astype(np.float32)

        item_counts = rated_mask.sum(axis=0)
        item_sums = other_mat.sum(axis=0)
        item_means = np.divide(item_sums, item_counts, out=np.full(n_pool, 3.5, dtype=np.float32), where=item_counts > 0)
        global_mean = float(np.mean(item_means))

        norms = np.linalg.norm(centered, axis=0, keepdims=True)
        norms[norms == 0] = 1.0
        normed = centered / norms
        mask_f = rated_mask.astype(np.float32)
        coraters = mask_f.T @ mask_f
        item_sim = (normed.T @ normed) * (coraters / (coraters + 5.0))
        np.fill_diagonal(item_sim, 0.0)

        # ---- 1) Baseline scores (item quality prior) ----
        s_base = pool_quality.copy()

        # ---- 2) Content-Based TF-IDF scores ----
        prof_vec = np.zeros(pool_tfidf.shape[1], dtype=np.float32)
        for mid, r in train_ratings.items():
            col = id_to_pool_col[mid]
            row = pool_tfidf.getrow(col)
            prof_vec[row.indices] += (float(r) - 2.8) * row.data
        pn = float(np.linalg.norm(prof_vec))
        if pn > 0:
            prof_vec /= pn
        raw_cb = pool_tfidf @ prof_vec
        pos_max = float(max(raw_cb.max(), 0.25))
        s_cb = np.clip((raw_cb + 0.12) / (pos_max + 0.12), 0.0, 1.0)

        # ---- 3) Collaborative Filtering scores (signed item-based + user-neighbor) ----
        tr_col_arr = np.array([id_to_pool_col[mid] for mid in train_ratings], dtype=np.int32)
        tr_str = np.array([float(train_ratings[mid]) - 3.0 for mid in train_ratings], dtype=np.float32)
        has_contrast = len(set(train_ratings.values())) > 1 and float(np.min(tr_str)) < 0

        # Item-based
        sim_slice = item_sim[:, tr_col_arr]
        if has_contrast:
            denom = np.sum(np.abs(sim_slice), axis=1) + 0.4
            ib = 3.2 + (sim_slice @ tr_str) / denom * 1.4 + (item_means - global_mean) * 0.2
        else:
            lw = np.clip(tr_str, 0.25, 2.0)
            ws = (sim_slice @ lw) / (float(lw.sum()) + 1e-6)
            ib = 3.0 + ws * 5.2 + (item_means - global_mean) * 0.2

        # User-based neighbors from other_mat
        u_train_vec = raw_mat[u_i, tr_col_arr] - 2.8
        u_norm = float(np.linalg.norm(u_train_vec))
        other_slice = other_mat[:, tr_col_arr]
        other_rated = other_slice > 0
        other_c = np.where(other_rated, other_slice - 2.8, 0.0)
        dots = other_c @ u_train_vec
        onorms = np.linalg.norm(other_c, axis=1) * max(u_norm, 1e-6)
        shared_n = other_rated.sum(axis=1)
        u_sims = np.divide(dots, onorms, out=np.zeros_like(dots), where=onorms > 1e-6)
        u_sims *= shared_n / (shared_n + 2.5)
        u_w = np.where(u_sims > 0.05, np.power(np.clip(u_sims, 0.0, 1.0), 1.5), 0.0)

        if float(u_w.sum()) > 1e-4:
            w_mat = mask_f * u_w[:, None]
            w_sum = w_mat.sum(axis=0)
            raw_ub = np.divide((w_mat * other_mat).sum(axis=0), w_sum, out=item_means.copy(), where=w_sum > 1e-4)
            shrink = w_sum / (w_sum + 0.35)
            ub = shrink * raw_ub + (1.0 - shrink) * item_means
            cf_raw = 0.62 * ib + 0.38 * ub
        else:
            cf_raw = ib

        lo_p = float(np.percentile(cf_raw, 5))
        hi_p = float(np.percentile(cf_raw, 99))
        s_cf = np.clip((cf_raw - lo_p) / max(hi_p - lo_p, 0.8), 0.0, 1.0)

        # ---- 4) Hybrid AI ----
        s_hyb = 0.55 * s_cb + 0.35 * s_cf + 0.10 * pool_quality

        score_map = {
            "baseline": s_base,
            "content": s_cb,
            "collaborative": s_cf,
            "hybrid": s_hyb,
        }

        for key, scores in score_map.items():
            # Mask out items seen in training
            masked = scores.copy()
            for tc in train_cols:
                masked[tc] = -1e9
            top_cols = np.argsort(masked)[::-1][:max_k]
            hits = [1 if int(c) in test_cols else 0 for c in top_cols]
            n_rel = len(test_cols)

            for k in ks:
                hk = hits[:k]
                h_sum = sum(hk)
                accum[key][k]["p"] += h_sum / k
                accum[key][k]["r"] += h_sum / n_rel
                accum[key][k]["ndcg"] += _ndcg_at_k(hk, n_rel, k)
                accum[key][k]["hit"] += 1.0 if h_sum > 0 else 0.0
                for c in top_cols[:k]:
                    recommended_sets[key][k].add(int(c))

    models_out = []
    for key, label in model_names:
        by_k: dict[str, dict[str, float]] = {}
        for k in ks:
            p = accum[key][k]["p"] / max(eval_users, 1)
            r = accum[key][k]["r"] / max(eval_users, 1)
            f1 = (2 * p * r / (p + r)) if (p + r) > 0 else 0.0
            ndcg = accum[key][k]["ndcg"] / max(eval_users, 1)
            hr = accum[key][k]["hit"] / max(eval_users, 1)
            cov = len(recommended_sets[key][k]) / max(n_pool, 1)
            by_k[str(k)] = {
                "precision": round(p, 4),
                "recall": round(r, 4),
                "f1": round(f1, 4),
                "ndcg": round(ndcg, 4),
                "hit_rate": round(hr, 4),
                "coverage": round(cov, 4),
            }
        models_out.append({"id": key, "name": label, "metrics": by_k})

    return {
        "protocol": "Leave-one-user-out 80/20 holdout on liked films (rating >= 4★)",
        "data_note": "Evaluated on 75 synthetic seed taste profiles (sample profiles, not real FlixMatch users). Metrics measure how well each model recovers hidden liked films relative to the Rating Baseline.",
        "seed": seed,
        "test_ratio": test_ratio,
        "evaluated_profiles": eval_users,
        "total_heldout_likes": total_heldout,
        "candidate_pool_size": n_pool,
        "ks": list(ks),
        "models": models_out,
    }


def _print_cli_report(report: dict[str, Any]) -> None:
    print("\nFlixMatch — Offline Model Evaluation")
    print("=" * 78)
    print(f"Protocol : {report['protocol']}")
    print(f"Profiles : {report['evaluated_profiles']} synthetic seed profiles | Held-out likes: {report['total_heldout_likes']} | Pool: {report['candidate_pool_size']} films")
    print(f"Note     : {report['data_note']}\n")
    for k in report["ks"]:
        print(f"--- @ K = {k} ---")
        print(f"{'Model':<38} {'Prec@K':>8} {'Rec@K':>8} {'F1@K':>8} {'NDCG@K':>8} {'Hit@K':>8} {'Cov@K':>8}")
        for m in report["models"]:
            s = m["metrics"][str(k)]
            print(
                f"{m['name']:<38} "
                f"{s['precision']:>8.3f} {s['recall']:>8.3f} {s['f1']:>8.3f} "
                f"{s['ndcg']:>8.3f} {s['hit_rate']:>8.3f} {s['coverage']:>7.1%}"
            )
        print()


if __name__ == "__main__":
    import sys
    root = Path(__file__).parent
    sys.path.insert(0, str(root))
    from recommender import HybridMovieRecommender

    eng = HybridMovieRecommender(data_dir=root / "data")
    rep = evaluate_models(eng)
    _print_cli_report(rep)
