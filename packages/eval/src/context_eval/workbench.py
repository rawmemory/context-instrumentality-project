"""Interactive Human-in-the-Loop Memory Testing & Debugging Workbench (`raw-memory-eval workbench`).

Starts a localhost-only FastAPI debug studio allowing the user to directly inspect, test,
and adjudicate Raw Memory:
  1. Project Profiles: static entity registry (official product name, repos, domains,
     live status pointers, repo-local tech notes) cleanly separated from personal memories.
  2. Compression Fidelity, Exchange-Pair Provenance & Human Adjudication: inspect compressed
     Decisions/Memories side-by-side with full Q&A Exchange Context Windows (`±1` turns),
     unsupported-claim highlights, and Anti-Noise flags.
  3. Omitted High-Signal Turn Review: inspect user turns dropped during compression (with Q&A
     context) and mark `must_capture` vs `safe_to_skip`.
  4. Live Retrieval & Context Pack Debugger: run arbitrary natural-language queries against
     the real `HubStore`, inspect exactly what an Agent sees (Project Profiles, Active Decisions,
     Memories, Episodes, Direct Raw Matches, Suppressed Superseded items, token cost, latency),
     and save rated queries into a personal regression test suite (`human_queries.jsonl`).
  5. Public Benchmark Scorecard & Failure Case Explorer: browse LoCoMo / LongMemEval results
     and inspect failure samples.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from context_hub.models import now_ms
from context_hub.store import HubStore
from context_hub.tokenizer import fts_match_query

from .fidelity import inspect_compression_fidelity
from .frozen_bench import (
    compute_benchmark_diff,
    default_personal_bench_path,
    evaluate_personal_golden_set,
    evaluate_rawmemory_bench,
)
from .workbench_channels_vault import build_channels_and_vault_router

VerdictType = Literal[
    "accurate",
    "over_extrapolated",
    "incomplete_citation",
    "wrong_supersession",
    "stale",
    "wrong_scope",
    "noise",
    "must_capture",
    "safe_to_skip",
    "annotated",
]
QueryRating = Literal["good", "missed_info", "stale_leak", "noisy"]


class AdjudicationIn(BaseModel):
    target_kind: Literal["decision", "memory", "episode", "omitted_turn"]
    target_id: str
    verdict: VerdictType
    note: str = ""
    project: str | None = None
    snapshot_summary: str = ""


class DebugQueryIn(BaseModel):
    query: str
    project: str | None = None
    max_tokens: int = Field(default=2500, ge=400, le=12000)
    limit: int = Field(default=10, ge=1, le=30)


class QueryFeedbackIn(BaseModel):
    query: str
    project: str | None = None
    rating: QueryRating
    expected_note: str = ""
    returned_decision_ids: list[str] = Field(default_factory=list)
    returned_memory_ids: list[str] = Field(default_factory=list)
    returned_raw_ids: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0
    approx_tokens: int = 0


def _eval_dir(data_dir: Path) -> Path:
    d = Path(data_dir).expanduser() / "eval"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_adjudications(data_dir: Path) -> dict[str, dict[str, Any]]:
    """Load latest human adjudication per `(target_kind, target_id)` from JSONL."""
    path = _eval_dir(data_dir) / "human_adjudications.jsonl"
    latest: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return latest
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = f"{obj.get('target_kind')}:{obj.get('target_id')}"
        latest[key] = obj
    return latest


def append_adjudication(data_dir: Path, payload: AdjudicationIn) -> dict[str, Any]:
    path = _eval_dir(data_dir) / "human_adjudications.jsonl"
    record = {
        **payload.model_dump(),
        "recorded_at_ms": now_ms(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_query_feedback(data_dir: Path) -> list[dict[str, Any]]:
    path = _eval_dir(data_dir) / "human_queries.jsonl"
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(rows))


def append_query_feedback(data_dir: Path, payload: QueryFeedbackIn) -> dict[str, Any]:
    path = _eval_dir(data_dir) / "human_queries.jsonl"
    record = {
        **payload.model_dump(),
        "recorded_at_ms": now_ms(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def summarize_adjudications(data_dir: Path) -> dict[str, Any]:
    latest = load_adjudications(data_dir)
    counts: dict[str, int] = {}
    open_fixes: list[dict[str, Any]] = []
    for rec in latest.values():
        v = str(rec.get("verdict") or "unknown")
        counts[v] = counts.get(v, 0) + 1
        if v in {
            "over_extrapolated",
            "incomplete_citation",
            "wrong_supersession",
            "stale",
            "wrong_scope",
            "noise",
            "must_capture",
        }:
            open_fixes.append(rec)
    queries = load_query_feedback(data_dir)
    q_counts: dict[str, int] = {}
    for q in queries:
        r = str(q.get("rating") or "unknown")
        q_counts[r] = q_counts.get(r, 0) + 1
    return {
        "total_adjudicated": len(latest),
        "verdict_counts": counts,
        "open_fix_count": len(open_fixes),
        "open_fixes": open_fixes,
        "latest_by_key": latest,
        "query_feedback_count": len(queries),
        "query_rating_counts": q_counts,
        "recent_queries": queries[:30],
    }


def _discover_benchmark_results(results_dir: Path | None) -> list[dict[str, Any]]:
    candidates: list[Path] = []
    if results_dir and results_dir.is_dir():
        candidates.append(results_dir)
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "benchmarks" / "results"
        if cand.is_dir() and cand not in candidates:
            candidates.append(cand)
            break

    reports: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for folder in candidates:
        for jp in sorted(folder.glob("*.json")):
            if jp.name in seen_files:
                continue
            seen_files.add(jp.name)
            try:
                data = json.loads(jp.read_text(encoding="utf-8"))
                data["_filename"] = jp.name
                reports.append(data)
            except Exception:
                continue
    return reports


def create_workbench_app(
    data_dir: Path,
    *,
    results_dir: Path | None = None,
) -> FastAPI:
    """Create the localhost-only Raw Memory Human-in-the-Loop Debug Workbench FastAPI app."""
    root = Path(data_dir).expanduser()
    store = HubStore(root)

    app = FastAPI(title="Raw Memory — Human-in-the-Loop Debug Workbench")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://127.0.0.1:8741",
            "http://localhost:8741",
        ],
        allow_origin_regex=r"^(chrome-extension://[a-z]{32}|moz-extension://[a-f0-9-]+)$",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(build_channels_and_vault_router(root, store))

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(_WORKBENCH_HTML)

    @app.get("/api/debug/overview")
    def debug_overview(project: str | None = None) -> dict[str, Any]:
        fidelity = inspect_compression_fidelity(root, include_quotes=True, project=project)
        adjudications = summarize_adjudications(root)
        projects = store.list_projects(agent=True)
        profiles = store.list_project_profiles()
        if project:
            profiles = [p for p in profiles if p["project"] == project]
        return {
            "data_dir": str(root),
            "projects": projects,
            "project_profiles": profiles,
            "fidelity": fidelity.model_dump(),
            "adjudications": adjudications,
        }

    @app.post("/api/debug/adjudicate")
    def post_adjudicate(body: AdjudicationIn) -> dict[str, Any]:
        saved = append_adjudication(root, body)
        return {"saved": saved, "summary": summarize_adjudications(root)}

    @app.get("/api/debug/adjudications")
    def get_adjudications() -> dict[str, Any]:
        return summarize_adjudications(root)

    @app.post("/api/debug/query")
    def post_debug_query(body: DebugQueryIn) -> dict[str, Any]:
        q = body.query.strip()
        t0 = time.perf_counter()
        pack = store.get_context_pack(
            query=q,
            project=body.project or None,
            max_tokens=body.max_tokens,
            agent=True,
        )
        raw_search = store.search_context(
            q,
            project=body.project or None,
            limit=body.limit,
            agent=True,
            max_tokens=body.max_tokens,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        superseded = [
            d for d in (raw_search.get("decisions") or []) if d.get("status") != "active"
        ]
        return {
            "query": q,
            "project": body.project or None,
            "fts_expression": fts_match_query(q),
            "latency_ms": latency_ms,
            "pack": pack,
            "superseded_filtered_out": superseded,
            "raw_search_hits": raw_search.get("raw_matches") or [],
        }

    @app.post("/api/debug/query-feedback")
    def post_query_feedback(body: QueryFeedbackIn) -> dict[str, Any]:
        saved = append_query_feedback(root, body)
        return {"saved": saved, "summary": summarize_adjudications(root)}

    @app.get("/api/debug/benchmarks")
    def get_benchmarks() -> dict[str, Any]:
        all_reports = _discover_benchmark_results(results_dir)
        frozen_saved = next(
            (r for r in all_reports if r.get("_filename") == "rawmemory_bench_v1.json"),
            None,
        )
        public_reports = [
            r for r in all_reports if r.get("_filename") != "rawmemory_bench_v1.json"
        ]
        p_bench = default_personal_bench_path(root)
        p_res_path = _eval_dir(root) / "personal_bench_v1_result.json"
        personal_latest = None
        if p_res_path.is_file():
            try:
                personal_latest = json.loads(p_res_path.read_text(encoding="utf-8"))
            except Exception:
                personal_latest = None
        return {
            "reports": public_reports,
            "frozen": frozen_saved,
            "personal": {
                "configured": p_bench.is_file(),
                "bench_path": str(p_bench),
                "latest": personal_latest,
            },
        }

    @app.post("/api/debug/benchmarks/run-frozen")
    def post_run_frozen_benchmark() -> dict[str, Any]:
        all_reports = _discover_benchmark_results(results_dir)
        baseline = next(
            (r for r in all_reports if r.get("_filename") == "rawmemory_bench_v1.json"),
            None,
        )
        report = evaluate_rawmemory_bench(engine_label="raw-memory-v0.5.0-live")
        data = report.model_dump()
        diff = compute_benchmark_diff(data, baseline)
        return {"report": data, "diff": diff}

    @app.post("/api/debug/benchmarks/run-personal")
    def post_run_personal_benchmark() -> dict[str, Any]:
        p_bench = default_personal_bench_path(root)
        if not p_bench.is_file():
            return {
                "error": f"Personal golden set not found at {p_bench}",
                "configured": False,
            }
        p_res_path = _eval_dir(root) / "personal_bench_v1_result.json"
        prev = None
        if p_res_path.is_file():
            try:
                prev = json.loads(p_res_path.read_text(encoding="utf-8"))
            except Exception:
                prev = None
        report = evaluate_personal_golden_set(root, bench_path=p_bench)
        data = report.model_dump()
        p_res_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        diff = compute_benchmark_diff(data, prev)
        return {"report": data, "diff": diff}

    return app


_WORKBENCH_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<meta name="color-scheme" content="light dark" />
<title>Raw Memory</title>
<link rel="icon" type="image/png" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAAPVUlEQVR42rVaTYxcV1b+zrn3vfrt6mp37NhxJ3HGSWcm1mQiYuIZZRKYicSIRKMssmYJCxBIbFiAYMGCkUAaIaEBCdixQ4NEMgMCpCjSAMM4OJkoiSE/dsdut2PHP2lXubvq/dx7Dot730+VO0ue9PTq99U5557zne87twhLh6oSAENErnrtww8/PL66uvoQc/KgtXREgHVmHhiinlefMrM1xpAKAyAA2rphuAgEXL/IcOJVnDgyVKj3cwD7YNwW526IyJXJZLL9+OOPX23ZZQF4ItK2vXbJeMPMXlXdxe2LX10frb+cJMm3jDFfAdHhTppa/D8fqkCW5W5lZfXmdG//f11RvrG7O32ViN4jIqiqISJffZ7aHhKRO3fu3LFHH3vsj3vd7q+ladqp3hcVeBEFoASoQsOvgQAYqDKAcF8iQAVQaP0D+gUGV+tF4aYEVSJmSqwBxS9nWZ7P59nfbW1d+KPTp09fq2ytb/LGG29YALh48eKTs9nsI1VVr14LV5aFK1xeFlK4UkvfOl0RT69FqVqUPp6iRek0L8JZFM3j+swPeK1wmuWlZnmh86zQ2SyT2Tx3s3le5oVTVdW7d/c/+uCDi0+2bSYNoaOPPvro6MaDG//e7/UfKX1ZArAUY1BFjxbCqSHywgCkXkvVuDL1h6sQt3Jk4Wbh/WpFdeH+BBCgqqqirt/vJNPp/ifXr199bnNz8zoAZQCWiOTI/Ue+F4x3JYGS9i8QxWfa+jHYaLxW6QXxHiqC4INCRePzeBUNj+N7IgJxAgn5FgzWVnJR9YiIiJPZrCxHo8Ejq6P7vkdEAsCSqtL29vbTR48d/S9jDIsKARSsJyyhiQDgmPOxElSQpmbxY9oEul2cdUjileM1LxxEpPrVpS9WPhHgVdmwOufk+mc73zh58uRbloj01ue3XkmT1JbeOQLZA6Ehwh9gYhmHyKWJxfv/8zHO/vfbmE73UHrXRB9VSkQTiEAxssyMTprikUcexC89+3X0uj148YtORJAgrVaGyHvxg2HH9u+OXiGic/a1187106TzfMxdUiIsRL9OaQbAdeRFBEli8JP/+Bn+/Ad/i9n+DMS8tGzxFgSQ3htZEOC8x8/feR+/+1u/jiRJFqEJVKeVIiwhBaRCmnafP3futb49cWL4kDFmk4igAPMBkSdiqHIwTSXeW7G/P8OrP/4XzOdzjEYjiPi4Svc6EL9y4PGzN9/G2998D9/8xjMoihLEFCPPwQYFCAQlhUDZe4IxvJmmmw/xcNx/mA0f8iogiuGPoBzCwKHWY2EGL0LR3bhxE5PJXXTSDkQUqtQUafv0AvUSinbprI7L2zvw3kNVQLpofLtuCESlc2DmQ71e+rDtJMlGN+1w6UsloohbATmIDKBcowoo3FBEoF5xe3cXu5MJiqKAc24xfShEjYhAzLBsKkg8sMQmkynKsgRiqjZwW2VcrCcGvHjt9rqcJJ0Na5mPNFlJpCrxezbkOwDmYEhdkAoIe3S7HTy08QDK0oGZoVpBaNW5PZzzyLMCe/v7EC9IOx2I6kI6kQJ5nsN7D2PMAoRpu4fHrqQKtZbIGD5iTZKsxaVRqESHTSzYYM2N3Tu4vPMp8ryA9x4iGrFb8dKLLzYQHnFeVOG9R1k6FEWJsixQFjneevsdXLq0jU6nC6HoRDTWOQdXOkANyIQWSkxLnENR4RITYIxZs0Q0CIGVCHGhYFUVpIqbn+/i9Z/8DPv7MzBzDYM1LDLHJkdhBURDUxMP8WEVqiZw5szX4Z3DztVPkabdOroaooqVlRWkqQUIKAtFURQR2Zp+QIvMYGCh0mu8rEgZoiElPr3+GabTu+j3elWW1YlZPSRiVAkqIoFZ+EjkSOG8R55lmDLhiVNfxqXtbaTREoGik6a4+MklfP8v/hLDwRD3338YZ37xNI4fO4Ysz4MTqk2jjPmnSj0LQlIza+W6qhQe8yzD7c8nUFU452rWSBRqAlXPgNZLLBVFiKvgIwIZw8jyHP1uCmsNVAQAQUWRph1sbW3hn3/8I3S6fQDA8eMP4Pt/9id4+qmvIcvzuPqLrJZUE7ZsTdVlWz5CvCDLMuzP5vDOx7SQYKAXeC+Q6ozvVXyoet1HLlS9X5YlRARMFGqoRqFAI0YrKxitrGA8GuHK9lX84K/+BkVRLFAT0shoFGBrDYeCrYhaxQjDD2ZZhmyeQVXgvYN4D+9dbaiPZ5XvjTO+qYPoWOWwdz4uVrQCwZHwOQ/vPJz3GAx6uHz5Cq5/dgNsuO49ikWexQ1c+di5mwaUFwX257NosESD47WKukrzmvfBCPHRQYGrHGytgmJZTykq+G4DRJ7nmN69W1ewtkklAWBpJCXVN2pccs4hzwI+lzHvF8+KIzWHaLUSvr6G6HuICvKigIo06BJQAN57oKXgArSWyPN5DChAFS/lAzRxmzVWISryEvN5BvEeLkaF6wIOxhNJTZOrjt2OuETjvYT+kZfharjF6JQC3KIlimJaudIhtpyIeoud3FZ8RFUXMB4ElGWJ+XwOZgbHqDERwBRpgoBq9kq1cBFtIZFvnFFVZHkGEQ9LaQvVAzC0xZuiCobE9OJGUdXLDdiqCmiJdxAIXhyKIodN0uhAO324htRIc2NDaqA0ONOsBAjIiwK+zlOtRy5lmbcLIICJhK5eww81XFtjCVvI8nyiObz3yIscxAaCxlhu9wEGqMaC8IOVlAzGhwL1ET7Lsqh7AIiQJBZZNsN0MoExdkFAaxVxAsI4iFupGp7ae7QgUX0PEUFRFEiSTmSnVNcB2o8jgmnEuMCHpFZlEp0BM5zzdSGqeNyd7mHnyifwziHtdVo1QHWPaCSp1sZTnULLU5pKxMQuWZYlvHioNA5I1AxRIC5NGLRJpbYmEAGBkWdzfPzBedgkCQHKMxhj0esPGwXWumUtSygkti4I/yUUqpS8QmokcM7V+Uw1+QEa7RMLX1u5uSBoUK8CsaAoS2TZDInvwFiLXm8AY5NAFZZFvS6Af03v2+lul8j2guBIEgONRagiddpUEq8GLVocX9Sp1JoTVeOVoijQ6Q3Q6/YbToXla0v9UTUzMvX66MGz0aqJKUgJqkCv141jwpDTFDE76NyKyFFrxNgaUGmLLCtqNJnt7wFKsWDRGL08DKsTOUSelvR15YVtNw+Kva6K3Hh1FeOVAaazOYbDAcR7gChQZtXaAWqnpbY1lNZa2hiGeI+b16/DxOkFtb94wEyIicFs6hpoCqPqAwLrfembItDWJI7Q7/fxzNNP4tV/eh1lWSBNUxAzut0uEmtbyMQx0rrQ1eueoIL5bIbz776DGzc+Q78/bCJ+AHwTEUQUSWLR6aQtHdKUmwIovfdWFSWWJ8gEGMNI0hRPPPFllGWB8+c/xOeTKaQUvPP+z3Hr1m0kadoUnyqStANigne+ptHee5SuxN50ivlsH4PhqCn8lvhXbYLHzCjLEsPhAKPRCkQFlkwrRWsFX1rvNWuWm2phQkzodLo4tLaOp556Cg9uPIjJdIKyKPHWm2fx3ttn0en163QSEdgkxWh1DVwNACLUMhPSTgej8RqYDJjDWaVuWxuIAGVZYDab4blnz2C0MorDtGWUA8RrZlVlhgOHWQRrLAaDIYxJMBysYD6fYz7PcOjQOtLeEIPBAN5LM27xDq7I0R+uwCYJmE2kHBRFkkKpohUORIQ0SaKujp3ZGgyHA5z+hRfw0ovfARHHmtGlMScgKjOrKrtVD2ZC0ygishiToN+z6Ha76PZ6GOQ5Ot1OkIqxyzSjU4PClSg+v9VqSLRQoA3xE1ib4Hd++zexsbEB7x2stUhsivVDazh67CjG40PopN1Fyh6bVeBbumtLX970oqjHl1pBH8UiRRhzqEWadEBAmGFWY48WxIEIhiiIPNUWn1nEPiIGBGBj8Pjjmzh16gm40oMNw7CBTRL0u30M+kPYxN67y6NKzjmo+ps2nxefzueZpGnKQVQ08rK9nxYRGYYNVkcr4Ip+tyJLsT+0YZFwMMp4VXS7XRw5fD/uWz8MgMBkAr8yBtYYGGNBTAvgAlEwM2VZJlmWf2r39mZXvMiuNWbdOx+nc4vGt+ksMeOxxx6DFwm5GeGymafew9pr7dpkmkE2n+PokSPY2DiOTqeLJEkjmi0Ns2hRJChUbZJQnuW7WbZ3xe7sfHL14RMbF5h1XUSVQESs90zCoYAhi6zI8Pxzz+HJJ7+Kd999D71u754e9AWT9BpBfNytefnl72I0GoEppM6CMqQlglwPHaBpamgi/sJksnPVXrt2bTKfZT/F2vgMVHXZ+Lp/V32HGceOPYA//IPfx9//8IfY2trCbDZHnX7LRmtD0Sny//F4Fd/+1i/jpRd/FaqAsabhYHrvTpPKgk3KDMyy+U9XVq5NSFU758+ff/bhE4/8W5Ik5J0natFCVaqbtCog4rG/P8NksovJdBc3b93CbH8GEReBq7Uh0aYTqBxIMFoZ4b771jEeH8Lq6mpIn6qZtRGrbXxYBuXEalGWemXn0q987dSp/7QAkr29vXOTO9N/PH786Cv7hXNkwjZTMD6uXzXJYEa/1wMzodPpYHV1HGZGsgipzV4C6ugjfj+xCbrdHvr9PqxNwly1zYcildGWNglbZPCjfmo/uXTzH7K9vXMAElLVFEDnzTffPPnoo5s/OnRovLG/N3cgts2cvoHCqh+KhCGVVx+jrwtbUlVzWxTcBEZAGWMMuL0l1fo8MS0yYwJE1Y1W+/bGZ7s725c//u4zzzxzEUBe7RN3d3d3k62trTMnT27+9Xi88vBs5uC98xTrmqpBUEtotDXrvRsXinv3Mqhmr/WOD7CAYLWgr6QdkZI1ZjTo4ObtyeWtCxd+Y3PzS2fX1tZKABlV/5EA0N/e3rY7OzuPnjhx8vdGK6OXhyu9BADKAnBhtKjxaHKDa/q0uDG4KPNaVIAa6K3TRmveBFViZrJJgjQ1YAbuTGfl3bvTV69c3vrTU6c2LqyuPuQAzIjIU/sfKgC6AJLXX389HY/XTx8+fPg7/V7/jLXJl5h5LU1TY40Fc5yOLUkkxdLjZlNlkWrpkgSnisgpXFkiz3PvVXa991v7s9nZ3du3/vXOndvnXnjhhQJACSCr/rlCS3+zYQDpZIKu6h09e/YsO+fG4/H4+HC4erybdo6xtfdZ5jFb6hFxF9DEsDUwRJAv+gvKAS+JqvPOE6gUlUzEz0XljnPuVlGU1/b2Jlfn8ztXB97e+cqZMzIejykaXgCQ6m83/wec89CdQpnB6wAAAABJRU5ErkJggg==" />
<style>
  /* Raw Memory — quiet native-macOS surface inspired by yetone/magpie:
     one calm canvas, crisp hairline-grouped cards, real vector marks, pop-up pill controls. */
  :root {
    color-scheme: light dark;
    --bg: #f5f5f7;
    --sidebar: #ececf0;
    --card: #ffffff;
    --card-2: #f8f8fb;
    --surface2: #f8f8fb;
    --pill: #f0f0f4;
    --pill-hover: #e5e5ec;
    --seg-track: rgba(24, 24, 30, .06);
    --seg-thumb: #ffffff;
    --seg-edge: 0 1px 2px rgba(0, 0, 0, .09), 0 0 0 .5px rgba(0, 0, 0, .06);
    --line: rgba(24, 24, 30, .09);
    --line-2: rgba(24, 24, 30, .055);
    --fg: #18181b;
    --fg-2: #46464f;
    --ctl-fg: #64646e;
    --muted: #84848e;
    --faint: #b4b4be;
    --accent: #4f46e5;
    --accent-soft: #eeedfd;
    --accent-fg: #ffffff;
    --green: #158f52;
    --green-soft: #e6f6ed;
    --amber: #b45309;
    --amber-soft: #fcf1df;
    --red: #d64545;
    --red-soft: #fbe9e9;
    --sky: #0369a1;
    --sky-soft: #e0f2fe;
    --rose: #be123c;
    --rose-soft: #ffe4e6;
    --violet: #6d28d9;
    --violet-soft: #ede9fe;
    --teal: #0f766e;
    --teal-soft: #ccfbf1;
    --switch-on: #18181b;
    --switch-off: #d4d4dc;
    --switch-knob: #ffffff;
    --card-shadow: 0 1px 2px rgba(15, 18, 28, .03);
    --shadow: 0 14px 36px rgba(16, 18, 28, .13), 0 2px 6px rgba(16, 18, 28, .06);
    --font: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Segoe UI", system-ui, sans-serif;
    --code: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
    --ease: cubic-bezier(.22, 1, .36, 1);
  }
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --bg: #141417;
      --sidebar: #19191e;
      --card: #1e1e24;
      --card-2: #18181d;
      --surface2: #18181d;
      --pill: #28282f;
      --pill-hover: #32323b;
      --seg-track: rgba(255, 255, 255, .06);
      --seg-thumb: rgba(255, 255, 255, .14);
      --seg-edge: inset 0 .5px 0 rgba(255, 255, 255, .09), 0 1px 2px rgba(0, 0, 0, .32);
      --line: rgba(255, 255, 255, .09);
      --line-2: rgba(255, 255, 255, .055);
      --fg: #f0f0f4;
      --fg-2: #babac4;
      --ctl-fg: #a0a0aa;
      --muted: #8f8f9b;
      --faint: #64646f;
      --accent: #a5b4fc;
      --accent-soft: #292a46;
      --accent-fg: #14142a;
      --green: #6fd99b;
      --green-soft: #1a3527;
      --amber: #f2b544;
      --amber-soft: #3b2e1c;
      --red: #f28b82;
      --red-soft: #432428;
      --sky: #7dd3fc;
      --sky-soft: #172e40;
      --rose: #fda4af;
      --rose-soft: #3d1e28;
      --violet: #c4b5fd;
      --violet-soft: #2e2445;
      --teal: #5eead4;
      --teal-soft: #163331;
      --switch-on: #f0f0f4;
      --switch-off: #3a3a43;
      --switch-knob: #141417;
      --card-shadow: 0 1px 2px rgba(0, 0, 0, .2);
      --shadow: 0 18px 44px rgba(0, 0, 0, .52), 0 2px 8px rgba(0, 0, 0, .3);
    }
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --bg: #141417; --sidebar: #19191e; --card: #1e1e24; --card-2: #18181d; --surface2: #18181d; --pill: #28282f; --pill-hover: #32323b;
    --seg-track: rgba(255, 255, 255, .06); --seg-thumb: rgba(255, 255, 255, .14);
    --seg-edge: inset 0 .5px 0 rgba(255, 255, 255, .09), 0 1px 2px rgba(0, 0, 0, .32);
    --line: rgba(255, 255, 255, .09); --line-2: rgba(255, 255, 255, .055); --fg: #f0f0f4; --fg-2: #babac4; --ctl-fg: #a0a0aa;
    --muted: #8f8f9b; --faint: #64646f; --accent: #a5b4fc; --accent-soft: #292a46; --accent-fg: #14142a;
    --green: #6fd99b; --green-soft: #1a3527; --amber: #f2b544; --amber-soft: #3b2e1c; --red: #f28b82; --red-soft: #432428;
    --sky: #7dd3fc; --sky-soft: #172e40; --rose: #fda4af; --rose-soft: #3d1e28;
    --violet: #c4b5fd; --violet-soft: #2e2445; --teal: #5eead4; --teal-soft: #163331;
    --switch-on: #f0f0f4; --switch-off: #3a3a43; --switch-knob: #141417;
    --card-shadow: 0 1px 2px rgba(0, 0, 0, .2);
    --shadow: 0 18px 44px rgba(0, 0, 0, .52), 0 2px 8px rgba(0, 0, 0, .3);
  }
  :root[data-theme="light"] { color-scheme: light only; }

  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { min-height: 100%; }
  body {
    font: 13px/1.48 var(--font);
    background: var(--bg);
    color: var(--fg);
    -webkit-font-smoothing: antialiased;
    padding-bottom: 56px;
  }
  button, input, select, textarea { font: inherit; color: inherit; }
  button { background: none; border: 0; cursor: pointer; -webkit-appearance: none; appearance: none; }
  button:focus:not(:focus-visible) { outline: none; }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  code { font-family: var(--code); font-size: 11.5px; }
  .mono { font-family: var(--code); font-variant-numeric: tabular-nums; }

  /* ---- Top bar (frameless centered segmented nav) ---- */
  .topbar {
    position: sticky; top: 0; z-index: 25;
    height: 54px;
    background: color-mix(in srgb, var(--bg) 86%, transparent);
    border-bottom: 1px solid var(--line-2);
    -webkit-backdrop-filter: saturate(1.5) blur(16px);
    backdrop-filter: saturate(1.5) blur(16px);
  }
  .topbar-inner {
    max-width: 1080px; margin: 0 auto; height: 100%; padding: 0 22px;
    display: flex; align-items: center; justify-content: space-between; position: relative;
  }
  .brand {
    display: inline-flex; align-items: center; gap: 8px;
    font-size: 13.5px; font-weight: 600; letter-spacing: -.015em; color: var(--fg);
    user-select: none;
  }
  .brand-mark { width: 20px; height: 20px; display: inline-flex; align-items: center; justify-content: center; color: var(--fg); }
  .seg-nav {
    position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
    display: inline-flex; align-items: center; gap: 2px; padding: 3px; border-radius: 9px;
    background: var(--seg-track);
  }
  .seg-nav button {
    height: 26px; padding: 0 13px; border-radius: 6.5px;
    font-size: 12.5px; font-weight: 500; color: var(--ctl-fg); white-space: nowrap;
    transition: color .14s var(--ease), background-color .14s var(--ease), box-shadow .14s var(--ease);
  }
  .seg-nav button:hover:not(.on) { color: var(--fg); }
  .seg-nav button.on {
    background: var(--seg-thumb); color: var(--fg); box-shadow: var(--seg-edge);
  }
  .top-actions { display: flex; align-items: center; gap: 4px; }
  .icon-btn {
    width: 28px; height: 28px; border-radius: 7px;
    display: inline-flex; align-items: center; justify-content: center;
    color: var(--muted); transition: background-color .12s, color .12s;
  }
  .icon-btn:hover { background: var(--pill); color: var(--fg); }
  .icon-btn.spin svg { animation: spin .75s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* ---- Centered Page Frame ---- */
  .page { max-width: 1080px; margin: 0 auto; padding: 18px 22px 28px; }
  .view { animation: view-in .18s var(--ease); }
  .view.hidden { display: none; }
  @keyframes view-in { from { opacity: 0; transform: translateY(4px); } }

  .lead {
    font-size: 12.5px; color: var(--fg-2); margin: 0 2px 14px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  }
  .lead strong { font-weight: 600; color: var(--fg); }

  /* ---- Master-Detail Channels Workspace ---- */
  .ch-shell {
    display: grid;
    grid-template-columns: 238px minmax(0, 1fr);
    gap: 18px;
    align-items: start;
  }
  .ch-rail {
    position: sticky; top: 72px;
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 8px; box-shadow: var(--card-shadow);
  }
  .rail-sec {
    font-size: 10.5px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase;
    color: var(--muted); padding: 6px 10px 4px;
  }
  .rail-item {
    width: 100%; display: flex; align-items: center; gap: 10px;
    padding: 8px 10px; border-radius: 9px; text-align: left;
    color: var(--fg-2); font-size: 13px; font-weight: 500;
    transition: background-color .12s, color .12s;
  }
  .rail-item:hover { background: var(--card-2); color: var(--fg); }
  .rail-item.on {
    background: var(--pill); color: var(--fg); font-weight: 600;
  }
  .rail-ic {
    width: 24px; height: 24px; border-radius: 6.5px; flex: none;
    display: inline-flex; align-items: center; justify-content: center;
    background: var(--pill); color: var(--ctl-fg);
  }
  .rail-item.on .rail-ic { background: var(--card); color: var(--fg); box-shadow: 0 1px 2px rgba(0,0,0,.06); }
  .rail-ic.ok { background: var(--green-soft); color: var(--green); }
  .rail-ic.accent { background: var(--accent-soft); color: var(--accent); }
  .rail-ic.amber { background: var(--amber-soft); color: var(--amber); }
  .rail-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rail-cnt {
    font-size: 11.5px; font-weight: 500; color: var(--muted);
    font-variant-numeric: tabular-nums; flex: none;
  }
  .rail-item.on .rail-cnt { color: var(--fg-2); }
  .rail-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); flex: none; }
  .rail-sep { height: 1px; background: var(--line-2); margin: 6px 8px; }
  .rail-more {
    width: 100%; padding: 7px 10px; border-radius: 8px; font-size: 11.5px; color: var(--muted);
    display: flex; align-items: center; justify-content: space-between;
    transition: color .12s, background-color .12s;
  }
  .rail-more:hover { color: var(--fg); background: var(--card-2); }

  .ch-main { min-width: 0; display: flex; flex-direction: column; gap: 14px; }
  .hero-card {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 18px 20px; box-shadow: var(--card-shadow);
    display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap;
  }
  .hero-title {
    font-size: 16px; font-weight: 650; letter-spacing: -.02em; color: var(--fg);
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  }
  .hero-desc { font-size: 12.5px; color: var(--muted); margin-top: 4px; max-width: 540px; line-height: 1.5; }
  .hero-meta { display: flex; align-items: center; gap: 12px; margin-top: 10px; flex-wrap: wrap; font-size: 11.5px; color: var(--fg-2); }
  .hero-meta-item { display: inline-flex; align-items: center; gap: 5px; }
  .hero-actions { display: flex; align-items: center; gap: 8px; flex: none; position: relative; }

  /* ---- Dropdown Popover Menu (replaces cluttered button toolbars) ---- */
  .pop-wrap { position: relative; display: inline-flex; }
  .pop-menu {
    position: absolute; right: 0; top: calc(100% + 6px); z-index: 40;
    min-width: 224px; padding: 5px;
    background: var(--card); border: 1px solid var(--line); border-radius: 11px;
    box-shadow: var(--shadow); animation: view-in .12s var(--ease);
  }
  .pop-item {
    width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 8px 10px; border-radius: 7px; font-size: 12.5px; font-weight: 500;
    color: var(--fg); text-align: left; cursor: pointer;
    transition: background-color .1s;
  }
  .pop-item:hover { background: var(--pill); }
  .pop-item-sub { font-size: 11px; color: var(--muted); font-weight: 400; }
  .pop-sep { height: 1px; background: var(--line-2); margin: 4px 6px; }

  /* ---- Clean Session Toolbar & Expandable Session Rows ---- */
  .sess-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }
  .sess-search {
    width: 220px; height: 30px; padding: 0 11px; border-radius: 8px; font-size: 12.5px;
    background: var(--card); border: 1px solid var(--line);
  }
  .sess-row {
    display: flex; align-items: center; gap: 13px; min-height: 62px; padding: 11px 16px;
    cursor: pointer; transition: background-color .12s;
  }
  .sess-row:hover { background: var(--card-2); }
  .sess-row + .sess-row, .sess-drawer + .sess-row { border-top: 1px solid var(--line-2); }
  .sess-av {
    width: 34px; height: 34px; border-radius: 10px; flex: none;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 13px; font-weight: 600; background: var(--pill); color: var(--fg-2);
  }
  .sess-av.ok { background: var(--green-soft); color: var(--green); }
  .sess-av.amber { background: var(--amber-soft); color: var(--amber); }
  .sess-drawer {
    background: var(--card-2); border-top: 1px solid var(--line-2);
    padding: 14px 16px 16px;
  }
  .drawer-tools {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding-bottom: 12px; margin-bottom: 12px; border-bottom: 1px solid var(--line-2);
  }
  .drawer-group { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .chat-feed {
    display: flex; flex-direction: column; gap: 7px; max-height: 290px; overflow-y: auto;
    padding: 2px 2px 4px;
  }
  .msg-item {
    display: flex; flex-direction: column; gap: 2px; max-width: 82%;
    padding: 7px 11px; border-radius: 10px; font-size: 12.5px; line-height: 1.48;
    background: var(--card); border: 1px solid var(--line-2); align-self: flex-start;
  }
  .msg-item.self {
    align-self: flex-end; background: var(--green-soft); border-color: transparent;
  }
  .msg-who { font-size: 10.5px; font-weight: 600; color: var(--muted); }
  .msg-item.self .msg-who { color: var(--green); text-align: right; }
  .drawer-foot {
    margin-top: 10px; font-size: 10.5px; color: var(--faint);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }
  .cfg-row {
    display: flex; align-items: center; justify-content: space-between; gap: 14px;
    padding: 11px 14px;
  }
  .cfg-row + .cfg-row { border-top: 1px solid var(--line-2); }
  .cfg-row.indent { padding-left: 30px; background: var(--card-2); }
  .mini-stats {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    background: var(--card); border: 1px solid var(--line); border-radius: 12px;
    overflow: hidden; box-shadow: var(--card-shadow);
  }
  .mini-stat { padding: 12px 14px; }
  .mini-stat + .mini-stat { border-left: 1px solid var(--line-2); }
  .mini-stat-n { font-size: 18px; font-weight: 650; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
  .mini-stat-l { font-size: 11px; color: var(--muted); margin-top: 2px; }

  /* ---- Grouped List & Rows ---- */
  .list {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    overflow: hidden; margin-bottom: 14px; box-shadow: var(--card-shadow);
  }
  .ch-main .list { margin-bottom: 0; }
  .list-pad { padding: 14px 16px; }
  .row {
    display: flex; align-items: center; gap: 12px; min-height: 54px;
    padding: 9px 14px; transition: background-color .12s;
  }
  .row + .row, .row-sep { border-top: 1px solid var(--line-2); }
  .row-ic {
    width: 28px; height: 28px; border-radius: 7px; flex: none;
    display: inline-flex; align-items: center; justify-content: center;
    background: var(--pill); color: var(--fg-2);
  }
  .row-ic.ok { background: var(--green-soft); color: var(--green); }
  .row-ic.accent { background: var(--accent-soft); color: var(--accent); }
  .row-ic.amber { background: var(--amber-soft); color: var(--amber); }
  .row-who { min-width: 0; flex: 1 1 auto; }
  .row-title {
    font-size: 13.5px; font-weight: 560; letter-spacing: -.01em; color: var(--fg);
    display: flex; align-items: center; gap: 7px; flex-wrap: wrap;
  }
  .row-sub {
    font-size: 11.5px; color: var(--muted); margin-top: 2px;
    display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; min-width: 0;
  }
  .row-sub.wrap { flex-wrap: wrap; }
  .row-sub > .sub-txt { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* ---- Lightbox Modal for Encrypted Vault Image/PDF Preview ---- */
  .modal-bg {
    position: fixed; inset: 0; z-index: 80;
    background: rgba(15, 15, 20, .66);
    -webkit-backdrop-filter: blur(8px); backdrop-filter: blur(8px);
    display: flex; align-items: center; justify-content: center; padding: 24px;
  }
  .modal-bg.hidden { display: none; }
  .modal-box {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    box-shadow: var(--shadow); max-width: min(920px, 94vw); max-height: 90vh;
    width: auto; display: flex; flex-direction: column; overflow: hidden;
  }
  .modal-head {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 14px; border-bottom: 1px solid var(--line-2);
  }
  .modal-body { padding: 14px; overflow: auto; display: flex; align-items: center; justify-content: center; background: var(--card-2); }
  .modal-body img { max-width: 100%; max-height: 76vh; border-radius: 8px; display: block; }
  .modal-body iframe { width: min(820px, 86vw); height: 74vh; border: 0; border-radius: 8px; background: #fff; }
  .dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; flex: none; background: var(--faint); }
  .dot.ok { background: var(--green); }
  .dot.amber { background: var(--amber); }
  .dot.bad { background: var(--red); }
  .dot.accent { background: var(--accent); }

  .row-right { display: flex; align-items: center; gap: 10px; flex: none; }
  .meta-link {
    font-size: 12px; color: var(--ctl-fg); font-variant-numeric: tabular-nums;
    display: inline-flex; align-items: center; gap: 3px; white-space: nowrap;
  }
  .meta-link .chev { color: var(--faint); font-size: 13px; }

  /* ---- Pop-up Pill Controls & Buttons ---- */
  .pill {
    display: inline-flex; align-items: center; gap: 6px;
    height: 28px; padding: 0 11px; border-radius: 7px;
    background: var(--pill); color: var(--fg); font-size: 12px; font-weight: 500;
    border: 1px solid transparent; white-space: nowrap;
    transition: background-color .12s, border-color .12s, transform .1s;
  }
  .pill:hover { background: var(--pill-hover); }
  .pill:active { transform: scale(.98); }
  .pill.sm { height: 24px; padding: 0 9px; font-size: 11.5px; border-radius: 6px; }
  .pill.primary { background: var(--fg); color: var(--card); }
  .pill.primary:hover { opacity: .9; background: var(--fg); }
  .pill.accent { background: var(--accent-soft); color: var(--accent); }
  .pill.accent:hover { background: color-mix(in srgb, var(--accent) 18%, var(--accent-soft)); }
  .pill.selected { background: var(--accent-soft); color: var(--accent); border-color: color-mix(in srgb, var(--accent) 40%, transparent); }
  .pill.outline { background: var(--card); border-color: var(--line); color: var(--fg-2); }
  .pill.outline:hover { background: var(--pill); color: var(--fg); }
  .pill.danger { color: var(--red); }
  .pill.danger:hover { background: var(--red-soft); }

  /* Subtle status chip */
  .chip {
    display: inline-flex; align-items: center; gap: 5px;
    height: 21px; padding: 0 8px; border-radius: 999px;
    font-size: 11px; font-weight: 500; background: var(--pill); color: var(--fg-2);
    white-space: nowrap;
  }
  .chip.ok { background: var(--green-soft); color: var(--green); }
  .chip.amber { background: var(--amber-soft); color: var(--amber); }
  .chip.bad { background: var(--red-soft); color: var(--red); }
  .chip.accent { background: var(--accent-soft); color: var(--accent); }
  .chip.mono { font-family: var(--code); }

  /* ---- Monochrome macOS Toggle Switch (exact Magpie agents-light aesthetic) ---- */
  .switch {
    position: relative; width: 34px; height: 20px; border-radius: 999px;
    background: var(--switch-off); transition: background-color .18s var(--ease);
    flex: none; padding: 0; border: 0;
  }
  .switch::after {
    content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px;
    border-radius: 50%; background: var(--switch-knob);
    box-shadow: 0 1px 2px rgba(0,0,0,.2);
    transition: transform .18s var(--ease);
  }
  .switch.on { background: var(--switch-on); }
  .switch.on::after { transform: translateX(14px); }
  .switch:disabled { opacity: .45; cursor: not-allowed; }

  /* ---- Collapsible "Show more" Row ---- */
  .fold-btn {
    width: 100%; border-top: 1px solid var(--line-2); padding: 10px;
    display: flex; align-items: center; justify-content: center; gap: 5px;
    font-size: 12px; color: var(--muted); transition: color .14s, background-color .14s;
  }
  .fold-btn:hover { color: var(--fg); background: var(--card-2); }
  .fold-panel.hidden { display: none; }
  .fold-panel > .row:first-child { border-top: 1px solid var(--line-2); }

  /* ---- Section Label & Sub-segmented Switch ---- */
  .sec-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin: 18px 2px 8px;
  }
  .sec-title {
    font-size: 11.5px; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; color: var(--muted);
  }
  .sub-seg {
    display: inline-flex; align-items: center; gap: 2px; padding: 2px;
    border-radius: 8px; background: var(--seg-track);
  }
  .sub-seg button {
    height: 24px; padding: 0 11px; border-radius: 6px; font-size: 12px; font-weight: 500; color: var(--ctl-fg);
    transition: color .12s, background-color .12s;
  }
  .sub-seg button:hover:not(.on) { color: var(--fg); }
  .sub-seg button.on { background: var(--seg-thumb); color: var(--fg); box-shadow: var(--seg-edge); }

  /* ---- Magpie Usage-Style Unified Stat Strip ---- */
  .stat-strip {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    background: var(--card); border: 1px solid var(--line); border-radius: 12px;
    overflow: hidden; margin-bottom: 14px;
  }
  .stat-cell { padding: 14px 16px; min-width: 0; }
  .stat-cell + .stat-cell { border-left: 1px solid var(--line-2); }
  .stat-num { font-size: 22px; font-weight: 650; letter-spacing: -.03em; font-variant-numeric: tabular-nums; line-height: 1.15; }
  .stat-lbl { font-size: 10.5px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase; color: var(--muted); margin-top: 4px; }
  .stat-sub { font-size: 11.5px; color: var(--ctl-fg); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  /* ---- Inputs, Selects, Textareas ---- */
  input[type=text], input[type=password], select, textarea {
    background: var(--card); color: var(--fg); border: 1px solid var(--line);
    border-radius: 7px; padding: 6px 10px; font-size: 12.5px; outline: none;
    transition: border-color .12s, box-shadow .12s;
  }
  input[type=text]:focus, input[type=password]:focus, select:focus, textarea:focus {
    border-color: var(--accent); box-shadow: 0 0 0 2.5px var(--accent-soft);
  }
  select.pill-sel {
    height: 28px; padding: 0 24px 0 10px; background: var(--pill); border: 1px solid var(--line);
    font-size: 12px; font-weight: 500; cursor: pointer; line-height: 1;
  }
  select.pill-sel:hover { background: var(--pill-hover); }

  /* ---- Detail Panes & Exchange Pairs ---- */
  .split { display: grid; grid-template-columns: 1fr 1.15fr; gap: 12px; }
  .pane {
    background: var(--card-2); border: 1px solid var(--line-2); border-radius: 9px;
    padding: 11px 12px; font-size: 12.5px;
  }
  .pane-h {
    font-size: 10.5px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase;
    color: var(--muted); margin-bottom: 7px;
  }
  .exchange {
    border: 1px solid var(--line-2); border-radius: 8px; padding: 6px 8px;
    margin-bottom: 8px; background: var(--card);
  }
  .turn { border-left: 2.5px solid var(--line); padding: 4px 9px; margin: 4px 0; font-size: 12px; color: var(--muted); }
  .turn.cited {
    border-left-color: var(--accent); background: var(--accent-soft); color: var(--fg);
    border-radius: 0 6px 6px 0;
  }
  .turn-meta { font-family: var(--code); font-size: 10.5px; color: var(--muted); margin-bottom: 2px; }
  .pill-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .act-bar {
    display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
    margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line-2);
  }
  .note-in { flex: 1; min-width: 200px; height: 28px; }

  pre.code-out {
    background: var(--card-2); border: 1px solid var(--line-2); border-radius: 9px;
    padding: 12px 14px; overflow-x: auto; font-family: var(--code); font-size: 11.5px;
    line-height: 1.55; white-space: pre-wrap; word-break: break-word; color: var(--fg-2);
  }

  /* ---- Tables inside Cards ---- */
  table.clean { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.clean th, table.clean td { padding: 8px 12px; text-align: left; border-top: 1px solid var(--line-2); vertical-align: top; }
  table.clean thead th { border-top: 0; font-size: 11px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; background: var(--card-2); }

  /* ---- Bottom Scope Bar ---- */
  .scope-bar {
    max-width: 1080px; margin: 6px auto 0; padding: 10px 22px 0;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  }
  .scope-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .scope-lbl { font-size: 11px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
  .scope-pill {
    display: inline-flex; align-items: center; gap: 6px;
    height: 28px; padding: 0 12px; border-radius: 999px;
    background: var(--card); border: 1px solid var(--line); color: var(--fg-2);
    font-size: 12px; font-weight: 500; transition: border-color .12s, color .12s, background-color .12s;
  }
  .scope-pill:hover { border-color: var(--faint); color: var(--fg); }
  .scope-pill.on { border-color: var(--fg); color: var(--fg); }
  .scope-pill .pdot { width: 5px; height: 5px; border-radius: 50%; background: var(--accent); opacity: .75; }
  .scope-right { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }

  /* ---- Quiet Floating Toast (replaces browser alert) ---- */
  .toast {
    position: fixed; left: 50%; bottom: 20px; transform: translateX(-50%) translateY(10px);
    background: var(--fg); color: var(--card);
    padding: 7px 14px; border-radius: 999px; font-size: 12px; font-weight: 500;
    box-shadow: var(--shadow); opacity: 0; pointer-events: none; z-index: 60;
    transition: opacity .18s var(--ease), transform .18s var(--ease);
    max-width: min(560px, calc(100vw - 32px)); text-align: center;
  }
  .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }

  /* ---- Vault Form Grid & Profile Cards ---- */
  .grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .prof-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 12px; }
  .prof-card {
    background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 15px 16px;
  }
  ul.pts { margin: 6px 0 0 16px; font-size: 12.5px; color: var(--fg-2); }
  ul.pts li { margin: 4px 0; }
  .empty { padding: 34px 20px; text-align: center; color: var(--muted); font-size: 12.5px; }
  .empty strong { display: block; color: var(--fg); font-weight: 560; margin-bottom: 4px; }

  /* ---- Plan B: Native macOS Sidebar + Canvas App Shell (OrbStack / Granola / Dayflow) ---- */
  html, body { height: 100%; }
  body {
    font: 13px/1.5 var(--font);
    background: var(--bg);
    color: var(--fg);
    -webkit-font-smoothing: antialiased;
    padding-bottom: 0;
    overflow: hidden;
  }
  .app-shell {
    display: grid;
    grid-template-columns: 226px minmax(0, 1fr);
    height: 100vh;
    width: 100vw;
    overflow: hidden;
  }
  .sidebar {
    background: var(--sidebar);
    border-right: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    height: 100vh;
    overflow: hidden;
    user-select: none;
  }
  .sb-head {
    padding: 14px 12px 10px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    flex: none;
  }
  body.native-macos .sb-head { padding-top: 38px; }
  body.native-macos .mid-head { padding-top: 28px; }
  body.native-macos .detail-head { padding-top: 28px; }
  body.native-macos .canvas-pad { padding-top: 30px; }
  .sb-cmdk {
    margin: 0 10px 10px;
    height: 30px;
    padding: 0 10px;
    border-radius: 8px;
    background: var(--card);
    border: 1px solid var(--line);
    color: var(--muted);
    font-size: 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    transition: border-color .12s, color .12s;
    flex: none;
  }
  .sb-cmdk:hover { border-color: var(--faint); color: var(--fg); }
  .kbd {
    font-family: var(--code); font-size: 10.5px; color: var(--muted);
    padding: 1px 5px; border-radius: 5px; background: var(--pill);
  }
  .sb-scroll {
    flex: 1 1 auto;
    overflow-y: auto;
    padding: 2px 8px 10px;
  }
  .sb-sec {
    font-size: 10.5px; font-weight: 600; letter-spacing: .04em;
    color: var(--muted); padding: 10px 10px 4px;
  }
  .sb-item {
    width: 100%;
    display: flex; align-items: center; gap: 9px;
    padding: 7px 10px; border-radius: 8px;
    font-size: 12.5px; font-weight: 500; color: var(--fg-2);
    text-align: left;
    transition: background-color .1s, color .1s;
  }
  .sb-item:hover { background: color-mix(in srgb, var(--card) 58%, transparent); color: var(--fg); }
  .sb-item.on {
    background: var(--card); color: var(--fg); font-weight: 600;
    box-shadow: var(--seg-edge);
  }
  .sb-ic {
    width: 18px; height: 18px; flex: none;
    display: inline-flex; align-items: center; justify-content: center;
    color: var(--ctl-fg);
  }
  .sb-item.on .sb-ic { color: var(--fg); }
  .sb-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sb-cnt { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; flex: none; }
  .sb-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); flex: none; }
  .sb-foot {
    padding: 10px;
    border-top: 1px solid var(--line-2);
    display: flex; flex-direction: column; gap: 7px;
    flex: none;
  }
  .sb-scope-sel {
    width: 100%; height: 28px; padding: 0 8px; border-radius: 7px;
    background: var(--card); border: 1px solid var(--line);
    font-size: 12px; color: var(--fg-2); cursor: pointer;
  }
  .sb-foot-row {
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    padding: 2px 4px; font-size: 11.5px; color: var(--muted);
  }
  .sb-debug-btn {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 3px 7px; border-radius: 6px; font-size: 11.5px; color: var(--muted);
    transition: background-color .12s, color .12s;
  }
  .sb-debug-btn:hover, .sb-debug-btn.on { background: var(--card); color: var(--fg); }

  /* Right Main Workspace Canvas */
  .app-main {
    height: 100vh;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    min-width: 0;
    background: var(--bg);
  }
  .view { flex: 1 1 auto; min-height: 0; overflow-y: auto; animation: view-in .15s var(--ease); }
  .view:not(.flush) { padding: 24px 28px 46px; }
  .view:not(.flush) > * { max-width: 920px; margin-left: auto; margin-right: auto; }
  .view.hidden { display: none; }
  .view.flush { overflow: hidden; display: flex; flex-direction: column; }
  .view.flush.hidden { display: none; }
  .canvas-pad { max-width: 920px; margin: 0 auto; padding: 24px 28px 46px; }

  /* ---- Today Memory Artifact Timeline (Dayflow-inspired) ---- */
  .tl-head {
    display: flex; align-items: flex-end; justify-content: space-between;
    gap: 14px; flex-wrap: wrap; margin-bottom: 16px;
  }
  .tl-date { font-size: 11.5px; color: var(--muted); font-weight: 500; }
  .tl-title { font-size: 20px; font-weight: 680; letter-spacing: -.025em; color: var(--fg); margin-top: 2px; }
  .tl-sub { font-size: 12.5px; color: var(--muted); margin-top: 3px; }
  .tl-filters {
    display: flex; align-items: center; justify-content: space-between;
    gap: 10px; flex-wrap: wrap; margin-bottom: 18px;
  }
  .tl-rail {
    position: relative;
    display: flex; flex-direction: column; gap: 12px;
    padding-left: 22px;
  }
  .tl-rail::before {
    content: ""; position: absolute; left: 6px; top: 14px; bottom: 14px;
    width: 1.5px; background: var(--line);
  }
  .tl-group-lbl {
    font-size: 11px; font-weight: 650; letter-spacing: .04em; text-transform: uppercase;
    color: var(--muted); margin: 14px 0 4px -22px; display: flex; align-items: center; gap: 8px;
  }
  .tl-group-lbl::after { content: ""; flex: 1; height: 1px; background: var(--line-2); }
  .tl-node { position: relative; }
  .tl-pin {
    position: absolute; left: -21px; top: 18px;
    width: 11px; height: 11px; border-radius: 50%;
    border: 2.5px solid var(--bg); background: var(--muted);
  }
  .tl-pin.indigo { background: var(--accent); }
  .tl-pin.amber { background: var(--amber); }
  .tl-pin.sky { background: var(--sky); }
  .tl-pin.rose { background: var(--rose); }
  .tl-pin.violet { background: var(--violet); }
  .tl-pin.teal { background: var(--teal); }
  .tl-pin.emerald { background: var(--green); }
  .tl-pin.slate { background: var(--ctl-fg); }
  .tl-pin.draft { background: var(--faint); }
  .tl-pin.decision { background: var(--accent); }
  .tl-pin.memory { background: var(--green); }
  .tl-pin.curated { background: var(--green); }
  .tl-pin.pending { background: var(--amber); }

  /* Semantic Memory Type Pills & Filter Ribbon */
  .kind-pill {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 2px 8px; border-radius: 6px; font-size: 11px; font-weight: 600;
    letter-spacing: -.005em; white-space: nowrap;
  }
  .kind-pill::before {
    content: ""; width: 5.5px; height: 5.5px; border-radius: 50%; background: currentColor; flex: none;
  }
  .kind-pill.indigo { background: var(--accent-soft); color: var(--accent); }
  .kind-pill.amber { background: var(--amber-soft); color: var(--amber); }
  .kind-pill.sky { background: var(--sky-soft); color: var(--sky); }
  .kind-pill.rose { background: var(--rose-soft); color: var(--rose); }
  .kind-pill.violet { background: var(--violet-soft); color: var(--violet); }
  .kind-pill.teal { background: var(--teal-soft); color: var(--teal); }
  .kind-pill.emerald { background: var(--green-soft); color: var(--green); }
  .kind-pill.slate { background: var(--pill); color: var(--fg-2); }
  .kind-pill.draft { background: var(--card-2); color: var(--muted); border: 1px dashed var(--line); }

  .kind-ribbon {
    display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .kind-flt {
    display: inline-flex; align-items: center; gap: 5px;
    height: 28px; padding: 0 10px; border-radius: 999px;
    background: var(--card); border: 1px solid var(--line);
    color: var(--fg-2); font-size: 12px; font-weight: 500;
    transition: border-color .12s, background-color .12s, color .12s;
  }
  .kind-flt:hover { border-color: var(--faint); color: var(--fg); }
  .kind-flt.on { background: var(--fg); border-color: var(--fg); color: var(--card); }
  .kind-flt .kdot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
  .kind-flt .kcnt { font-size: 11px; opacity: .72; font-variant-numeric: tabular-nums; }
  .kind-flt.on .kdot { background: currentColor !important; opacity: .85; }

  .tl-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .tl-fb-stat {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 3px 9px; border-radius: 999px; font-size: 11.5px;
    background: var(--card); border: 1px solid var(--line); color: var(--fg-2);
    cursor: pointer; transition: border-color .12s, color .12s;
  }
  .tl-fb-stat:hover { border-color: var(--faint); color: var(--fg); }

  .mem-card {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    box-shadow: var(--card-shadow); overflow: hidden;
    transition: border-color .14s, opacity .14s;
  }
  .mem-card.is-draft { border-style: dashed; background: color-mix(in srgb, var(--card) 92%, var(--bg)); }
  .mem-card.is-dismissed { opacity: .66; }
  .mem-card:hover { border-color: var(--faint); }
  .mem-card-main { padding: 14px 17px 12px; cursor: pointer; }
  .mem-card-top {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 7px; flex-wrap: wrap;
  }
  .mem-card-title {
    font-size: 14px; font-weight: 620; letter-spacing: -.015em; color: var(--fg); line-height: 1.4;
  }
  .mem-card-body {
    font-size: 12.5px; color: var(--fg-2); line-height: 1.58; margin-top: 5px;
    white-space: pre-wrap; word-break: break-word;
  }
  .mem-card-body.clamp {
    display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
  }
  .mem-tags { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; margin-top: 8px; }
  .mem-tag {
    font-size: 11px; color: var(--muted); background: var(--pill);
    padding: 1px 7px; border-radius: 999px;
  }
  .mem-fb-note {
    margin-top: 8px; padding: 6px 10px; border-radius: 8px;
    background: var(--card-2); border: 1px solid var(--line-2);
    font-size: 11.5px; color: var(--fg-2);
    display: flex; align-items: center; gap: 7px; flex-wrap: wrap;
  }
  .mem-fb-note.ok { background: var(--green-soft); border-color: transparent; color: var(--green); }
  .mem-fb-note.warn { background: var(--amber-soft); border-color: transparent; color: var(--amber); }
  .mem-fb-note.bad { background: var(--red-soft); border-color: transparent; color: var(--red); }

  .mem-meta-grid {
    border-top: 1px solid var(--line-2);
    background: var(--card-2);
    padding: 9px 17px 9px;
    display: flex; flex-direction: column; gap: 6px;
  }
  .mem-meta-row {
    display: flex; align-items: center; gap: 7px; flex-wrap: wrap; font-size: 11.5px;
  }
  .mem-meta-lbl {
    width: 54px; flex: none; font-size: 11px; font-weight: 600; color: var(--muted);
  }
  .src-pill {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 2px 8px; border-radius: 6px; font-size: 11.5px; font-weight: 500;
    background: var(--card); border: 1px solid var(--line); color: var(--fg-2);
  }
  .scope-tag {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 500;
    background: var(--pill); color: var(--fg-2);
  }
  .scope-tag.clickable { cursor: pointer; transition: filter .12s, transform .1s; }
  .scope-tag.clickable:hover { filter: brightness(.95); }
  .scope-tag.ok { background: var(--green-soft); color: var(--green); }
  .scope-tag.amber { background: var(--amber-soft); color: var(--amber); }
  .scope-tag.accent { background: var(--accent-soft); color: var(--accent); }
  .scope-tag.red { background: var(--red-soft); color: var(--red); }

  /* Subtle Plan-B Action & Feedback Footer Bar */
  .mem-act-bar {
    border-top: 1px solid var(--line-2);
    background: var(--card);
    padding: 7px 14px;
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  .mem-act-left, .mem-act-right { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
  .act-btn {
    height: 26px; padding: 0 9px; border-radius: 7px;
    display: inline-flex; align-items: center; gap: 5px;
    font-size: 11.5px; font-weight: 500; color: var(--ctl-fg);
    background: transparent; border: 1px solid transparent;
    transition: background-color .12s, color .12s, border-color .12s;
  }
  .act-btn:hover { background: var(--pill); color: var(--fg); }
  .act-btn.on { background: var(--pill); color: var(--fg); border-color: var(--line); font-weight: 600; }
  .act-btn.ok { background: var(--green-soft); color: var(--green); font-weight: 600; }
  .act-btn.accent { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
  .act-btn.danger:hover { background: var(--red-soft); color: var(--red); }

  /* Inline Annotation / Feedback / Promote / Quick-Create Drawers */
  .mem-drawer {
    border-top: 1px solid var(--line);
    background: var(--card-2);
    padding: 13px 17px 14px;
    display: flex; flex-direction: column; gap: 10px;
    animation: view-in .12s var(--ease);
  }
  .mem-drawer-title {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 12px; font-weight: 650; color: var(--fg);
  }
  .fb-chip-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .fb-chip {
    height: 27px; padding: 0 10px; border-radius: 999px; font-size: 11.5px; font-weight: 500;
    background: var(--card); border: 1px solid var(--line); color: var(--fg-2);
    transition: border-color .12s, background-color .12s, color .12s;
  }
  .fb-chip:hover { border-color: var(--faint); color: var(--fg); }
  .fb-chip.on { background: var(--fg); border-color: var(--fg); color: var(--card); }
  .fb-chip.warn.on { background: var(--amber); border-color: var(--amber); color: #fff; }
  .fb-chip.bad.on { background: var(--red); border-color: var(--red); color: #fff; }

  .edit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
  .edit-field { display: flex; flex-direction: column; gap: 4px; }
  .edit-field.full { grid-column: 1 / -1; }
  .edit-field label { font-size: 11px; font-weight: 600; color: var(--muted); }
  .edit-field input, .edit-field textarea, .edit-field select {
    width: 100%; border: 1px solid var(--line); border-radius: 8px;
    background: var(--card); color: var(--fg);
    padding: 7px 10px; font: 12.5px/1.45 var(--font);
  }
  .edit-field textarea { min-height: 68px; resize: vertical; }
  .edit-field input:focus, .edit-field textarea:focus, .edit-field select:focus {
    outline: none; border-color: var(--accent);
  }
  .quick-compose {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 15px 17px; margin-bottom: 16px; box-shadow: var(--card-shadow);
    display: flex; flex-direction: column; gap: 11px;
    animation: view-in .14s var(--ease);
  }
  .mem-ev-drawer {
    border-top: 1px solid var(--line-2);
    padding: 11px 17px 13px;
    background: var(--card);
    display: flex; flex-direction: column; gap: 7px;
  }
  .ev-sample {
    padding: 7px 10px; border-radius: 8px; background: var(--card-2);
    border: 1px solid var(--line-2); font-size: 12px;
  }

  /* ---- Connect Agents Studio & Generic Connector Multi-Surface Reader ---- */
  .agent-stat-grid {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 16px;
  }
  .agent-stat {
    background: var(--card); border: 1px solid var(--line); border-radius: 12px;
    padding: 12px 14px; box-shadow: var(--card-shadow);
  }
  .agent-stat-num { font-size: 20px; font-weight: 680; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
  .agent-stat-lbl { font-size: 11.5px; color: var(--muted); margin-top: 2px; }
  .agent-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 11px; margin-bottom: 18px;
  }
  .agent-card {
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 14px 16px; box-shadow: var(--card-shadow);
    display: flex; flex-direction: column; justify-content: space-between; gap: 10px;
    transition: border-color .14s;
  }
  .agent-card:hover { border-color: var(--faint); }
  .agent-card.connected { border-color: color-mix(in srgb, var(--green) 36%, var(--line)); }
  .code-pre {
    background: var(--card-2); border: 1px solid var(--line); border-radius: 10px;
    padding: 11px 13px; font: 11.5px/1.55 var(--code); color: var(--fg-2);
    overflow-x: auto; white-space: pre-wrap; word-break: break-all; max-height: 260px; overflow-y: auto;
  }
  .tool-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .tool-card {
    padding: 9px 11px; border-radius: 9px; background: var(--card-2); border: 1px solid var(--line-2);
  }
  .wx-article-body {
    max-width: 720px; margin: 0 auto; font-size: 13.5px; line-height: 1.75; color: var(--fg);
    white-space: pre-wrap; word-break: break-word;
    background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 20px 24px;
  }
  @media (max-width: 780px) {
    .agent-stat-grid, .agent-grid, .tool-grid { grid-template-columns: 1fr; }
  }

  /* ---- 3-Column Connector & Browser Split Panes (Granola / Mail / OrbStack style) ---- */
  .split-pane {
    display: grid;
    grid-template-columns: 288px minmax(0, 1fr);
    height: 100%;
    min-height: 0;
    overflow: hidden;
  }
  .mid-col {
    border-right: 1px solid var(--line);
    background: var(--card);
    display: flex; flex-direction: column;
    min-height: 0; overflow: hidden;
  }
  .mid-head {
    padding: 14px 13px 11px;
    border-bottom: 1px solid var(--line-2);
    display: flex; flex-direction: column; gap: 9px;
    flex: none;
  }
  .mid-head-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .mid-title { font-size: 14.5px; font-weight: 650; letter-spacing: -.015em; }
  .mid-scroll { flex: 1 1 auto; overflow-y: auto; }
  .mid-item {
    width: 100%; text-align: left; padding: 11px 13px;
    border-bottom: 1px solid var(--line-2);
    display: flex; align-items: center; gap: 10px;
    transition: background-color .1s; cursor: pointer;
  }
  .mid-item:hover { background: var(--card-2); }
  .mid-item.on { background: var(--pill); }
  .detail-col {
    display: flex; flex-direction: column;
    min-height: 0; overflow: hidden; background: var(--bg);
  }
  .detail-head {
    padding: 13px 22px;
    border-bottom: 1px solid var(--line);
    background: var(--card);
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    flex: none;
  }
  .detail-scroll { flex: 1 1 auto; overflow-y: auto; padding: 20px 24px 28px; }
  .detail-foot {
    padding: 10px 22px;
    border-top: 1px solid var(--line);
    background: var(--card);
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    flex: none;
  }

  /* ---- ⌘K Floating Command & Memory Search Palette ---- */
  .cmdk-bg {
    position: fixed; inset: 0; z-index: 90;
    background: rgba(15, 16, 22, .46);
    -webkit-backdrop-filter: blur(8px); backdrop-filter: blur(8px);
    display: flex; align-items: flex-start; justify-content: center;
    padding: 11vh 20px 24px;
  }
  .cmdk-bg.hidden { display: none; }
  .cmdk-box {
    width: min(760px, 100%);
    background: var(--card); border: 1px solid var(--line); border-radius: 16px;
    box-shadow: var(--shadow); overflow: hidden;
    display: flex; flex-direction: column;
    animation: view-in .12s var(--ease);
  }
  .cmdk-top {
    padding: 12px 16px; border-bottom: 1px solid var(--line-2);
    display: flex; align-items: center; gap: 10px;
  }
  .cmdk-input {
    flex: 1; border: 0 !important; background: transparent !important;
    box-shadow: none !important; padding: 2px 0 !important; font-size: 14px !important;
  }
  .cmdk-body {
    display: grid; grid-template-columns: 1fr 1.1fr; height: 370px; min-height: 0;
  }
  .cmdk-list { border-right: 1px solid var(--line-2); overflow-y: auto; }
  .cmdk-row {
    width: 100%; text-align: left; padding: 10px 14px; border-bottom: 1px solid var(--line-2);
    cursor: pointer; transition: background-color .1s;
  }
  .cmdk-row:hover, .cmdk-row.on { background: var(--card-2); }
  .cmdk-preview {
    padding: 16px 18px; overflow-y: auto; display: flex; flex-direction: column; justify-content: space-between;
    background: var(--bg);
  }

  @media (max-width: 860px) {
    body { overflow: auto; height: auto; }
    .app-shell { grid-template-columns: 1fr; height: auto; overflow: visible; }
    .sidebar { height: auto; border-right: 0; border-bottom: 1px solid var(--line); }
    .sb-scroll { display: flex; gap: 4px; overflow-x: auto; padding: 6px 10px; }
    .sb-sec, .sb-foot { display: none; }
    .sb-item { width: auto; flex: none; }
    .app-main { height: auto; overflow: visible; }
    .split-pane { grid-template-columns: 1fr; height: auto; overflow: visible; }
    .mid-col { border-right: 0; border-bottom: 1px solid var(--line); max-height: 340px; }
    .cmdk-body { grid-template-columns: 1fr; height: auto; max-height: 62vh; }
  }
</style>
</head>
<body>

<div class="app-shell">
  <!-- Plan B: Full-Height Native macOS Left Sidebar -->
  <aside class="sidebar">
    <div>
      <div class="sb-head">
        <div class="brand" title="Raw Memory · Every agent's context, one place.">
          <span class="brand-mark" aria-hidden="true">
            <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAAPVUlEQVR42rVaTYxcV1b+zrn3vfrt6mp37NhxJ3HGSWcm1mQiYuIZZRKYicSIRKMssmYJCxBIbFiAYMGCkUAaIaEBCdixQ4NEMgMCpCjSAMM4OJkoiSE/dsdut2PHP2lXubvq/dx7Dot730+VO0ue9PTq99U5557zne87twhLh6oSAENErnrtww8/PL66uvoQc/KgtXREgHVmHhiinlefMrM1xpAKAyAA2rphuAgEXL/IcOJVnDgyVKj3cwD7YNwW526IyJXJZLL9+OOPX23ZZQF4ItK2vXbJeMPMXlXdxe2LX10frb+cJMm3jDFfAdHhTppa/D8fqkCW5W5lZfXmdG//f11RvrG7O32ViN4jIqiqISJffZ7aHhKRO3fu3LFHH3vsj3vd7q+ladqp3hcVeBEFoASoQsOvgQAYqDKAcF8iQAVQaP0D+gUGV+tF4aYEVSJmSqwBxS9nWZ7P59nfbW1d+KPTp09fq2ytb/LGG29YALh48eKTs9nsI1VVr14LV5aFK1xeFlK4UkvfOl0RT69FqVqUPp6iRek0L8JZFM3j+swPeK1wmuWlZnmh86zQ2SyT2Tx3s3le5oVTVdW7d/c/+uCDi0+2bSYNoaOPPvro6MaDG//e7/UfKX1ZArAUY1BFjxbCqSHywgCkXkvVuDL1h6sQt3Jk4Wbh/WpFdeH+BBCgqqqirt/vJNPp/ifXr199bnNz8zoAZQCWiOTI/Ue+F4x3JYGS9i8QxWfa+jHYaLxW6QXxHiqC4INCRePzeBUNj+N7IgJxAgn5FgzWVnJR9YiIiJPZrCxHo8Ejq6P7vkdEAsCSqtL29vbTR48d/S9jDIsKARSsJyyhiQDgmPOxElSQpmbxY9oEul2cdUjileM1LxxEpPrVpS9WPhHgVdmwOufk+mc73zh58uRbloj01ue3XkmT1JbeOQLZA6Ehwh9gYhmHyKWJxfv/8zHO/vfbmE73UHrXRB9VSkQTiEAxssyMTprikUcexC89+3X0uj148YtORJAgrVaGyHvxg2HH9u+OXiGic/a1187106TzfMxdUiIsRL9OaQbAdeRFBEli8JP/+Bn+/Ad/i9n+DMS8tGzxFgSQ3htZEOC8x8/feR+/+1u/jiRJFqEJVKeVIiwhBaRCmnafP3futb49cWL4kDFmk4igAPMBkSdiqHIwTSXeW7G/P8OrP/4XzOdzjEYjiPi4Svc6EL9y4PGzN9/G2998D9/8xjMoihLEFCPPwQYFCAQlhUDZe4IxvJmmmw/xcNx/mA0f8iogiuGPoBzCwKHWY2EGL0LR3bhxE5PJXXTSDkQUqtQUafv0AvUSinbprI7L2zvw3kNVQLpofLtuCESlc2DmQ71e+rDtJMlGN+1w6UsloohbATmIDKBcowoo3FBEoF5xe3cXu5MJiqKAc24xfShEjYhAzLBsKkg8sMQmkynKsgRiqjZwW2VcrCcGvHjt9rqcJJ0Na5mPNFlJpCrxezbkOwDmYEhdkAoIe3S7HTy08QDK0oGZoVpBaNW5PZzzyLMCe/v7EC9IOx2I6kI6kQJ5nsN7D2PMAoRpu4fHrqQKtZbIGD5iTZKsxaVRqESHTSzYYM2N3Tu4vPMp8ryA9x4iGrFb8dKLLzYQHnFeVOG9R1k6FEWJsixQFjneevsdXLq0jU6nC6HoRDTWOQdXOkANyIQWSkxLnENR4RITYIxZs0Q0CIGVCHGhYFUVpIqbn+/i9Z/8DPv7MzBzDYM1LDLHJkdhBURDUxMP8WEVqiZw5szX4Z3DztVPkabdOroaooqVlRWkqQUIKAtFURQR2Zp+QIvMYGCh0mu8rEgZoiElPr3+GabTu+j3elWW1YlZPSRiVAkqIoFZ+EjkSOG8R55lmDLhiVNfxqXtbaTREoGik6a4+MklfP8v/hLDwRD3338YZ37xNI4fO4Ysz4MTqk2jjPmnSj0LQlIza+W6qhQe8yzD7c8nUFU452rWSBRqAlXPgNZLLBVFiKvgIwIZw8jyHP1uCmsNVAQAQUWRph1sbW3hn3/8I3S6fQDA8eMP4Pt/9id4+qmvIcvzuPqLrJZUE7ZsTdVlWz5CvCDLMuzP5vDOx7SQYKAXeC+Q6ozvVXyoet1HLlS9X5YlRARMFGqoRqFAI0YrKxitrGA8GuHK9lX84K/+BkVRLFAT0shoFGBrDYeCrYhaxQjDD2ZZhmyeQVXgvYN4D+9dbaiPZ5XvjTO+qYPoWOWwdz4uVrQCwZHwOQ/vPJz3GAx6uHz5Cq5/dgNsuO49ikWexQ1c+di5mwaUFwX257NosESD47WKukrzmvfBCPHRQYGrHGytgmJZTykq+G4DRJ7nmN69W1ewtkklAWBpJCXVN2pccs4hzwI+lzHvF8+KIzWHaLUSvr6G6HuICvKigIo06BJQAN57oKXgArSWyPN5DChAFS/lAzRxmzVWISryEvN5BvEeLkaF6wIOxhNJTZOrjt2OuETjvYT+kZfharjF6JQC3KIlimJaudIhtpyIeoud3FZ8RFUXMB4ElGWJ+XwOZgbHqDERwBRpgoBq9kq1cBFtIZFvnFFVZHkGEQ9LaQvVAzC0xZuiCobE9OJGUdXLDdiqCmiJdxAIXhyKIodN0uhAO324htRIc2NDaqA0ONOsBAjIiwK+zlOtRy5lmbcLIICJhK5eww81XFtjCVvI8nyiObz3yIscxAaCxlhu9wEGqMaC8IOVlAzGhwL1ET7Lsqh7AIiQJBZZNsN0MoExdkFAaxVxAsI4iFupGp7ae7QgUX0PEUFRFEiSTmSnVNcB2o8jgmnEuMCHpFZlEp0BM5zzdSGqeNyd7mHnyifwziHtdVo1QHWPaCSp1sZTnULLU5pKxMQuWZYlvHioNA5I1AxRIC5NGLRJpbYmEAGBkWdzfPzBedgkCQHKMxhj0esPGwXWumUtSygkti4I/yUUqpS8QmokcM7V+Uw1+QEa7RMLX1u5uSBoUK8CsaAoS2TZDInvwFiLXm8AY5NAFZZFvS6Af03v2+lul8j2guBIEgONRagiddpUEq8GLVocX9Sp1JoTVeOVoijQ6Q3Q6/YbToXla0v9UTUzMvX66MGz0aqJKUgJqkCv141jwpDTFDE76NyKyFFrxNgaUGmLLCtqNJnt7wFKsWDRGL08DKsTOUSelvR15YVtNw+Kva6K3Hh1FeOVAaazOYbDAcR7gChQZtXaAWqnpbY1lNZa2hiGeI+b16/DxOkFtb94wEyIicFs6hpoCqPqAwLrfembItDWJI7Q7/fxzNNP4tV/eh1lWSBNUxAzut0uEmtbyMQx0rrQ1eueoIL5bIbz776DGzc+Q78/bCJ+AHwTEUQUSWLR6aQtHdKUmwIovfdWFSWWJ8gEGMNI0hRPPPFllGWB8+c/xOeTKaQUvPP+z3Hr1m0kadoUnyqStANigne+ptHee5SuxN50ivlsH4PhqCn8lvhXbYLHzCjLEsPhAKPRCkQFlkwrRWsFX1rvNWuWm2phQkzodLo4tLaOp556Cg9uPIjJdIKyKPHWm2fx3ttn0en163QSEdgkxWh1DVwNACLUMhPSTgej8RqYDJjDWaVuWxuIAGVZYDab4blnz2C0MorDtGWUA8RrZlVlhgOHWQRrLAaDIYxJMBysYD6fYz7PcOjQOtLeEIPBAN5LM27xDq7I0R+uwCYJmE2kHBRFkkKpohUORIQ0SaKujp3ZGgyHA5z+hRfw0ovfARHHmtGlMScgKjOrKrtVD2ZC0ygishiToN+z6Ha76PZ6GOQ5Ot1OkIqxyzSjU4PClSg+v9VqSLRQoA3xE1ib4Hd++zexsbEB7x2stUhsivVDazh67CjG40PopN1Fyh6bVeBbumtLX970oqjHl1pBH8UiRRhzqEWadEBAmGFWY48WxIEIhiiIPNUWn1nEPiIGBGBj8Pjjmzh16gm40oMNw7CBTRL0u30M+kPYxN67y6NKzjmo+ps2nxefzueZpGnKQVQ08rK9nxYRGYYNVkcr4Ip+tyJLsT+0YZFwMMp4VXS7XRw5fD/uWz8MgMBkAr8yBtYYGGNBTAvgAlEwM2VZJlmWf2r39mZXvMiuNWbdOx+nc4vGt+ksMeOxxx6DFwm5GeGymafew9pr7dpkmkE2n+PokSPY2DiOTqeLJEkjmi0Ns2hRJChUbZJQnuW7WbZ3xe7sfHL14RMbF5h1XUSVQESs90zCoYAhi6zI8Pxzz+HJJ7+Kd999D71u754e9AWT9BpBfNytefnl72I0GoEppM6CMqQlglwPHaBpamgi/sJksnPVXrt2bTKfZT/F2vgMVHXZ+Lp/V32HGceOPYA//IPfx9//8IfY2trCbDZHnX7LRmtD0Sny//F4Fd/+1i/jpRd/FaqAsabhYHrvTpPKgk3KDMyy+U9XVq5NSFU758+ff/bhE4/8W5Ik5J0natFCVaqbtCog4rG/P8NksovJdBc3b93CbH8GEReBq7Uh0aYTqBxIMFoZ4b771jEeH8Lq6mpIn6qZtRGrbXxYBuXEalGWemXn0q987dSp/7QAkr29vXOTO9N/PH786Cv7hXNkwjZTMD6uXzXJYEa/1wMzodPpYHV1HGZGsgipzV4C6ugjfj+xCbrdHvr9PqxNwly1zYcildGWNglbZPCjfmo/uXTzH7K9vXMAElLVFEDnzTffPPnoo5s/OnRovLG/N3cgts2cvoHCqh+KhCGVVx+jrwtbUlVzWxTcBEZAGWMMuL0l1fo8MS0yYwJE1Y1W+/bGZ7s725c//u4zzzxzEUBe7RN3d3d3k62trTMnT27+9Xi88vBs5uC98xTrmqpBUEtotDXrvRsXinv3Mqhmr/WOD7CAYLWgr6QdkZI1ZjTo4ObtyeWtCxd+Y3PzS2fX1tZKABlV/5EA0N/e3rY7OzuPnjhx8vdGK6OXhyu9BADKAnBhtKjxaHKDa/q0uDG4KPNaVIAa6K3TRmveBFViZrJJgjQ1YAbuTGfl3bvTV69c3vrTU6c2LqyuPuQAzIjIU/sfKgC6AJLXX389HY/XTx8+fPg7/V7/jLXJl5h5LU1TY40Fc5yOLUkkxdLjZlNlkWrpkgSnisgpXFkiz3PvVXa991v7s9nZ3du3/vXOndvnXnjhhQJACSCr/rlCS3+zYQDpZIKu6h09e/YsO+fG4/H4+HC4erybdo6xtfdZ5jFb6hFxF9DEsDUwRJAv+gvKAS+JqvPOE6gUlUzEz0XljnPuVlGU1/b2Jlfn8ztXB97e+cqZMzIejykaXgCQ6m83/wec89CdQpnB6wAAAABJRU5ErkJggg==" alt="" width="20" height="20" style="width:20px;height:20px;display:block;border-radius:5px;" />
          </span>
          <span>raw memory</span>
        </div>
        <div class="top-actions">
          <button class="icon-btn" id="themeBtn" onclick="cycleTheme()" title="切换浅色 / 深色主题">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>
          </button>
          <button class="icon-btn" id="refreshBtn" onclick="reloadAll(true)" title="刷新状态">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>
          </button>
        </div>
      </div>

      <button class="sb-cmdk" onclick="openCmdK()">
        <span style="display:inline-flex;align-items:center;gap:6px;">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
          <span>快速检索记忆…</span>
        </span>
        <span class="kbd">⌘K</span>
      </button>
    </div>

    <div class="sb-scroll" id="sidebarNav"></div>

    <div class="sb-foot" id="sidebarFoot"></div>
  </aside>

  <!-- Right Main Canvas -->
  <main class="app-main">
    <section id="tab-today" class="view"></section>
    <section id="tab-channels" class="view flush hidden"></section>
    <section id="tab-agents" class="view hidden"></section>
    <section id="tab-plugins" class="view hidden"></section>
    <section id="tab-vault" class="view hidden"></section>
    <section id="tab-memory" class="view hidden"></section>
    <section id="tab-profiles" class="view hidden"></section>
    <section id="tab-debug" class="view hidden">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px;">
        <div>
          <div style="font-size:17px;font-weight:650;letter-spacing:-.02em;">开发者调试与评测</div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;">检索联调、基准回归与记忆忠实度抽检（日常界面默认折叠隐藏）</div>
        </div>
        <div class="sub-seg" id="debugSubNav">
          <button class="on" data-dsub="query" onclick="setDebugSub('query')">检索与 Context Pack</button>
          <button data-dsub="benchmarks" onclick="setDebugSub('benchmarks')">基准评测</button>
          <button data-dsub="memory" onclick="setDebugSub('memory')">忠实度裁决</button>
        </div>
      </div>
      <div id="tab-query"></div>
      <div id="tab-benchmarks" class="hidden"></div>
      <div id="tab-debug-fidelity" class="hidden"></div>
    </section>
  </main>
</div>

<div class="toast" id="toast"></div>

<!-- Encrypted Vault Attachment Preview Modal -->
<div class="modal-bg hidden" id="previewModal" onclick="if(event.target===this) closePreviewModal()">
  <div class="modal-box">
    <div class="modal-head">
      <strong id="previewTitle" style="font-size:13px;">加密附件预览</strong>
      <div style="display:flex;gap:6px;align-items:center;">
        <a id="previewOpenLink" href="#" target="_blank" class="pill sm outline" style="text-decoration:none;">新标签打开</a>
        <button class="pill sm" onclick="closePreviewModal()">关闭</button>
      </div>
    </div>
    <div class="modal-body" id="previewBody"></div>
  </div>
</div>

<!-- Global ⌘K Floating Command & Memory Palette -->
<div class="cmdk-bg hidden" id="cmdkModal" onclick="if(event.target===this) closeCmdK()">
  <div class="cmdk-box">
    <div class="cmdk-top">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--muted);flex:none;"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
      <input id="cmdkInput" class="cmdk-input" type="text" placeholder="搜索记忆、决策、连接器会话、浏览记录…（支持中英文即时检索）" oninput="onCmdKInput(this.value)" />
      <span class="kbd">ESC</span>
    </div>
    <div class="cmdk-body" id="cmdkBody"></div>
  </div>
</div>

<script>
if (new URLSearchParams(location.search).get("native") === "1") {
  document.body.classList.add("native-macos");
  const _dragHandler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.windowDrag;
  if (_dragHandler) {
    document.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.altKey || ev.shiftKey) return;
      const t = ev.target;
      if (!(t instanceof Element)) return;
      if (t.closest("button, a, input, textarea, select, label, summary, [role='button'], [role='switch'], [onclick]")) return;
      const inHeader = ev.clientY <= 34 || Boolean(t.closest(".sb-head, .mid-head, .detail-head, .tl-head"));
      if (!inHeader) return;
      ev.preventDefault();
      _dragHandler.postMessage(ev.detail >= 2 ? "zoom" : "drag");
    });
  }
}

const STATE = {
  tab: "today",
  debugSub: "query",
  memSub: "fidelity",
  project: "",
  selectedChannel: "browser",
  showPlannedChannels: false,
  showBrowserPanel: false,
  showChatPaste: false,
  showChatConfig: false,
  showChatImportMenu: false,
  sessionFilter: "all",
  sessionQuery: "",
  wxSurface: "chat",
  wxFeeds: null,
  wxSelectedFeedId: null,
  plugins: null,
  pluginsSub: "installed",
  pluginRegistryCatalogs: {},
  pluginValResult: null,
  pluginPackResult: null,
  pluginScaffoldResult: null,
  agents: null,
  agentsTest: null,
  agentsTesting: false,
  agentsSnippetTab: "json",
  agentsPreviewQuery: "",
  browserRecent: [],
  selectedBrowserId: null,
  previewSessionId: null,
  previewMessages: [],
  previewLoading: false,
  mergeSessionId: null,
  batchMode: false,
  batchSelectedIds: {},
  batchProject: "",
  showChatDistill: false,
  distillScope: "session",
  distillDays: 14,
  distillLoading: false,
  distillData: null,
  distillChecked: {},
  showVaultForm: false,
  timeline: null,
  timelineRange: "today",
  timelineKind: "all",
  timelinePrivacy: "all",
  timelineIncludeDismissed: false,
  expandedTimelineIds: {},
  timelineCardPanel: {},
  timelineFeedbackChoice: {},
  showQuickMemoryForm: false,
  quickMemoryType: "preference",
  cmdkOpen: false,
  cmdkQuery: "",
  cmdkItems: [],
  cmdkSelectedIdx: 0,
  overview: null,
  benchmarks: null,
  channels: null,
  vault: null,
  vaultSubject: "self",
  vaultMasked: true,
  lastQuery: null,
  queryDraft: "",
  theme: localStorage.getItem("rm_theme") || "system",
};

function applyTheme() {
  const root = document.documentElement;
  if (STATE.theme === "light" || STATE.theme === "dark") {
    root.setAttribute("data-theme", STATE.theme);
  } else {
    root.removeAttribute("data-theme");
  }
  const btn = document.getElementById("themeBtn");
  if (!btn) return;
  const isDark = STATE.theme === "dark" || (STATE.theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  btn.title = `主题: ${STATE.theme}（点击切换）`;
  btn.innerHTML = isDark
    ? `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`
    : `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`;
}

function cycleTheme() {
  const isDark = STATE.theme === "dark" || (STATE.theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  STATE.theme = isDark ? "light" : "dark";
  localStorage.setItem("rm_theme", STATE.theme);
  applyTheme();
  showToast(STATE.theme === "dark" ? "已切换深色模式" : "已切换浅色模式");
}

let _toastTimer = null;
function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}
function pct(v) { return (Number(v || 0) * 100).toFixed(1) + "%"; }
function fmtNum(n) { return Number(n || 0).toLocaleString("en-US"); }

function channelIconSvg(source) {
  const map = {
    ai_chat: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>`,
    clipboard: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/></svg>`,
    voice: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>`,
    browser: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`,
    chat: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 10c0-3.3-3.1-6-7-6S3 6.7 3 10c0 1.8.9 3.4 2.4 4.5L4.5 17l2.9-1.2c.8.2 1.7.2 2.6.2"/><path d="M21 15c0-2.5-2.5-4.5-5.5-4.5S10 12.5 10 15s2.5 4.5 5.5 4.5c.7 0 1.4-.1 2-.3L20 20l-.7-2c1-.8 1.7-1.8 1.7-3z"/></svg>`,
    rss: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>`,
    globe: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/></svg>`,
    plug: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8z"/></svg>`,
    window: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/></svg>`,
    vault: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`,
    "email.local": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M22 7l-10 6L2 7"/></svg>`,
    "calendar.local": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
    "notes.obsidian": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`,
    location: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>`,
  };
  return map[source] || `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="8"/></svg>`;
}

function privacyLabel(tier) {
  if (tier === "shareable") return "Agent 可见";
  if (tier === "redacted") return "脱敏指针";
  return "仅本机私密";
}

function fmtTimeShort(tsMs) {
  if (!tsMs) return "";
  const d = new Date(Number(tsMs));
  if (isNaN(d.getTime())) return "";
  const now = new Date();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) return `${hh}:${mm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}

function fmtTodayDateBanner() {
  const d = new Date();
  const weekdays = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
  return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${weekdays[d.getDay()]}`;
}

function switchTab(name, channelSource) {
  if (name === "query" || name === "benchmarks") {
    STATE.tab = "debug";
    STATE.debugSub = name;
  } else {
    STATE.tab = name;
  }
  if (channelSource) {
    STATE.selectedChannel = channelSource;
    STATE.showChatImportMenu = false;
    STATE.showChatConfig = false;
    STATE.showChatPaste = false;
    STATE.showChatDistill = false;
    STATE.batchMode = false;
    STATE.batchSelectedIds = {};
  }
  ["today", "channels", "agents", "plugins", "vault", "memory", "profiles", "debug"].forEach(t => {
    const el = document.getElementById("tab-" + t);
    if (el) el.classList.toggle("hidden", t !== STATE.tab);
  });
  renderSidebar();
  if (STATE.tab === "today") loadTimeline();
  if (STATE.tab === "agents") loadAgents();
  if (STATE.tab === "plugins") loadPlugins();
  if (STATE.tab === "channels") {
    renderChannels();
    if (STATE.selectedChannel === "browser" && (!STATE.browserRecent || !STATE.browserRecent.length)) {
      loadBrowserRecent();
    }
    const selCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
    if (selCh && selCh.is_plugin) {
      autoSelectFirstPluginSession(selCh.source);
      loadConnectorFeeds(selCh.source);
    }
  }
  if (STATE.tab === "vault") loadVault();
  if (STATE.tab === "debug") setDebugSub(STATE.debugSub || "query");
}

function setDebugSub(sub) {
  STATE.debugSub = sub;
  document.querySelectorAll("#debugSubNav button").forEach(b => b.classList.toggle("on", b.dataset.dsub === sub));
  const qEl = document.getElementById("tab-query");
  const bEl = document.getElementById("tab-benchmarks");
  const fEl = document.getElementById("tab-debug-fidelity");
  if (qEl) qEl.classList.toggle("hidden", sub !== "query");
  if (bEl) bEl.classList.toggle("hidden", sub !== "benchmarks");
  if (fEl) fEl.classList.toggle("hidden", sub !== "memory");
  if (sub === "query") renderQuery();
  if (sub === "benchmarks") renderBenchmarks();
  if (sub === "memory" && fEl) {
    renderMemory();
    const memEl = document.getElementById("tab-memory");
    if (memEl) fEl.innerHTML = memEl.innerHTML;
  }
}

function setProjectScope(proj) {
  STATE.project = proj;
  reloadAll(false);
}

async function loadTimeline() {
  try {
    const params = new URLSearchParams({
      range: STATE.timelineRange || "today",
      kind: STATE.timelineKind || "all",
      limit: "80",
    });
    if (STATE.project) params.set("project", STATE.project);
    if (STATE.timelineIncludeDismissed) params.set("include_dismissed", "true");
    STATE.timeline = await fetch("/api/timeline/memory?" + params.toString()).then(r => r.json());
    renderToday();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

async function refreshTimelineAndOverview() {
  await loadTimeline();
  try {
    const qs = STATE.project ? ("?project=" + encodeURIComponent(STATE.project)) : "";
    const ov = await fetch("/api/debug/overview" + qs).then(r => r.json());
    STATE.overview = ov;
    renderMemory();
    renderSidebar();
  } catch (_) {}
}

async function reloadAll(announce) {
  const btn = document.getElementById("refreshBtn");
  if (btn) btn.classList.add("spin");
  const safeRender = (fn, fallbackId) => {
    try { fn(); } catch (err) {
      console.error(err);
      const box = fallbackId ? document.getElementById(fallbackId) : null;
      if (box) box.innerHTML = `<div class="list"><div class="empty"><strong>界面渲染异常</strong>${esc(String(err))}</div></div>`;
    }
  };
  safeRender(renderSidebar);
  if (!STATE.timeline) safeRender(renderToday, "tab-today");
  try {
    const qs = STATE.project ? ("?project=" + encodeURIComponent(STATE.project)) : "";
    const chUrl = announce ? "/api/channels/status?refresh=true" : "/api/channels/status";
    const pTl = loadTimeline();
    const pAg = fetch("/api/agents/status").then(r => r.json()).then(ag => {
      STATE.agents = ag;
      safeRender(renderAgents, "tab-agents");
      safeRender(renderSidebar);
    });
    const pPl = fetch("/api/plugins").then(r => r.json()).then(pl => {
      STATE.plugins = pl;
      safeRender(renderPlugins, "tab-plugins");
      safeRender(renderSidebar);
    });
    const pWf = fetch("/api/channels/chat/feeds?surface=all&limit=100").then(r => r.json()).then(wf => {
      STATE.wxFeeds = wf;
      if (STATE.tab === "channels") safeRender(renderChannels, "tab-channels");
    });
    const pCh = fetch(chUrl).then(r => r.json()).then(ch => {
      STATE.channels = ch;
      safeRender(renderSidebar);
      safeRender(renderChannels, "tab-channels");
      const selCh = (ch.channels || []).find(c => c.source === STATE.selectedChannel);
      if (STATE.tab === "channels" && selCh && selCh.is_plugin) autoSelectFirstPluginSession(selCh.source);
    });
    const pVt = fetch("/api/vault/status").then(r => r.json()).then(vt => {
      STATE.vault = vt;
      safeRender(renderVault, "tab-vault");
      safeRender(renderSidebar);
      if (vt && vt.unlocked) loadAutofillPreview();
    });
    const pBm = fetch("/api/debug/benchmarks").then(r => r.json()).then(bm => {
      STATE.benchmarks = bm;
      safeRender(renderBenchmarks, "tab-benchmarks");
    });
    const pOv = fetch("/api/debug/overview" + qs).then(r => r.json()).then(ov => {
      STATE.overview = ov;
      safeRender(renderMemory, "tab-memory");
      safeRender(renderProfiles, "tab-profiles");
      safeRender(renderQuery, "tab-query");
      safeRender(renderSidebar);
    });
    await Promise.allSettled([pTl, pAg, pPl, pWf, pCh, pVt, pBm, pOv]);
    if (announce) showToast("已刷新本地状态");
  } finally {
    if (btn) btn.classList.remove("spin");
  }
}

function renderScopeBar() {
  renderSidebar();
}

function renderSidebar() {
  const navEl = document.getElementById("sidebarNav");
  const footEl = document.getElementById("sidebarFoot");
  if (!navEl || !footEl) return;

  const chData = STATE.channels || {};
  const all = chData.channels || [];
  const browserDoc = (chData.doctors || {}).browser || {};
  const isReserved = c => c.category === "reserved" || c.category === "planned";

  const coreSources = all
    .filter(c => c.source !== "vault" && !c.is_plugin && !isReserved(c))
    .sort((a, b) => {
      const ia = CHANNEL_ORDER.indexOf(a.source);
      const ib = CHANNEL_ORDER.indexOf(b.source);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
  const pluginSources = all.filter(c => c.is_plugin);
  const moreSources = all.filter(c => c.source !== "vault" && !c.is_plugin && isReserved(c));

  const tlSum = (STATE.timeline || {}).summary || {};
  const todayBadge = tlSum.returned != null ? fmtNum(tlSum.returned) : "";
  const memBadge = (tlSum.decisions_active || 0) + (tlSum.memories_active || 0);
  const vaultCount = ((all.find(c => c.source === "vault") || {}).counts || {}).total || 0;
  const agConnected = (STATE.agents || {}).connected_count || 0;
  const agInstalled = (STATE.agents || {}).installed_count || 0;
  const agBadge = agConnected > 0 ? `${agConnected}/${agInstalled || agConnected}` : (agInstalled > 0 ? "未连" : "");
  const pluginCount = ((STATE.plugins || {}).plugins || []).length;

  const workItems = [
    {
      tab: "today", label: "今天", badge: todayBadge,
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`,
    },
    {
      tab: "agents", label: "接入 Agent", badge: agBadge,
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>`,
    },
    {
      tab: "plugins", label: "连接器", badge: pluginCount ? fmtNum(pluginCount) : "市场",
      ic: channelIconSvg("plug"),
    },
    {
      tab: "memory", label: "记忆与决策", badge: memBadge ? fmtNum(memBadge) : "",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a7 7 0 0 0-7 7c0 2.5 1.3 4.7 3.3 6L9 19h6l.7-4c2-1.3 3.3-3.5 3.3-6a7 7 0 0 0-7-7z"/><line x1="9" y1="22" x2="15" y2="22"/></svg>`,
    },
    {
      tab: "profiles", label: "项目档案", badge: "",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`,
    },
    {
      tab: "vault", label: "加密资料库", badge: vaultCount ? fmtNum(vaultCount) : "",
      ic: channelIconSvg("vault"),
    },
  ];

  const renderSourceNav = (c) => {
    const cnt = (c.counts || {}).total || 0;
    const isOn = STATE.tab === "channels" && STATE.selectedChannel === c.source;
    const isLive = (c.is_plugin && (c.daemon_status || {}).running)
      || (c.source === "browser" && (browserDoc.readable_profiles || 0) > 0)
      || (c.source === "window" && cnt > 0);
    const iconKey = c.is_plugin ? (c.icon || "plug") : c.source;
    return `<button class="sb-item ${isOn ? "on" : ""}" onclick="switchTab('channels', '${esc(c.source)}')">
      <span class="sb-ic">${channelIconSvg(iconKey)}</span>
      <span class="sb-name">${esc(channelDisplayName(c))}</span>
      ${isLive ? `<span class="sb-dot" title="实时运行中"></span>` : ""}
      <span class="sb-cnt">${cnt ? fmtNum(cnt) : (isReserved(c) ? "预留" : "—")}</span>
    </button>`;
  };

  navEl.innerHTML = `
    <div class="sb-sec">工作台</div>
    ${workItems.map(it => `
      <button class="sb-item ${STATE.tab === it.tab ? "on" : ""}" onclick="switchTab('${it.tab}')">
        <span class="sb-ic">${it.ic}</span>
        <span class="sb-name">${it.label}</span>
        ${it.badge ? `<span class="sb-cnt">${it.badge}</span>` : ""}
      </button>
    `).join("")}

    <div class="sb-sec">基础来源</div>
    ${coreSources.map(renderSourceNav).join("")}
    ${moreSources.length ? `
      <button class="sb-item" style="color:var(--muted);font-size:12px;" onclick="STATE.showPlannedChannels=!STATE.showPlannedChannels; renderSidebar();">
        <span class="sb-ic" style="font-size:11px;">${STATE.showPlannedChannels ? "▾" : "▸"}</span>
        <span class="sb-name">${STATE.showPlannedChannels ? "收起预留来源" : `更多预留（${moreSources.length}）`}</span>
      </button>
      ${STATE.showPlannedChannels ? moreSources.map(renderSourceNav).join("") : ""}
    ` : ""}

    <div class="sb-sec" style="display:flex;align-items:center;justify-content:space-between;">
      <span>社区连接器</span>
      <button onclick="switchTab('plugins'); STATE.pluginsSub='install'; renderPlugins();" style="font-size:11px;color:var(--muted);padding:0 4px;" title="安装或上传社区连接器">+ 添加</button>
    </div>
    ${pluginSources.length
      ? pluginSources.map(renderSourceNav).join("")
      : `<button class="sb-item" style="color:var(--muted);font-size:12px;" onclick="switchTab('plugins'); STATE.pluginsSub='install'; renderPlugins();">
           <span class="sb-ic">${channelIconSvg("plug")}</span>
           <span class="sb-name">安装社区连接器…</span>
         </button>`}
  `;

  const ov = STATE.overview || {};
  const projs = (ov.projects || []).filter(p => p.project && p.project !== "unassigned").slice(0, 12);
  const totalEvents = all.reduce((s, c) => s + ((c.counts || {}).total || 0), 0);

  footEl.innerHTML = `
    <select class="sb-scope-sel" onchange="setProjectScope(this.value)" title="全局项目视角过滤">
      <option value="" ${STATE.project === "" ? "selected" : ""}>全部项目视角</option>
      ${projs.map(p => `<option value="${esc(p.project)}" ${STATE.project === p.project ? "selected" : ""}>项目 · ${esc(p.project)}</option>`).join("")}
    </select>
    <div class="sb-foot-row">
      <span style="display:inline-flex;align-items:center;gap:6px;">
        <span class="dot ok"></span>
        <span class="mono">${fmtNum(totalEvents)}</span>
      </span>
      <button class="sb-debug-btn ${STATE.tab === "debug" ? "on" : ""}" onclick="switchTab('debug')" title="开发者检索调试与基准评测">
        <span>调试 ⚙</span>
      </button>
    </div>
  `;
}

// ==================== Default View: Today Memory Artifact Timeline ====================
const MEMORY_TYPE_CATALOG = [
  { key: "decision", label: "决策", tone: "indigo", color: "var(--accent)", desc: "带取代链与明确结论的拍板" },
  { key: "preference", label: "偏好", tone: "amber", color: "var(--amber)", desc: "个人习惯、审美与长期约束" },
  { key: "fact", label: "事实", tone: "sky", color: "var(--sky)", desc: "项目、环境与稳定背景知识" },
  { key: "commitment", label: "承诺", tone: "rose", color: "var(--rose)", desc: "约定、待办与带期限的事项" },
  { key: "workflow", label: "工作流", tone: "violet", color: "var(--violet)", desc: "常用步骤、SOP 与操作惯例" },
  { key: "person", label: "人物", tone: "teal", color: "var(--teal)", desc: "联系人、角色与协作关系" },
  { key: "episode_note", label: "情景要点", tone: "emerald", color: "var(--green)", desc: "单次讨论或调研的浓缩要点" },
  { key: "manual", label: "手动备忘", tone: "slate", color: "var(--ctl-fg)", desc: "手工写下的硬规则或备忘" },
];

function safeDomId(id) {
  return String(id || "").replace(/[^a-zA-Z0-9_-]/g, "_");
}

function findTimelineItem(id) {
  const list = (STATE.timeline && STATE.timeline.items) || [];
  return list.find(x => x.id === id) || null;
}

function setTimelineRange(r) {
  STATE.timelineRange = r;
  loadTimeline();
}

function setTimelineKind(k) {
  STATE.timelineKind = k;
  loadTimeline();
}

function setTimelinePrivacy(p) {
  STATE.timelinePrivacy = p;
  renderToday();
}

function toggleTimelineIncludeDismissed() {
  STATE.timelineIncludeDismissed = !STATE.timelineIncludeDismissed;
  loadTimeline();
}

function toggleTimelineCard(id) {
  STATE.expandedTimelineIds[id] = !STATE.expandedTimelineIds[id];
  renderToday();
}

function toggleCardPanel(id, panel) {
  if (STATE.timelineCardPanel[id] === panel) {
    delete STATE.timelineCardPanel[id];
  } else {
    STATE.timelineCardPanel[id] = panel;
    if (panel === "feedback" && !STATE.timelineFeedbackChoice[id]) {
      const it = findTimelineItem(id);
      STATE.timelineFeedbackChoice[id] = (it && it.artifact_type === "episode") ? "annotated" : "over_extrapolated";
    }
  }
  renderToday();
}

function selectFeedbackChoice(id, verdict) {
  STATE.timelineFeedbackChoice[id] = verdict;
  renderToday();
}

async function submitTimelineFeedback(id, artifactType, verdict, noteOverride, openEditAfter) {
  const domKey = safeDomId(id);
  const noteEl = document.getElementById("tl_fb_note_" + domKey);
  const note = noteOverride !== undefined ? noteOverride : (noteEl ? noteEl.value.trim() : "");
  try {
    const res = await fetch("/api/timeline/memory/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        artifact_type: artifactType,
        target_id: id,
        verdict,
        note,
        apply_action: true,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "反馈提交失败");
    if (openEditAfter && (artifactType === "memory" || artifactType === "decision")) {
      STATE.timelineCardPanel[id] = "edit";
    } else {
      delete STATE.timelineCardPanel[id];
    }
    const toastMap = {
      accurate: "已确认准确 · 已升级为本人核验",
      over_extrapolated: openEditAfter ? "已记录反馈 · 请直接修订内容" : "已标为不准确 · 暂停向 Agent 注入",
      stale: "已标为过时 · 已退出 Agent 生效范围",
      noise: "已标为噪点并从时间流隐藏（可在隐藏项恢复）",
      wrong_scope: openEditAfter ? "已记录反馈 · 请调整类型或生效范围" : "已记录范围/归类反馈",
      must_capture: "已标记为重点必留",
      safe_to_skip: "已跳过该片段（可在隐藏项恢复）",
      annotated: "已保存人工批注",
    };
    showToast(toastMap[verdict] || "已保存反馈");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("提交失败：" + String(err.message || err));
  }
}

async function quickTogglePrivacy(id, artifactType, currentTier) {
  const nextTier = currentTier === "shareable" ? "local_only" : "shareable";
  try {
    const res = await fetch("/api/timeline/memory/annotate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        artifact_type: artifactType,
        target_id: id,
        privacy_tier: nextTier,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "切换失败");
    showToast(nextTier === "shareable" ? "已放行给 Agent 生效" : "已切为仅本机私密");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("切换边界失败：" + String(err.message || err));
  }
}

async function saveCardAnnotation(id, artifactType) {
  const k = safeDomId(id);
  const val = (prefix) => {
    const node = document.getElementById(prefix + k);
    return node ? node.value : undefined;
  };
  const title = (val("tl_ed_title_") || "").trim();
  const body = (val("tl_ed_body_") || "").trim();
  const scope = val("tl_ed_scope_");
  const project = (val("tl_ed_proj_") || "").trim();
  const privacy_tier = val("tl_ed_priv_");
  const note = (val("tl_ed_note_") || "").trim();

  const payload = {
    artifact_type: artifactType,
    target_id: id,
    title: title || undefined,
    body: body || undefined,
    scope: scope || undefined,
    project: scope === "global" ? "" : project,
    privacy_tier: privacy_tier || undefined,
    trust_level: "user_direct",
    needs_review: false,
    note: note || undefined,
  };
  if (artifactType === "memory") {
    payload.kind = val("tl_ed_kind_") || undefined;
    const expRaw = val("tl_ed_exp_");
    if (expRaw !== undefined && expRaw !== "") {
      payload.expires_in_days = Number(expRaw);
    }
    const tagsRaw = val("tl_ed_tags_") || "";
    payload.tags = tagsRaw.split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  }

  try {
    const res = await fetch("/api/timeline/memory/annotate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    delete STATE.timelineCardPanel[id];
    showToast(data.superseded_from ? "已保存新版决策并保留取代链" : "已保存标注并同步至 Agent 记忆");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("保存失败：" + String(err.message || err));
  }
}

async function promoteEpisodeSubmit(epId) {
  const k = safeDomId(epId);
  const val = (prefix) => {
    const node = document.getElementById(prefix + k);
    return node ? node.value : "";
  };
  const title = val("tl_pr_title_").trim();
  const body = val("tl_pr_body_").trim();
  const target_type = val("tl_pr_kind_") || "fact";
  const scope = val("tl_pr_scope_") || "global";
  const project = val("tl_pr_proj_").trim();
  const privacy_tier = val("tl_pr_priv_") || "shareable";
  const expRaw = val("tl_pr_exp_");
  const tags = val("tl_pr_tags_").split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  if (!title || !body) {
    showToast("请填写记忆标题与内容");
    return;
  }
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type,
        title,
        body,
        scope,
        project: scope === "global" ? null : (project || null),
        privacy_tier,
        expires_in_days: expRaw ? Number(expRaw) : null,
        tags,
        source_episode_id: epId,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "沉淀失败");
    delete STATE.timelineCardPanel[epId];
    showToast("已沉淀为长期记忆并自动关联原始证据");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("沉淀失败：" + String(err.message || err));
  }
}

async function createQuickMemory() {
  const val = (id) => {
    const n = document.getElementById(id);
    return n ? n.value : "";
  };
  const title = val("qm_title").trim();
  const body = val("qm_body").trim();
  const target_type = STATE.quickMemoryType || "preference";
  const scope = val("qm_scope") || "global";
  const project = val("qm_proj").trim();
  const privacy_tier = val("qm_priv") || "shareable";
  const expRaw = val("qm_exp");
  const tags = val("qm_tags").split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  if (!title || !body) {
    showToast("请填写记忆标题与内容");
    return;
  }
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type,
        title,
        body,
        scope,
        project: scope === "global" ? null : (project || null),
        privacy_tier,
        expires_in_days: expRaw ? Number(expRaw) : null,
        tags,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    STATE.showQuickMemoryForm = false;
    showToast("已写入时间流并同步至本地记忆库");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("写入失败：" + String(err.message || err));
  }
}

async function restoreTimelineItem(id, artifactType) {
  try {
    const res = await fetch("/api/timeline/memory/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ artifact_type: artifactType, target_id: id }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "恢复失败");
    showToast("已恢复生效");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("恢复失败：" + String(err.message || err));
  }
}

function renderToday() {
  const el = document.getElementById("tab-today");
  if (!el) return;
  const data = STATE.timeline;
  if (!data) {
    el.innerHTML = `<div class="list"><div class="empty">正在加载今日 Memory 时间流…</div></div>`;
    return;
  }

  const sum = data.summary || {};
  const kindCounts = sum.kind_counts || {};
  const fbSum = sum.feedback || {};
  const projects = sum.available_projects || [];
  const rawItems = data.items || [];
  const items = rawItems.filter(it => {
    const tier = (it.effective_scope || {}).privacy_tier || "local_only";
    if (STATE.timelinePrivacy === "shareable") return tier === "shareable" || tier === "redacted";
    if (STATE.timelinePrivacy === "local_only") return tier === "local_only";
    return true;
  });

  const projDatalist = `<datalist id="tlProjectsList">${projects.map(p => `<option value="${esc(p)}"></option>`).join("")}</datalist>`;

  const renderInlinePanel = (it) => {
    const panel = STATE.timelineCardPanel[it.id];
    if (!panel) return "";
    const sc = it.effective_scope || {};
    const k = safeDomId(it.id);

    if (panel === "feedback") {
      const isEp = it.artifact_type === "episode";
      const choices = isEp
        ? [
            { v: "annotated", label: "✎ 仅添加批注", cls: "" },
            { v: "must_capture", label: "★ 重点必留", cls: "" },
            { v: "safe_to_skip", label: "跳过忽略", cls: "warn" },
            { v: "noise", label: "无用噪点", cls: "bad" },
          ]
        : [
            { v: "over_extrapolated", label: "不准确 / 过度推断", cls: "warn" },
            { v: "stale", label: "已过时（撤回）", cls: "warn" },
            { v: "noise", label: "无用噪点（隐藏）", cls: "bad" },
            { v: "wrong_scope", label: "类型 / 范围不对", cls: "warn" },
            { v: "annotated", label: "✎ 仅写批注", cls: "" },
          ];
      const chosen = STATE.timelineFeedbackChoice[it.id] || choices[0].v;
      const canJumpEdit = !isEp && (chosen === "over_extrapolated" || chosen === "wrong_scope");
      return `
        <div class="mem-drawer" onclick="event.stopPropagation()">
          <div class="mem-drawer-title">
            <span>标注与反馈 · 将即时生效并反哺后续自动策展</span>
            <button class="act-btn" onclick="toggleCardPanel('${esc(it.id)}', 'feedback')">收起</button>
          </div>
          <div class="fb-chip-row">
            ${choices.map(c => `
              <button class="fb-chip ${c.cls} ${chosen === c.v ? "on" : ""}" onclick="selectFeedbackChoice('${esc(it.id)}', '${c.v}')">${c.label}</button>
            `).join("")}
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <input id="tl_fb_note_${k}" type="text" style="flex:1;min-width:200px;height:32px;padding:0 10px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:12.5px var(--font);" placeholder="补充一句原因或批注（可选，例如：只是随口讨论不算承诺）…" value="${esc((it.feedback && it.feedback.note) || "")}" />
            ${canJumpEdit ? `<button class="pill sm outline" onclick="submitTimelineFeedback('${esc(it.id)}', '${esc(it.artifact_type)}', '${chosen}', undefined, true)">提交并直接修订</button>` : ""}
            <button class="pill sm solid" onclick="submitTimelineFeedback('${esc(it.id)}', '${esc(it.artifact_type)}', '${chosen}', undefined, false)">提交反馈</button>
          </div>
        </div>
      `;
    }

    if (panel === "edit") {
      const isMem = it.artifact_type === "memory";
      const curScope = sc.scope_type === "ephemeral" ? "ephemeral" : (sc.scope_type === "global" ? "global" : "project");
      const curExpDays = sc.expires_at ? Math.max(1, Math.round((Number(sc.expires_at) - Date.now()) / 86400000)) : 0;
      const expOpt = curExpDays === 0 ? "0" : (curExpDays <= 10 ? "7" : (curExpDays <= 45 ? "30" : "90"));
      return `
        <div class="mem-drawer" onclick="event.stopPropagation()">
          <div class="mem-drawer-title">
            <span>${isMem ? "修订记忆内容、类型与生效范围" : "修订决策（修改结论将自动保留历史取代链）"}</span>
            <button class="act-btn" onclick="toggleCardPanel('${esc(it.id)}', 'edit')">取消</button>
          </div>
          <div class="edit-grid">
            <div class="edit-field full">
              <label>${isMem ? "标题" : "决策主题"}</label>
              <input id="tl_ed_title_${k}" type="text" value="${esc(it.title)}" />
            </div>
            <div class="edit-field full">
              <label>${isMem ? "记忆正文" : "决策结论"}</label>
              <textarea id="tl_ed_body_${k}">${esc(it.body)}</textarea>
            </div>
            ${isMem ? `
              <div class="edit-field">
                <label>记忆类型</label>
                <select id="tl_ed_kind_${k}">
                  ${MEMORY_TYPE_CATALOG.filter(x => x.key !== "decision").map(t => `<option value="${t.key}" ${it.memory_kind === t.key ? "selected" : ""}>${t.label} — ${t.desc}</option>`).join("")}
                </select>
              </div>
              <div class="edit-field">
                <label>有效期</label>
                <select id="tl_ed_exp_${k}">
                  <option value="0" ${expOpt === "0" ? "selected" : ""}>长期有效（不过期）</option>
                  <option value="7" ${expOpt === "7" ? "selected" : ""}>短期 · 7 天后失效</option>
                  <option value="30" ${expOpt === "30" ? "selected" : ""}>中期 · 30 天后失效</option>
                  <option value="90" ${expOpt === "90" ? "selected" : ""}>季度 · 90 天后失效</option>
                </select>
              </div>
            ` : ""}
            <div class="edit-field">
              <label>生效范围</label>
              <select id="tl_ed_scope_${k}">
                <option value="global" ${curScope === "global" ? "selected" : ""}>全局生效（跨所有项目）</option>
                <option value="project" ${curScope === "project" ? "selected" : ""}>仅指定项目生效</option>
                ${isMem ? `<option value="ephemeral" ${curScope === "ephemeral" ? "selected" : ""}>短期生效（到期自动退出）</option>` : ""}
              </select>
            </div>
            <div class="edit-field">
              <label>归属项目（选指定项目时填写）</label>
              <input id="tl_ed_proj_${k}" list="tlProjectsList" type="text" value="${esc(sc.project || "")}" placeholder="如 context-hub / 留空则全局" />
            </div>
            <div class="edit-field">
              <label>Agent 可见边界</label>
              <select id="tl_ed_priv_${k}">
                <option value="shareable" ${sc.privacy_tier === "shareable" ? "selected" : ""}>已对 Agent 生效（放行）</option>
                <option value="redacted" ${sc.privacy_tier === "redacted" ? "selected" : ""}>脱敏引用</option>
                <option value="local_only" ${sc.privacy_tier === "local_only" ? "selected" : ""}>仅本机私密（绝不外泄）</option>
              </select>
            </div>
            ${isMem ? `
              <div class="edit-field">
                <label>自定义标签（逗号或空格分隔）</label>
                <input id="tl_ed_tags_${k}" type="text" value="${esc((it.tags || []).join(", "))}" placeholder="如 审美, UI规则, 高优" />
              </div>
            ` : ""}
            <div class="edit-field full">
              <label>本次修订批注（可选，会记入你的反馈账本）</label>
              <input id="tl_ed_note_${k}" type="text" placeholder="记录为什么修改，帮助后续自动策展更准…" value="" />
            </div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button class="pill sm outline" onclick="toggleCardPanel('${esc(it.id)}', 'edit')">取消</button>
            <button class="pill sm solid" onclick="saveCardAnnotation('${esc(it.id)}', '${esc(it.artifact_type)}')">保存并立即生效</button>
          </div>
        </div>
      `;
    }

    if (panel === "promote") {
      return `
        <div class="mem-drawer" onclick="event.stopPropagation()">
          <div class="mem-drawer-title">
            <span>✦ 将该情景片段沉淀为正式记忆（自动挂接 ${fmtNum(it.evidence_count || 0)} 条原始证据）</span>
            <button class="act-btn" onclick="toggleCardPanel('${esc(it.id)}', 'promote')">取消</button>
          </div>
          <div class="edit-grid">
            <div class="edit-field full">
              <label>沉淀为哪种记忆类型？</label>
              <select id="tl_pr_kind_${k}">
                ${MEMORY_TYPE_CATALOG.map(t => `<option value="${t.key}" ${t.key === "fact" ? "selected" : ""}>${t.label} — ${t.desc}</option>`).join("")}
              </select>
            </div>
            <div class="edit-field full">
              <label>记忆标题</label>
              <input id="tl_pr_title_${k}" type="text" value="${esc(it.title)}" />
            </div>
            <div class="edit-field full">
              <label>提炼后的记忆内容</label>
              <textarea id="tl_pr_body_${k}">${esc(it.body)}</textarea>
            </div>
            <div class="edit-field">
              <label>生效范围</label>
              <select id="tl_pr_scope_${k}">
                <option value="global" ${!sc.project ? "selected" : ""}>全局生效</option>
                <option value="project" ${sc.project ? "selected" : ""}>仅指定项目</option>
                <option value="ephemeral">短期生效（7天）</option>
              </select>
            </div>
            <div class="edit-field">
              <label>归属项目（可选）</label>
              <input id="tl_pr_proj_${k}" list="tlProjectsList" type="text" value="${esc(sc.project || "")}" placeholder="如 workspace-name" />
            </div>
            <div class="edit-field">
              <label>Agent 可见边界</label>
              <select id="tl_pr_priv_${k}">
                <option value="shareable" selected>已对 Agent 生效（放行）</option>
                <option value="local_only">仅本机私密</option>
              </select>
            </div>
            <div class="edit-field">
              <label>标签 / 有效期（天，留空长期）</label>
              <div style="display:flex;gap:6px;">
                <input id="tl_pr_tags_${k}" type="text" style="flex:1;" placeholder="标签（逗号分隔）" />
                <input id="tl_pr_exp_${k}" type="number" min="0" max="3650" style="width:76px;" placeholder="天数" />
              </div>
            </div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button class="pill sm outline" onclick="toggleCardPanel('${esc(it.id)}', 'promote')">取消</button>
            <button class="pill sm solid" onclick="promoteEpisodeSubmit('${esc(it.id)}')">确认沉淀为记忆</button>
          </div>
        </div>
      `;
    }
    return "";
  };

  const renderCard = (it) => {
    const sc = it.effective_scope || {};
    const srcs = it.sources || [];
    const fb = it.feedback || null;
    const expanded = Boolean(STATE.expandedTimelineIds[it.id]);
    const activePanel = STATE.timelineCardPanel[it.id] || "";
    const tone = it.kind_tone || "slate";
    const isDraft = it.artifact_type === "episode" && sc.status !== "curated";
    const isDismissed = Boolean(it.dismissed);

    const privCls = sc.privacy_tier === "shareable" ? "ok" : (sc.privacy_tier === "redacted" ? "accent" : "amber");
    const statusCls = sc.status === "active" || sc.status === "curated" ? "ok" : (sc.status === "pending_curation" ? "" : (isDismissed ? "red" : "amber"));
    const isVerified = sc.trust_level === "user_direct" || sc.trust_level === "verified";
    const isAccurate = Boolean(fb && fb.verdict === "accurate");

    const timeLabel = it.t_end_ms && it.t_ms && Math.abs(it.t_end_ms - it.t_ms) > 120000
      ? `${fmtTimeShort(it.t_ms)} – ${fmtTimeShort(it.t_end_ms)}`
      : fmtTimeShort(it.t_end_ms || it.t_ms);

    const srcPills = srcs.length
      ? srcs.map(s => `<span class="src-pill"><span>${esc(s.label)}</span><span class="mono" style="color:var(--muted);">${fmtNum(s.count)}</span></span>`).join("")
      : `<span class="src-pill" style="color:var(--muted);">人工录入 / 直接沉淀</span>`;

    let fbBanner = "";
    if (fb && (fb.note || fb.verdict !== "accurate")) {
      const fbCls = fb.verdict === "accurate" || fb.verdict === "must_capture"
        ? "ok"
        : (fb.verdict === "noise" ? "bad" : (fb.verdict === "annotated" ? "" : "warn"));
      fbBanner = `
        <div class="mem-fb-note ${fbCls}">
          <strong>${esc(fb.verdict_label || fb.verdict)}</strong>
          ${fb.note ? `<span>· ${esc(fb.note)}</span>` : ""}
        </div>
      `;
    }

    const samplesHtml = expanded ? `
      <div class="mem-ev-drawer" onclick="event.stopPropagation()">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span style="font-size:11.5px;font-weight:600;color:var(--muted);">支撑来源证据（共 ${fmtNum(it.evidence_count || 0)} 条原始记录）</span>
          <div style="display:flex;gap:6px;">
            ${srcs.slice(0, 2).map(s => `<button class="pill sm outline" onclick="event.stopPropagation(); switchTab('channels', '${esc(s.source)}')">前往${esc(s.label)} →</button>`).join("")}
          </div>
        </div>
        ${srcs.flatMap(s => (s.samples || []).map(sp => `
          <div class="ev-sample">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:2px;">
              <span style="font-weight:600;">${esc(s.label)} · ${esc(sp.title)}</span>
              <span class="mono" style="font-size:11px;color:var(--muted);">${esc(fmtTimeShort(sp.t_start))}</span>
            </div>
            ${sp.snippet ? `<div style="color:var(--fg-2);">${esc(sp.snippet)}</div>` : ""}
          </div>
        `)).slice(0, 6).join("") || `<div style="font-size:12px;color:var(--muted);">暂无关联原始摘录</div>`}
      </div>` : "";

    const actionBar = isDismissed
      ? `
        <div class="mem-act-bar" onclick="event.stopPropagation()">
          <div class="mem-act-left">
            <span class="scope-tag red">${esc(it.dismiss_reason || "已隐藏")}</span>
            <button class="act-btn ok" onclick="restoreTimelineItem('${esc(it.id)}', '${esc(it.artifact_type)}')">↺ 恢复生效</button>
          </div>
          <div class="mem-act-right">
            <button class="act-btn" onclick="toggleTimelineCard('${esc(it.id)}')">${expanded ? "收起证据" : `证据 (${fmtNum(it.evidence_count || 0)})`}</button>
          </div>
        </div>
      `
      : (it.artifact_type === "episode"
        ? `
          <div class="mem-act-bar" onclick="event.stopPropagation()">
            <div class="mem-act-left">
              <button class="act-btn accent ${activePanel === "promote" ? "on" : ""}" onclick="toggleCardPanel('${esc(it.id)}', 'promote')">✦ 沉淀为记忆</button>
              <button class="act-btn ${fb && fb.verdict === "must_capture" ? "ok" : ""}" onclick="submitTimelineFeedback('${esc(it.id)}', 'episode', 'must_capture', '')">★ 必留</button>
              <button class="act-btn ${activePanel === "feedback" ? "on" : ""}" onclick="toggleCardPanel('${esc(it.id)}', 'feedback')">✎ 批注</button>
              <button class="act-btn danger" onclick="submitTimelineFeedback('${esc(it.id)}', 'episode', 'safe_to_skip', '')">跳过</button>
            </div>
            <div class="mem-act-right">
              <button class="act-btn" onclick="toggleTimelineCard('${esc(it.id)}')">${expanded ? "收起证据 ▴" : `证据 (${fmtNum(it.evidence_count || 0)}) ▾`}</button>
            </div>
          </div>
        `
        : `
          <div class="mem-act-bar" onclick="event.stopPropagation()">
            <div class="mem-act-left">
              <button class="act-btn ${isAccurate ? "ok" : ""}" onclick="submitTimelineFeedback('${esc(it.id)}', '${esc(it.artifact_type)}', 'accurate', '')" title="确认该记忆准确，并升级为本人核验">✓ ${isAccurate ? "已确认" : "准确"}</button>
              <button class="act-btn ${activePanel === "edit" ? "on" : ""}" onclick="toggleCardPanel('${esc(it.id)}', 'edit')" title="行内修改正文、切换记忆类型、调整生效范围与标签">✎ 标注</button>
              <button class="act-btn danger ${activePanel === "feedback" ? "on" : ""}" onclick="toggleCardPanel('${esc(it.id)}', 'feedback')" title="标记不准确、过时、噪点或填写批注">👎 反馈</button>
            </div>
            <div class="mem-act-right">
              <button class="act-btn" onclick="quickTogglePrivacy('${esc(it.id)}', '${esc(it.artifact_type)}', '${esc(sc.privacy_tier || "local_only")}')" title="一键切换 Agent 可见性">
                ${sc.privacy_tier === "shareable" ? "🔒 设为私密" : "✓ 放行给 Agent"}
              </button>
              <button class="act-btn" onclick="toggleTimelineCard('${esc(it.id)}')">${expanded ? "收起证据 ▴" : `证据 (${fmtNum(it.evidence_count || 0)}) ▾`}</button>
            </div>
          </div>
        `);

    return `
      <div class="tl-node">
        <span class="tl-pin ${tone}"></span>
        <article class="mem-card ${isDraft ? "is-draft" : ""} ${isDismissed ? "is-dismissed" : ""}">
          <div class="mem-card-main" onclick="toggleTimelineCard('${esc(it.id)}')">
            <div class="mem-card-top">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span class="kind-pill ${tone}">${esc(it.kind_label)}</span>
                ${isVerified ? `<span class="chip ok">✓ 本人核验</span>` : ""}
                ${it.needs_review ? `<span class="chip amber">⚠ 待复核 · 已暂停注入</span>` : ""}
                ${sc.trust_level === "untrusted_external" ? `<span class="chip">外部来源</span>` : ""}
                ${it.superseded_by ? `<span class="chip">已被新版取代</span>` : ""}
              </div>
              <div style="display:flex;align-items:center;gap:8px;">
                <span class="mono" style="font-size:11.5px;color:var(--muted);">${esc(timeLabel)}</span>
                <span style="font-size:11px;color:var(--faint);">${expanded ? "▴" : "▾"}</span>
              </div>
            </div>
            <div class="mem-card-title">${esc(it.title)}</div>
            ${it.body ? `<div class="mem-card-body ${expanded ? "" : "clamp"}">${esc(it.body)}</div>` : ""}
            ${(it.tags || []).length ? `<div class="mem-tags">${it.tags.map(t => `<span class="mem-tag">#${esc(t)}</span>`).join("")}</div>` : ""}
            ${fbBanner}
          </div>

          <div class="mem-meta-grid">
            <div class="mem-meta-row">
              <span class="mem-meta-lbl">来源</span>
              ${srcPills}
              ${it.evidence_count ? `<span style="font-size:11px;color:var(--muted);margin-left:auto;">共 ${fmtNum(it.evidence_count)} 条证据</span>` : ""}
            </div>
            <div class="mem-meta-row">
              <span class="mem-meta-lbl">生效范围</span>
              <span class="scope-tag">${esc(sc.scope_label || "全工作区")}</span>
              <span class="scope-tag ${privCls} ${it.artifact_type !== "episode" ? "clickable" : ""}" ${it.artifact_type !== "episode" ? `onclick="event.stopPropagation(); quickTogglePrivacy('${esc(it.id)}', '${esc(it.artifact_type)}', '${esc(sc.privacy_tier || "local_only")}')" title="点击一键切换可见边界"` : ""}>
                <span class="dot ${privCls === "ok" ? "ok" : (privCls === "accent" ? "accent" : "amber")}"></span>${esc(sc.privacy_label || "仅本机私密")}
              </span>
              <span class="scope-tag ${statusCls}">${esc(sc.status_label || "生效中")}</span>
            </div>
          </div>
          ${actionBar}
          ${renderInlinePanel(it)}
          ${samplesHtml}
        </article>
      </div>
    `;
  };

  // Group cleanly: Distilled Active Decisions & Memories + Chronological Pending Episodes + Dismissed (if revealed)
  const activeItems = items.filter(x => !x.dismissed);
  const dismissedItems = items.filter(x => x.dismissed);
  const distilled = activeItems.filter(x => x.artifact_type === "decision" || x.artifact_type === "memory" || (x.effective_scope || {}).status === "curated");
  const recentEps = activeItems.filter(x => x.artifact_type === "episode" && (x.effective_scope || {}).status !== "curated");

  const rangeLbl = STATE.timelineRange === "today" ? "今天的时间流" : (STATE.timelineRange === "7d" ? "近 7 天记忆时间流" : "全部 Memory 产物");

  const typeFilters = [
    { key: "all", label: "全部", color: "var(--fg)", cnt: (sum.decisions_active || 0) + (sum.memories_active || 0) + (STATE.timelineRange === "today" ? (sum.episodes_today || 0) : (sum.episodes_curated || 0)) },
    ...MEMORY_TYPE_CATALOG.map(t => ({ key: t.key, label: t.label, color: t.color, cnt: kindCounts[t.key] || 0 })),
    { key: "pending", label: "待沉淀", color: "var(--faint)", cnt: kindCounts.episode_pending || 0 },
  ];

  const activeQmMeta = MEMORY_TYPE_CATALOG.find(x => x.key === STATE.quickMemoryType) || MEMORY_TYPE_CATALOG[1];
  const quickComposeHtml = STATE.showQuickMemoryForm ? `
    <div class="quick-compose">
      <div class="mem-drawer-title">
        <span>+ 记一条新记忆（即时写入本地记忆库并纳入时间流）</span>
        <button class="act-btn" onclick="STATE.showQuickMemoryForm=false; renderToday();">收起</button>
      </div>
      <div class="fb-chip-row">
        ${MEMORY_TYPE_CATALOG.map(t => `
          <button class="fb-chip ${STATE.quickMemoryType === t.key ? "on" : ""}" onclick="STATE.quickMemoryType='${t.key}'; renderToday();">
            <span style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${STATE.quickMemoryType === t.key ? "currentColor" : t.color};margin-right:4px;"></span>${t.label}
          </button>
        `).join("")}
      </div>
      <div style="font-size:11.5px;color:var(--muted);margin-top:-4px;">当前类型：<strong>${esc(activeQmMeta.label)}</strong> — ${esc(activeQmMeta.desc)}</div>
      <div class="edit-grid">
        <div class="edit-field full">
          <label>标题</label>
          <input id="qm_title" type="text" placeholder="用一句简洁的话概括这条记忆…" />
        </div>
        <div class="edit-field full">
          <label>详细内容</label>
          <textarea id="qm_body" placeholder="写明具体偏好、事实、承诺、工作流或决策结论…"></textarea>
        </div>
        <div class="edit-field">
          <label>生效范围</label>
          <select id="qm_scope">
            <option value="global">全局生效（所有 Agent 共享）</option>
            <option value="project">仅指定项目生效</option>
            <option value="ephemeral">短期生效（7 天后自动退出）</option>
          </select>
        </div>
        <div class="edit-field">
          <label>归属项目（选指定项目时填写）</label>
          <input id="qm_proj" list="tlProjectsList" type="text" value="${esc(STATE.project || "")}" placeholder="留空则全局" />
        </div>
        <div class="edit-field">
          <label>可见边界</label>
          <select id="qm_priv">
            <option value="shareable">已对 Agent 生效（放行）</option>
            <option value="local_only">仅本机私密</option>
          </select>
        </div>
        <div class="edit-field">
          <label>标签 & 有效期天数（选填）</label>
          <div style="display:flex;gap:6px;">
            <input id="qm_tags" type="text" style="flex:1;" placeholder="如 UI偏好, 协作" />
            <input id="qm_exp" type="number" min="0" max="3650" style="width:74px;" placeholder="天数" />
          </div>
        </div>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px;">
        <button class="pill sm outline" onclick="STATE.showQuickMemoryForm=false; renderToday();">取消</button>
        <button class="pill sm solid" onclick="createQuickMemory()">保存并生效</button>
      </div>
    </div>
  ` : "";

  const fbStatChip = (fbSum.total_annotated || 0) > 0
    ? `<button class="tl-fb-stat" onclick="switchTab('debug'); setDebugSub('memory');" title="查看完整忠实度裁决账本">
         <span>已标注 <strong>${fmtNum(fbSum.total_annotated)}</strong> 条</span>
         ${fbSum.accuracy_rate != null ? `<span>· 准确率 <strong>${pct(fbSum.accuracy_rate)}</strong></span>` : ""}
       </button>`
    : "";

  el.innerHTML = `
    ${projDatalist}
    <div class="tl-head">
      <div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="tl-date">${esc(fmtTodayDateBanner())}</span>
          ${fbStatChip}
        </div>
        <h1 class="tl-title">${rangeLbl}</h1>
        <div class="tl-sub">按记忆类型区分展示本地沉淀产物，支持直接在卡片上 <strong>确认 / 修订 / 切换类型与生效范围 / 反馈噪点</strong> 并即时同步给 Agent。</div>
      </div>
      <div class="tl-head-actions">
        <button class="pill sm solid" onclick="STATE.showQuickMemoryForm=!STATE.showQuickMemoryForm; renderToday();">+ 记一条记忆</button>
        <div class="sub-seg">
          <button class="${STATE.timelineRange === "today" ? "on" : ""}" onclick="setTimelineRange('today')">今天</button>
          <button class="${STATE.timelineRange === "7d" ? "on" : ""}" onclick="setTimelineRange('7d')">近 7 天</button>
          <button class="${STATE.timelineRange === "all" ? "on" : ""}" onclick="setTimelineRange('all')">全部</button>
        </div>
      </div>
    </div>

    ${quickComposeHtml}

    <div class="kind-ribbon">
      ${typeFilters.map(f => `
        <button class="kind-flt ${STATE.timelineKind === f.key ? "on" : ""}" onclick="setTimelineKind('${f.key}')">
          <span class="kdot" style="background:${f.color};"></span>
          <span>${f.label}</span>
          ${f.cnt ? `<span class="kcnt">${f.cnt}</span>` : ""}
        </button>
      `).join("")}
    </div>

    <div class="tl-filters">
      <div class="sub-seg">
        <button class="${STATE.timelinePrivacy === "all" ? "on" : ""}" onclick="setTimelinePrivacy('all')">全部边界</button>
        <button class="${STATE.timelinePrivacy === "shareable" ? "on" : ""}" onclick="setTimelinePrivacy('shareable')">已对 Agent 生效</button>
        <button class="${STATE.timelinePrivacy === "local_only" ? "on" : ""}" onclick="setTimelinePrivacy('local_only')">仅本机私密</button>
      </div>
      <button class="kind-flt ${STATE.timelineIncludeDismissed ? "on" : ""}" onclick="toggleTimelineIncludeDismissed()" title="显示或隐藏已撤回、已移除、已跳过的条目">
        <span>${STATE.timelineIncludeDismissed ? "✓ 正显示已撤回/跳过" : `显示已撤回/跳过${sum.dismissed_count ? ` (${sum.dismissed_count})` : ""}`}</span>
      </button>
    </div>

    ${items.length ? `
      <div class="tl-rail">
        ${distilled.length ? `<div class="tl-group-lbl">已沉淀生效的 Memory 产物（${distilled.length}）</div>${distilled.map(renderCard).join("")}` : ""}
        ${recentEps.length ? `<div class="tl-group-lbl">近期上下文情景片段 · 待沉淀（${recentEps.length}）</div>${recentEps.map(renderCard).join("")}` : ""}
        ${dismissedItems.length ? `<div class="tl-group-lbl">已撤回 / 已跳过（${dismissedItems.length}）</div>${dismissedItems.map(renderCard).join("")}` : ""}
      </div>
    ` : `
      <div class="list"><div class="empty"><strong>当前筛选条件下暂无该类型 Memory</strong>你可以点击右上角「+ 记一条记忆」或切换到其他类型 / 时间范围查看。</div></div>
    `}
  `;
}

// ==================== Connect Agents Studio (1-Click MCP Setup & Handshake Test) ====================
async function loadAgents() {
  try {
    STATE.agents = await fetch("/api/agents/status").then(r => r.json());
    renderAgents();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

async function installAgentClient(clientId, name) {
  try {
    const res = await fetch("/api/agents/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: clientId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "接入失败");
    await loadAgents();
    showToast(`已写入 ${name} 的 MCP 配置（原文件已自动备份）`);
  } catch (err) {
    showToast("接入失败：" + String(err.message || err));
  }
}

async function uninstallAgentClient(clientId, name) {
  try {
    const res = await fetch("/api/agents/uninstall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: clientId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "断开失败");
    await loadAgents();
    showToast(`已从 ${name} 移除 Raw Memory MCP`);
  } catch (err) {
    showToast("断开失败：" + String(err.message || err));
  }
}

async function runAgentHandshakeTest() {
  const inp = document.getElementById("agentPreviewQuery");
  if (inp) STATE.agentsPreviewQuery = inp.value;
  STATE.agentsTesting = true;
  renderAgents();
  try {
    const res = await fetch("/api/agents/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: STATE.agentsPreviewQuery || "",
        project: STATE.project || null,
        include_pack: true,
      }),
    });
    STATE.agentsTest = await res.json();
    if (STATE.agentsTest && STATE.agentsTest.ok) {
      showToast(`MCP 握手成功 · ${STATE.agentsTest.handshake.tool_count || 0} 个工具就绪`);
    } else {
      showToast("MCP 握手异常，请查看下方错误详情");
    }
  } catch (err) {
    showToast("测试失败：" + String(err.message || err));
  } finally {
    STATE.agentsTesting = false;
    renderAgents();
  }
}

async function copyAgentSnippet(kind) {
  const ag = STATE.agents || {};
  const text = kind === "toml"
    ? (ag.codex_toml || "")
    : (kind === "prompt" ? (ag.curator_prompt || "") : (ag.universal_json || ""));
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showToast(kind === "prompt" ? "已复制记忆策展提示词" : "已复制 MCP 配置到剪贴板");
  } catch (_) {
    showToast("浏览器限制剪贴板权限，请手动选中上方配置复制");
  }
}

function renderAgents() {
  const el = document.getElementById("tab-agents");
  if (!el) return;
  const ag = STATE.agents;
  if (!ag) {
    el.innerHTML = `<div class="list"><div class="empty">正在扫描本机 AI Agent 客户端与 MCP 状态…</div></div>`;
    return;
  }
  const vis = ag.visibility || {};
  const clients = ag.clients || [];
  const tools = ag.tools || [];
  const readTools = tools.filter(t => t.group === "read");
  const curateTools = tools.filter(t => t.group === "curate");
  const testRes = STATE.agentsTest;
  const hs = (testRes && testRes.handshake) || null;
  const pack = (testRes && testRes.pack_preview && testRes.pack_preview.pack) || null;

  const snippetTab = STATE.agentsSnippetTab || "json";
  const snippetText = snippetTab === "toml"
    ? (ag.codex_toml || "")
    : (snippetTab === "prompt" ? (ag.curator_prompt || "") : (ag.universal_json || ""));

  const testResultHtml = hs ? `
    <div style="margin-top:12px;display:flex;flex-direction:column;gap:10px;">
      <div class="mem-fb-note ${hs.ok ? "ok" : "bad"}" style="margin-top:0;">
        <strong>${hs.ok ? "✓ MCP 协议握手通过" : "✕ MCP 握手失败"}</strong>
        <span>· ${esc(hs.server_name || "Raw Memory")}</span>
        ${hs.ok ? `<span>· ${fmtNum(hs.tool_count || 0)} 个工具 · ${fmtNum(hs.resource_count || 0)} 个资源 · ${hs.latency_ms} ms</span>` : `<span>· ${esc(hs.error || "")}</span>`}
      </div>
      ${pack ? `
        <div style="border:1px solid var(--line);border-radius:10px;padding:11px 13px;background:var(--card-2);">
          <div style="font-size:12px;font-weight:650;margin-bottom:6px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <span>Agent 实时收到的上下文包（严格过滤 local_only）</span>
            <span class="mono" style="font-size:11px;color:var(--muted);">决策 ${(pack.active_decisions || []).length} · 记忆 ${(pack.memories || []).length} · 情景 ${(pack.episodes || []).length}</span>
          </div>
          ${(pack.active_decisions || []).slice(0, 3).map(d => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--line-2);">
              <span class="kind-pill indigo" style="margin-right:6px;">决策</span><strong>${esc(d.topic || "")}</strong>：${esc((d.statement || "").slice(0, 140))}
            </div>
          `).join("")}
          ${(pack.memories || []).slice(0, 4).map(m => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--line-2);">
              <span class="kind-pill amber" style="margin-right:6px;">${esc(m.kind || "记忆")}</span><strong>${esc(m.title || "")}</strong>：${esc((m.body || "").slice(0, 140))}
            </div>
          `).join("")}
          ${!(pack.active_decisions || []).length && !(pack.memories || []).length ? `<div style="font-size:12px;color:var(--muted);">当前时间窗口内暂无放行的活跃决策或记忆，可在「今天」时间流点击放行或录入。</div>` : ""}
        </div>
      ` : ""}
    </div>
  ` : "";

  el.innerHTML = `
    <div class="tl-head">
      <div>
        <div class="tl-date">Local MCP Server · 100% 本地 stdio 通信 · 严格遵守隐私边界</div>
        <h1 class="tl-title">接入 Agent</h1>
        <div class="tl-sub">一键把 Raw Memory 接到你常用的 AI 客户端。接入后 Agent 只能读取 <strong>已放行</strong> 的记忆与上下文，<code>local_only</code> 永远严格隔离在本机。</div>
      </div>
      <div class="tl-head-actions">
        <button class="pill sm solid" ${STATE.agentsTesting ? "disabled" : ""} onclick="runAgentHandshakeTest()">
          ${STATE.agentsTesting ? "正在握手测试…" : "⚡ 测试 MCP 握手"}
        </button>
      </div>
    </div>

    <div class="agent-stat-grid">
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--accent);">${fmtNum(vis.decisions_shareable || 0)}</div>
        <div class="agent-stat-lbl">对 Agent 生效的决策</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--green);">${fmtNum(vis.memories_shareable || 0)}</div>
        <div class="agent-stat-lbl">对 Agent 生效的记忆</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.raw_shareable || 0)}</div>
        <div class="agent-stat-lbl">已放行原始证据</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--amber);">${fmtNum(vis.raw_local_only || 0)}</div>
        <div class="agent-stat-lbl">🔒 严格隔离私密记录</div>
      </div>
    </div>

    <div class="tl-group-lbl" style="margin-left:0;">已探测到的本机 AI 客户端（已接入 ${ag.connected_count || 0} / ${ag.installed_count || 0}）</div>
    <div class="agent-grid">
      ${clients.map(c => {
        const stPill = c.connected
          ? (c.up_to_date ? `<span class="chip ok">✓ 已接入</span>` : `<span class="chip amber">需更新路径</span>`)
          : (c.installed ? `<span class="chip">已安装 · 未接入</span>` : `<span class="chip" style="opacity:.6;">未检测到</span>`);
        const btnHtml = c.connected
          ? `
            ${!c.up_to_date ? `<button class="pill sm primary" onclick="installAgentClient('${esc(c.id)}', '${esc(c.name)}')">更新配置</button>` : ""}
            <button class="pill sm danger" onclick="uninstallAgentClient('${esc(c.id)}', '${esc(c.name)}')">断开</button>
          `
          : `<button class="pill sm ${c.installed ? "primary" : "outline"}" onclick="installAgentClient('${esc(c.id)}', '${esc(c.name)}')">一键接入</button>`;
        return `
          <div class="agent-card ${c.connected ? "connected" : ""}">
            <div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                <div style="display:flex;align-items:center;gap:7px;">
                  <strong style="font-size:14px;">${esc(c.name)}</strong>
                  <span style="font-size:11px;color:var(--muted);">${esc(c.vendor)}</span>
                </div>
                ${stPill}
              </div>
              <div style="font-size:12px;color:var(--fg-2);margin-top:5px;">${esc(c.desc)}</div>
              <div class="mono" style="font-size:10.5px;color:var(--muted);margin-top:6px;word-break:break-all;">${esc(c.config_path)}</div>
              ${c.parse_error ? `<div style="font-size:11px;color:var(--red);margin-top:4px;">配置解析提示：${esc(c.parse_error)}</div>` : ""}
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:8px;border-top:1px solid var(--line-2);">
              <span style="font-size:11px;color:var(--muted);">${esc(c.restart_hint)}</span>
              <div style="display:flex;gap:6px;flex:none;">${btnHtml}</div>
            </div>
          </div>
        `;
      }).join("")}
    </div>

    <div class="list" style="margin-bottom:16px;">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
          <div>
            <div style="font-size:13.5px;font-weight:650;">测试 MCP 连接 & 预览 Agent 视角</div>
            <div style="font-size:11.5px;color:var(--muted);">真实拉起 <code>${esc(ag.command || "raw-memory")} mcp</code> 执行协议握手，并预览 Agent 实际拿到的上下文包</div>
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input id="agentPreviewQuery" type="text" style="flex:1;min-width:220px;" value="${esc(STATE.agentsPreviewQuery || "")}" placeholder="可选：输入模拟提问（如：最近 UI 做了什么决策？）或留空预览近期上下文…" onkeydown="if(event.key==='Enter') runAgentHandshakeTest()" />
          <button class="pill sm solid" ${STATE.agentsTesting ? "disabled" : ""} onclick="runAgentHandshakeTest()">${STATE.agentsTesting ? "测试中…" : "测试握手并预览"}</button>
        </div>
        ${testResultHtml}
      </div>
    </div>

    <div class="list" style="margin-bottom:16px;">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
          <div class="sub-seg">
            <button class="${snippetTab === "json" ? "on" : ""}" onclick="STATE.agentsSnippetTab='json'; renderAgents();">通用 MCP JSON</button>
            <button class="${snippetTab === "toml" ? "on" : ""}" onclick="STATE.agentsSnippetTab='toml'; renderAgents();">Codex TOML</button>
            <button class="${snippetTab === "prompt" ? "on" : ""}" onclick="STATE.agentsSnippetTab='prompt'; renderAgents();">自动策展 Prompt</button>
          </div>
          <button class="pill sm outline" onclick="copyAgentSnippet('${snippetTab}')">一键复制</button>
        </div>
        <pre class="code-pre">${esc(snippetText)}</pre>
      </div>
    </div>

    <div class="list">
      <div class="list-pad">
        <div style="font-size:13.5px;font-weight:650;margin-bottom:10px;">接入后开放给 Agent 的核心工具（共 ${tools.length} 项）</div>
        <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">读取与证据下钻（只读，强制隐私过滤）</div>
        <div class="tool-grid" style="margin-bottom:12px;">
          ${readTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--accent);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
        </div>
        <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">记忆沉淀与修订（Agent-as-Curator 闭环）</div>
        <div class="tool-grid">
          ${curateTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--green);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
        </div>
      </div>
    </div>
  `;
}

// ==================== Community Connector Plugins Studio (Install / Manage / Author & Upload) ====================
async function loadPlugins() {
  try {
    STATE.plugins = await fetch("/api/plugins").then(r => r.json());
    renderPlugins();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

async function uploadPluginPackage(input) {
  if (!input || !input.files || !input.files.length) return;
  const file = input.files[0];
  showToast(`正在校验并安装插件包 ${file.name}…`);
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ""));
      fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
    const content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    const res = await fetch("/api/plugins/install/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: file.name, content_b64 }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "安装失败");
    STATE.pluginsSub = "installed";
    await reloadAll(false);
    showToast(`已安装连接器「${(data.plugin || {}).name || file.name}」`);
  } catch (err) {
    showToast("插件安装失败：" + String(err.message || err));
  } finally {
    input.value = "";
  }
}

async function installPluginFromUrl(urlOverride) {
  const inp = document.getElementById("pluginInstallUrl");
  const url = (urlOverride !== undefined ? urlOverride : (inp ? inp.value : "")).trim();
  if (!url) { showToast("请输入 .rmplugin 链接、Git 仓库地址或本地插件目录"); return; }
  showToast("正在获取并校验社区连接器…");
  try {
    const res = await fetch("/api/plugins/install/url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "安装失败");
    if (inp) inp.value = "";
    STATE.pluginsSub = "installed";
    await reloadAll(false);
    showToast(`已安装连接器「${(data.plugin || {}).name || "插件"}」`);
  } catch (err) {
    showToast("安装失败：" + String(err.message || err));
  }
}

async function togglePluginEnabled(pluginId, enabled) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/enable`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (!res.ok) throw new Error("更新状态失败");
    await reloadAll(false);
    showToast(enabled ? "已启用该连接器" : "已停用该连接器");
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function uninstallPlugin(pluginId, name) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}`, { method: "DELETE" });
    if (!res.ok) throw new Error("卸载失败");
    if (STATE.tab === "channels") STATE.selectedChannel = "browser";
    await reloadAll(false);
    showToast(`已卸载连接器「${name || pluginId}」（历史本地数据已保留）`);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function togglePluginDaemon(pluginId, start) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/daemon/${start ? "start" : "stop"}`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "操作失败");
    await loadPlugins();
    await loadChannels();
    showToast(start ? `后台采集进程已启动（PID ${data.pid || "-"}）` : "后台采集进程已停止");
  } catch (err) {
    showToast("进程操作失败：" + String(err.message || err));
  }
}

async function runPluginAction(pluginId, actionId, label) {
  showToast(`正在执行：${label || actionId}…`);
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/action/${encodeURIComponent(actionId)}`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.stderr || data.detail || "执行失败");
    await reloadAll(false);
    showToast(`${label || actionId} 执行完成`);
  } catch (err) {
    showToast("执行失败：" + String(err.message || err));
  }
}

async function addPluginRegistry() {
  const url = (document.getElementById("pluginRegUrl")?.value || "").trim();
  const name = (document.getElementById("pluginRegName")?.value || "").trim();
  if (!url) { showToast("请输入社区插件源 registry.json 地址"); return; }
  try {
    const res = await fetch("/api/plugins/registries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, name }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "添加失败");
    if (data.catalog) STATE.pluginRegistryCatalogs[url] = data.catalog;
    await loadPlugins();
    showToast(`已订阅社区目录「${(data.registry || {}).name || url}」`);
  } catch (err) {
    showToast("订阅失败：" + String(err.message || err));
  }
}

async function fetchPluginRegistryCatalog(url) {
  try {
    const res = await fetch("/api/plugins/registries/catalog?url=" + encodeURIComponent(url));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "拉取失败");
    STATE.pluginRegistryCatalogs[url] = data;
    renderPlugins();
  } catch (err) {
    showToast("拉取目录失败：" + String(err.message || err));
  }
}

async function removePluginRegistry(url) {
  await fetch("/api/plugins/registries?url=" + encodeURIComponent(url), { method: "DELETE" });
  delete STATE.pluginRegistryCatalogs[url];
  await loadPlugins();
  showToast("已移除该社区目录源");
}

async function validatePluginDirUi() {
  const dir_path = (document.getElementById("plugAuthorDir")?.value || "").trim();
  if (!dir_path) { showToast("请输入本地插件目录路径"); return; }
  const res = await fetch("/api/plugins/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dir_path }),
  }).then(r => r.json());
  STATE.pluginValResult = res;
  renderPlugins();
  showToast(res.ok ? "manifest.json 校验通过" : "校验发现问题，请查看下方详情");
}

async function packPluginDirUi() {
  const dir_path = (document.getElementById("plugAuthorDir")?.value || "").trim();
  if (!dir_path) { showToast("请输入本地插件目录路径"); return; }
  try {
    const res = await fetch("/api/plugins/pack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dir_path }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "打包失败");
    STATE.pluginPackResult = data;
    renderPlugins();
    showToast(`打包成功：${data.package_name}`);
  } catch (err) {
    showToast("打包失败：" + String(err.message || err));
  }
}

async function scaffoldPluginDirUi() {
  const target_dir = (document.getElementById("scafDir")?.value || "").trim();
  const plugin_id = (document.getElementById("scafId")?.value || "").trim();
  const name = (document.getElementById("scafName")?.value || "").trim();
  const source_namespace = (document.getElementById("scafNs")?.value || "").trim();
  const author = (document.getElementById("scafAuthor")?.value || "Community Author").trim();
  if (!target_dir || !plugin_id || !name || !source_namespace) {
    showToast("请填全目标目录、插件 ID、名称和命名空间");
    return;
  }
  try {
    const res = await fetch("/api/plugins/scaffold", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_dir, plugin_id, name, source_namespace, author }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "生成失败");
    STATE.pluginScaffoldResult = data;
    const authorInp = document.getElementById("plugAuthorDir");
    if (authorInp) authorInp.value = data.plugin_dir;
    renderPlugins();
    showToast(`脚手架已生成到 ${data.plugin_dir}`);
  } catch (err) {
    showToast("生成失败：" + String(err.message || err));
  }
}

function renderPlugins() {
  const el = document.getElementById("tab-plugins");
  if (!el) return;
  const data = STATE.plugins;
  if (!data) {
    el.innerHTML = `<div class="list"><div class="empty">正在扫描本地连接器插件目录…</div></div>`;
    return;
  }
  const plugins = data.plugins || [];
  const regs = data.registries || [];
  const sub = STATE.pluginsSub || "installed";
  const ingestEp = data.ingest_endpoint || "http://127.0.0.1:8765/api/v2/events/batch";

  let bodyHtml = "";
  if (sub === "installed") {
    bodyHtml = plugins.length ? `
      <div class="agent-grid">
        ${plugins.map(pl => {
          const ds = pl.daemon_status || {};
          const enabled = Boolean(pl.enabled);
          const cnt = (pl.counts || {}).total || 0;
          return `
            <div class="agent-card ${enabled ? "connected" : ""}">
              <div>
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <div style="display:flex;align-items:center;gap:7px;">
                    <span class="sb-ic">${channelIconSvg(pl.icon || "plug")}</span>
                    <strong style="font-size:14px;">${esc(pl.name)}</strong>
                    <span class="chip mono">v${esc(pl.version)}</span>
                  </div>
                  <div style="display:flex;align-items:center;gap:6px;">
                    ${ds.configured ? `<span class="chip ${ds.running ? "ok" : ""}">${ds.running ? `运行中 · PID ${ds.pid}` : "进程已停"}</span>` : ""}
                    <button class="switch ${enabled ? "on" : ""}" role="switch" aria-checked="${enabled}" onclick="togglePluginEnabled('${esc(pl.id)}', ${!enabled})" title="启用或停用连接器"></button>
                  </div>
                </div>
                <div style="font-size:12px;color:var(--fg-2);margin-top:6px;">${esc(pl.description || "")}</div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:7px;">
                  <span class="scope-tag mono">${esc(pl.source_namespace)}</span>
                  <span class="scope-tag">${privacyLabel(pl.default_privacy)}</span>
                  <span class="scope-tag">已收录 ${fmtNum(cnt)} 条</span>
                  <span class="scope-tag">作者：${esc(pl.author || "Community")}</span>
                </div>
                ${pl.disclaimer ? `<div style="font-size:11px;color:var(--muted);margin-top:7px;line-height:1.45;">⚠ ${esc(pl.disclaimer)}</div>` : ""}
              </div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:9px;border-top:1px solid var(--line-2);flex-wrap:wrap;">
                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                  ${enabled ? `<button class="pill sm primary" onclick="switchTab('channels', '${esc(pl.source_namespace)}')">打开视图 →</button>` : ""}
                  ${ds.configured ? (ds.running
                    ? `<button class="pill sm outline" onclick="togglePluginDaemon('${esc(pl.id)}', false)">停止进程</button>`
                    : `<button class="pill sm outline" onclick="togglePluginDaemon('${esc(pl.id)}', true)">启动进程</button>`) : ""}
                </div>
                <button class="pill sm danger" onclick="uninstallPlugin('${esc(pl.id)}', '${esc(pl.name)}')">卸载</button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    ` : `
      <div class="list">
        <div class="empty">
          <strong>当前还没有安装任何社区连接器</strong>
          Raw Memory 主程序保持 100% 中立，不包含第三方聊天或社交平台的专用代码。你可以切到「安装插件」导入 <code>.rmplugin</code> 包、粘贴社区 Git 仓库地址，或订阅第三方社区插件市场。
          <div style="margin-top:12px;">
            <button class="pill sm solid" onclick="STATE.pluginsSub='install'; renderPlugins();">前往安装连接器 →</button>
          </div>
        </div>
      </div>
    `;
  } else if (sub === "install") {
    bodyHtml = `
      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:4px;">插件使用方法（3 步零侵入隔离）</div>
          <div style="font-size:12px;color:var(--fg-2);line-height:1.7;">
            <strong>① 安装</strong>：通过下方上传 <code>.rmplugin</code> 压缩包、填写 Git/下载链接，或订阅社区目录一键安装到 <code>${esc(data.plugins_dir || "")}</code>；<br/>
            <strong>② 启停与独立授权</strong>：如插件自带本地后台采集进程，由用户自行点「启动进程」并单独授权给该插件（主应用不绑定第三方平台权限）；<br/>
            <strong>③ 隐私放行</strong>：所有社区插件数据默认遵循其隐私边界（IM/社交默认 <code>local_only</code> 仅本机私密），放行后才进入 Agent 记忆。
          </div>
        </div>
      </div>

      <div class="agent-grid">
        <div class="agent-card">
          <div>
            <strong style="font-size:14px;">方式一：上传 .rmplugin / .zip 插件包</strong>
            <div style="font-size:12px;color:var(--muted);margin-top:4px;">适用于从社区 Release 下载的离线插件包，自动校验 <code>manifest.json</code> 与路径安全。</div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <input id="pluginZipUpload" type="file" accept=".rmplugin,.zip" style="display:none;" onchange="uploadPluginPackage(this)" />
            <button class="pill sm solid" onclick="document.getElementById('pluginZipUpload')?.click()">选择 .rmplugin / .zip 包并安装</button>
          </div>
        </div>

        <div class="agent-card">
          <div>
            <strong style="font-size:14px;">方式二：Git 仓库 / 下载链接 / 本地目录安装</strong>
            <div style="font-size:12px;color:var(--muted);margin-top:4px;">支持 <code>https://.../xxx.rmplugin</code>、社区 Git 仓库 URL，或本机开发目录路径。</div>
          </div>
          <div style="display:flex;gap:7px;">
            <input id="pluginInstallUrl" type="text" style="flex:1;" placeholder="https://github.com/... 或 /path/to/plugin" />
            <button class="pill sm primary" onclick="installPluginFromUrl()">安装</button>
          </div>
        </div>
      </div>

      <div class="list">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:4px;">方式三：订阅第三方社区插件目录（Magpie / Obsidian 模式）</div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:10px;">主产品不内置任何第三方平台源地址；你可以自由添加社区维护的 <code>registry.json</code> 清单地址，拉取后一键安装。</div>
          <div style="display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px;">
            <input id="pluginRegUrl" type="text" style="flex:2;min-width:220px;" placeholder="社区 registry.json URL 或本地文件路径" />
            <input id="pluginRegName" type="text" style="flex:1;min-width:130px;" placeholder="源名称（选填）" />
            <button class="pill sm primary" onclick="addPluginRegistry()">添加社区源</button>
          </div>
          ${regs.length ? regs.map(r => {
            const cat = STATE.pluginRegistryCatalogs[r.url];
            return `
              <div style="border:1px solid var(--line);border-radius:10px;padding:11px 13px;margin-top:8px;background:var(--card-2);">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <div>
                    <strong style="font-size:13px;">${esc(r.name || r.url)}</strong>
                    <div class="mono" style="font-size:11px;color:var(--muted);">${esc(r.url)}</div>
                  </div>
                  <div style="display:flex;gap:6px;">
                    <button class="pill sm outline" onclick="fetchPluginRegistryCatalog('${esc(r.url)}')">刷新目录</button>
                    <button class="pill sm danger" onclick="removePluginRegistry('${esc(r.url)}')">移除</button>
                  </div>
                </div>
                ${cat && (cat.plugins || []).length ? `
                  <div style="display:flex;flex-direction:column;gap:7px;margin-top:10px;">
                    ${cat.plugins.map(cp => `
                      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;background:var(--card);border:1px solid var(--line-2);">
                        <div>
                          <div style="font-size:12.5px;font-weight:600;">${esc(cp.name)} <span class="chip mono">v${esc(cp.version || "0.1.0")}</span> <span class="chip">${esc(cp.source_namespace || "")}</span></div>
                          <div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(cp.description || "")}</div>
                        </div>
                        <button class="pill sm primary" onclick="installPluginFromUrl('${esc(cp.download_url || cp.repository || "")}')">一键安装</button>
                      </div>
                    `).join("")}
                  </div>
                ` : ""}
              </div>
            `;
          }).join("") : `<div style="font-size:12px;color:var(--muted);">尚未订阅社区源。添加后即可在此浏览并一键安装社区连接器。</div>`}
        </div>
      </div>
    `;
  } else {
    const valRes = STATE.pluginValResult;
    const packRes = STATE.pluginPackResult;
    const scafRes = STATE.pluginScaffoldResult;
    const sampleBus = JSON.stringify({
      events: [{
        source: "im.my_connector",
        kind: "message",
        t_start: Date.now(),
        actor: "Alice",
        content: { title: "会话标题", text: "正文内容" },
        context: { session_id: "room_001", session_name: "项目群", is_group: true },
        provenance: { connector: "my-connector-id", source_id: "msg-001" },
        privacy: { tier: "local_only" }
      }]
    }, null, 2);

    bodyHtml = `
      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:6px;">插件上传与社区发布流程（4 步完成）</div>
          <div style="font-size:12px;color:var(--fg-2);line-height:1.75;">
            <strong>第 1 步 · 独立建仓开发</strong>：用下方「脚手架生成器」创建独立插件目录（含 <code>manifest.json</code> 与事件推送脚本），数据统一推送到本地开放总线 <code>POST ${esc(ingestEp)}</code>；<br/>
            <strong>第 2 步 · 校验并打包 <code>.rmplugin</code></strong>：点击下方「一键打包」，自动校验协议、产出 <code>&lt;id&gt;-v&lt;ver&gt;.rmplugin</code>、计算 <code>SHA-256</code> 并生成标准 <code>registry-entry.json</code>；<br/>
            <strong>第 3 步 · 上传 Release 托管</strong>：把插件源码推到你自己的独立 GitHub 仓库（写明社区免责声明），创建 Release 并上传打包好的 <code>.rmplugin</code> 文件；<br/>
            <strong>第 4 步 · 提交到社区目录（或直接分享）</strong>：把生成的 <code>registry-entry.json</code> 通过 PR 提交到任意社区目录仓库的 <code>registry.json</code>，其他用户在「安装插件」页订阅该目录或直接贴入 Release 链接即可一键安装。
          </div>
        </div>
      </div>

      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:8px;">工具一：校验 & 一键打包为可上传的 .rmplugin</div>
          <div style="display:flex;gap:7px;flex-wrap:wrap;">
            <input id="plugAuthorDir" type="text" style="flex:1;min-width:240px;" placeholder="/path/to/my-rawmemory-connector" value="${esc(scafRes ? scafRes.plugin_dir : "")}" />
            <button class="pill sm outline" onclick="validatePluginDirUi()">校验 manifest.json</button>
            <button class="pill sm solid" onclick="packPluginDirUi()">一键打包 .rmplugin</button>
          </div>
          ${valRes ? `
            <div class="mem-fb-note ${valRes.ok ? "ok" : "bad"}" style="margin-top:10px;">
              <strong>${valRes.ok ? "✓ 协议校验通过" : "✕ 协议校验失败"}</strong>
              ${(valRes.errors || []).length ? `<span>· ${esc(valRes.errors.join("；"))}</span>` : ""}
              ${(valRes.warnings || []).length ? `<span>· 提示：${esc(valRes.warnings.join("；"))}</span>` : ""}
            </div>
          ` : ""}
          ${packRes ? `
            <div style="margin-top:12px;display:flex;flex-direction:column;gap:8px;">
              <div class="mem-fb-note ok" style="margin-top:0;">
                <strong>✓ 已生成发布包：${esc(packRes.package_name)}</strong>
                <span>· ${fmtNum(packRes.bytes)} B · SHA-256: <code class="mono">${esc((packRes.sha256 || "").slice(0, 16))}…</code></span>
              </div>
              <div class="mono" style="font-size:11px;color:var(--muted);">产物路径：${esc(packRes.package_path)}</div>
              <div style="display:flex;justify-content:space-between;align-items:center;margin-top:4px;">
                <span style="font-size:12px;font-weight:600;">社区目录 PR 条目（registry-entry.json）</span>
                <button class="pill sm outline" onclick="copyTextVal(JSON.stringify(STATE.pluginPackResult.registry_entry, null, 2), '已复制社区目录条目 JSON')">复制条目</button>
              </div>
              <pre class="code-pre">${esc(JSON.stringify(packRes.registry_entry, null, 2))}</pre>
            </div>
          ` : ""}
        </div>
      </div>

      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:8px;">工具二：一键生成新连接器脚手架</div>
          <div class="edit-grid" style="margin-bottom:10px;">
            <div class="edit-field full"><label>生成目录路径</label><input id="scafDir" type="text" placeholder="~/Downloads/rawmemory-connector-demo" /></div>
            <div class="edit-field"><label>插件 ID（小写字母/数字/连字符）</label><input id="scafId" type="text" placeholder="rawmemory-connector-demo" /></div>
            <div class="edit-field"><label>显示名称</label><input id="scafName" type="text" placeholder="Demo IM 连接器" /></div>
            <div class="edit-field"><label>数据命名空间 (source_namespace)</label><input id="scafNs" type="text" placeholder="im.demo" /></div>
            <div class="edit-field"><label>作者</label><input id="scafAuthor" type="text" value="Community Author" /></div>
          </div>
          <div style="display:flex;justify-content:flex-end;">
            <button class="pill sm primary" onclick="scaffoldPluginDirUi()">生成脚手架项目</button>
          </div>
          ${scafRes ? `<div class="mem-fb-note ok" style="margin-top:10px;"><strong>✓ 已生成脚手架</strong><span>· ${esc(scafRes.plugin_dir)}（可直接点击上方「一键打包」或去「安装插件」加载）</span></div>` : ""}
        </div>
      </div>

      <div class="list">
        <div class="list-pad">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
            <div>
              <div style="font-size:13.5px;font-weight:650;">开放本地事件总线协议（Connector Protocol v1）</div>
              <div style="font-size:11.5px;color:var(--muted);">任意语言（Swift / Python / Rust / Node / Go）均可直接 POST 到 <code>${esc(ingestEp)}</code></div>
            </div>
            <button class="pill sm outline" onclick="copyTextVal(document.getElementById('sampleBusPre')?.textContent || '', '已复制事件协议示例')">复制示例</button>
          </div>
          <pre id="sampleBusPre" class="code-pre">${esc(sampleBus)}</pre>
        </div>
      </div>
    `;
  }

  el.innerHTML = `
    <div class="tl-head">
      <div>
        <div class="tl-date">Open Connector Plugin Protocol v1 · 主产品与第三方平台物理隔离</div>
        <h1 class="tl-title">连接器与社区插件</h1>
        <div class="tl-sub">主引擎只提供开放数据总线与通用阅读器，所有第三方 IM / 社交 / 笔记接入均以独立社区插件形式按需安装与运行。</div>
      </div>
      <div class="sub-seg">
        <button class="${sub === "installed" ? "on" : ""}" onclick="STATE.pluginsSub='installed'; renderPlugins();">已安装 (${plugins.length})</button>
        <button class="${sub === "install" ? "on" : ""}" onclick="STATE.pluginsSub='install'; renderPlugins();">安装插件（使用方法）</button>
        <button class="${sub === "author" ? "on" : ""}" onclick="STATE.pluginsSub='author'; renderPlugins();">开发与上传插件</button>
      </div>
    </div>
    ${bodyHtml}
  `;
}

// ==================== Generic Connector Multi-Surface Feeds (Social Feed / Stitched Articles / Favorites) ====================
async function loadConnectorFeeds(sourceFilter) {
  try {
    const qs = sourceFilter ? `&source=${encodeURIComponent(sourceFilter)}` : "";
    STATE.wxFeeds = await fetch("/api/channels/chat/feeds?surface=all&limit=100" + qs).then(r => r.json());
    if (STATE.tab === "channels") {
      renderChannels();
    }
  } catch (err) {
    console.error(err);
  }
}

function setConnectorSurface(surf) {
  STATE.wxSurface = surf;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.wxSelectedFeedId = null;
  if (surf !== "chat") {
    loadConnectorFeeds(STATE.selectedChannel);
  }
  renderChannels();
}

async function toggleConnectorFeedPrivacy(targetId, surface, nextTier) {
  try {
    const res = await fetch("/api/channels/chat/feed/privacy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_id: targetId, surface, tier: nextTier }),
    });
    if (!res.ok) throw new Error("切换隐私状态失败");
    showToast(nextTier === "shareable" ? "已放行给 Agent 可见" : "已切回仅本机私密");
    await loadConnectorFeeds(STATE.selectedChannel);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function deleteConnectorFeed(targetId) {
  try {
    const res = await fetch("/api/channels/chat/feed/" + encodeURIComponent(targetId), { method: "DELETE" });
    if (!res.ok) throw new Error("删除失败");
    STATE.wxSelectedFeedId = null;
    showToast("已删除该条内容记录");
    await loadConnectorFeeds(STATE.selectedChannel);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function promoteConnectorFeedToMemory(title, body, targetType, privacyTier) {
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type: targetType || "fact",
        title: (title || "阅读笔记").slice(0, 180),
        body: (body || "").slice(0, 8000),
        scope: "global",
        privacy_tier: privacyTier || "shareable",
        tags: ["连接器沉淀"],
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "沉淀失败");
    showToast("已沉淀为正式记忆并同步到「今天」时间流");
    await loadTimeline();
  } catch (err) {
    showToast("沉淀失败：" + String(err.message || err));
  }
}

function promoteSelectedConnectorFeed(targetId, surface) {
  const feeds = STATE.wxFeeds || {};
  const list = surface === "articles" ? (feeds.articles || []) : (feeds.items || []);
  const obj = list.find(x => x.id === targetId);
  if (!obj) { showToast("未找到该条记录"); return; }
  const title = obj.title || obj.author || "内容笔记";
  const body = obj.text || "";
  const kind = surface === "articles" ? "episode_note" : "fact";
  promoteConnectorFeedToMemory(title, body, kind, obj.privacy_tier === "shareable" ? "shareable" : "local_only");
}

// ==================== Global ⌘K Floating Command & Memory Palette ====================
let _cmdkTimer = null;
function openCmdK() {
  STATE.cmdkOpen = true;
  const modal = document.getElementById("cmdkModal");
  if (modal) modal.classList.remove("hidden");
  const inp = document.getElementById("cmdkInput");
  if (inp) { inp.value = STATE.cmdkQuery; setTimeout(() => inp.focus(), 10); }
  fetchCmdK(STATE.cmdkQuery);
}

function closeCmdK() {
  STATE.cmdkOpen = false;
  const modal = document.getElementById("cmdkModal");
  if (modal) modal.classList.add("hidden");
}

function onCmdKInput(val) {
  STATE.cmdkQuery = val;
  clearTimeout(_cmdkTimer);
  _cmdkTimer = setTimeout(() => fetchCmdK(val), 120);
}

async function fetchCmdK(q) {
  try {
    const res = await fetch("/api/command/search?limit=24&q=" + encodeURIComponent(q || "")).then(r => r.json());
    STATE.cmdkItems = res.items || [];
    STATE.cmdkSelectedIdx = 0;
    renderCmdK();
  } catch (err) {
    console.error(err);
  }
}

function selectCmdK(idx) {
  STATE.cmdkSelectedIdx = idx;
  renderCmdK();
}

function jumpCmdK(idx) {
  const it = STATE.cmdkItems[idx];
  if (!it) return;
  closeCmdK();
  if (it.nav === "browser") {
    switchTab("channels", "browser");
  } else if (it.nav && it.nav !== "today") {
    switchTab("channels", it.nav);
    if (it.session_id) openPluginSession(it.session_id);
  } else {
    switchTab("today");
  }
}

function copyCmdKForAgent(idx) {
  const it = STATE.cmdkItems[idx];
  if (!it) return;
  const text = `[${it.kind}] ${it.title}\n(${it.subtitle})\n\n${it.body}`;
  copyTextVal(text, it.privacy_tier === "local_only" ? "已复制到剪贴板（注意：该条原属仅本机私密）" : "已复制为 Agent 可用上下文");
}

function renderCmdK() {
  const box = document.getElementById("cmdkBody");
  if (!box) return;
  const items = STATE.cmdkItems || [];
  if (!items.length) {
    box.innerHTML = `<div style="grid-column:1/-1;padding:42px 20px;text-align:center;color:var(--muted);font-size:12.5px;">没有匹配到记忆或记录，换个关键词试试</div>`;
    return;
  }
  const sel = items[STATE.cmdkSelectedIdx] || items[0];
  box.innerHTML = `
    <div class="cmdk-list">
      ${items.map((it, i) => `
        <button class="cmdk-row ${i === STATE.cmdkSelectedIdx ? "on" : ""}" onclick="selectCmdK(${i})" ondblclick="jumpCmdK(${i})">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title)}</span>
            <span class="chip" style="height:19px;font-size:10.5px;">${esc(it.kind)}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.subtitle)}</div>
        </button>
      `).join("")}
    </div>
    <div class="cmdk-preview">
      <div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <span class="chip ${sel.privacy_tier === "shareable" ? "ok" : "amber"}">${esc(sel.group)} · ${esc(privacyLabel(sel.privacy_tier))}</span>
          <span class="mono" style="font-size:11px;color:var(--muted);">${esc(fmtTimeShort(sel.t_ms))}</span>
        </div>
        <div style="font-size:14px;font-weight:650;margin-bottom:8px;">${esc(sel.title)}</div>
        <div style="font-size:12.5px;color:var(--fg-2);line-height:1.6;white-space:pre-wrap;word-break:break-word;">${esc(sel.body)}</div>
      </div>
      <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-top:16px;padding-top:10px;border-top:1px solid var(--line-2);">
        <button class="pill sm outline" onclick="jumpCmdK(${STATE.cmdkSelectedIdx})">前往查看</button>
        <button class="pill sm primary" onclick="copyCmdKForAgent(${STATE.cmdkSelectedIdx})">复制给 Agent ↵</button>
      </div>
    </div>
  `;
}

document.addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
    ev.preventDefault();
    if (STATE.cmdkOpen) closeCmdK(); else openCmdK();
  } else if (ev.key === "Escape" && STATE.cmdkOpen) {
    closeCmdK();
  }
});

// ==================== View 1: Channels (Plan B 3-Column Native Reader) ====================
const CHANNEL_LABELS = {
  browser: "浏览器",
  ai_chat: "AI 对话",
  clipboard: "剪贴板",
  window: "窗口焦点",
  voice: "语音记录",
  vault: "加密资料库",
  "notes.obsidian": "Obsidian 笔记",
  "calendar.local": "日历日程",
  "email.local": "邮件",
  location: "位置轨迹",
};

const CHANNEL_ORDER = ["browser", "ai_chat", "clipboard", "window", "voice", "vault"];

function channelDisplayName(c) {
  if (c && c.is_plugin) return c.product_name || c.source;
  return CHANNEL_LABELS[c.source] || c.product_name || c.source;
}

document.addEventListener("click", (ev) => {
  if (STATE.showChatImportMenu && !ev.target.closest(".pop-wrap")) {
    STATE.showChatImportMenu = false;
    renderChannels();
  }
});

async function loadChannels() {
  STATE.channels = await fetch("/api/channels/status").then(r => r.json());
  renderSidebar();
  renderChannels();
  const selCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
  if (selCh && selCh.is_plugin) autoSelectFirstPluginSession(selCh.source);
}

function selectChannel(source) {
  switchTab("channels", source);
}

function sessionsForSource(source) {
  const all = ((STATE.channels || {}).im_sessions || []);
  return source ? all.filter(s => s.source === source) : all;
}

function autoSelectFirstPluginSession(source) {
  const sessions = sessionsForSource(source);
  if (!sessions.length) return;
  if (!STATE.previewSessionId || !sessions.some(s => s.session_id === STATE.previewSessionId)) {
    openPluginSession(sessions[0].session_id);
  }
}

async function openPluginSession(sessionId) {
  if (!sessionId) return;
  STATE.previewSessionId = sessionId;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.showChatDistill = false;
  if (STATE.mergeSessionId && STATE.mergeSessionId !== sessionId) STATE.mergeSessionId = null;
  STATE.previewLoading = true;
  renderChannels();
  try {
    const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}/messages?limit=40`).then(r => r.json());
    if (STATE.previewSessionId === sessionId) {
      STATE.previewMessages = res.items || [];
    }
  } finally {
    if (STATE.previewSessionId === sessionId) {
      STATE.previewLoading = false;
      renderChannels();
    }
  }
}

function copySessionContext(sessionName) {
  const msgs = STATE.previewMessages || [];
  if (!msgs.length) { showToast("当前对话暂无可复制的消息"); return; }
  const lines = msgs.slice(-20).map(m => `${m.actor === "self" ? "我" : (m.actor || "对方")}: ${m.text}`);
  copyTextVal(`会话「${sessionName}」（最近 ${lines.length} 条）\n\n` + lines.join("\n"), "已复制最近对话上下文到剪贴板");
}

function setSessionFilter(f) {
  STATE.sessionFilter = f;
  renderChannels();
}

function buildConnectorFeedListHtml(pluginCh) {
  const wxFeeds = STATE.wxFeeds || { counts: {}, articles: [], items: [] };
  const surf = STATE.wxSurface || "chat";
  const lbls = (pluginCh && pluginCh.surface_labels) || {};
  const q = (STATE.sessionQuery || "").trim().toLowerCase();
  const rawFeedList = surf === "articles"
    ? (wxFeeds.articles || [])
    : (wxFeeds.items || []).filter(it => surf === "moments" ? it.surface === "moments" : it.surface !== "moments");
  const filteredFeeds = rawFeedList.filter(it => {
    if (STATE.sessionFilter === "shareable" && it.privacy_tier === "local_only") return false;
    if (STATE.sessionFilter === "local_only" && it.privacy_tier !== "local_only") return false;
    if (!q) return true;
    return `${it.title || ""} ${it.author || ""} ${it.account_name || ""} ${it.text || ""}`.toLowerCase().includes(q);
  });
  const selFeed = filteredFeeds.find(x => x.id === STATE.wxSelectedFeedId) || filteredFeeds[0] || null;
  const surfLabel = surf === "moments" ? (lbls.moments || "动态流") : (surf === "articles" ? (lbls.articles || "文章阅读") : (lbls.other || "收藏与其他"));
  if (!filteredFeeds.length) {
    return `<div class="empty"><strong>暂无${esc(surfLabel)}记录</strong>由已安装的社区连接器推送至本地总线后，将自动归档在此分区。</div>`;
  }
  return filteredFeeds.map(it => {
    const on = selFeed && selFeed.id === it.id;
    const isAllow = it.privacy_tier !== "local_only";
    const metaLine = surf === "articles"
      ? `${it.account_name || surfLabel} · ${fmtNum(it.char_count || 0)} 字${(it.chunk_count || 1) > 1 ? `（拼合 ${it.chunk_count} 屏）` : ""}`
      : `${it.author || it.surface_label || surfLabel}${it.time_hint ? ` · ${it.time_hint}` : ""}`;
    return `<button class="mid-item ${on ? "on" : ""}" style="flex-direction:column;align-items:flex-start;gap:4px;" onclick="STATE.wxSelectedFeedId='${esc(it.id)}'; STATE.showChatConfig=false; STATE.showChatPaste=false; renderChannels();">
      <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;">
        <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title || it.author || "内容记录")}</span>
        <span class="dot ${isAllow ? "ok" : "amber"}" title="${isAllow ? "已放行 Agent" : "仅本机私密"}"></span>
      </div>
      <div style="font-size:11.5px;color:var(--fg-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc((it.text || "").slice(0, 110))}</div>
      <div style="font-size:10.5px;color:var(--muted);width:100%;display:flex;justify-content:space-between;gap:6px;">
        <span>${esc(metaLine)}</span>
        <span class="mono">${esc(fmtTimeShort(it.last_t_start || it.t_start))}</span>
      </div>
    </button>`;
  }).join("");
}

function setSessionQuery(q) {
  STATE.sessionQuery = String(q || "");
  const listEl = document.getElementById("wxMidList");
  const activeCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
  if (listEl && STATE.channels) {
    listEl.innerHTML = (STATE.wxSurface || "chat") === "chat"
      ? buildConnectorMidListHtml(STATE.channels, activeCh ? activeCh.source : null)
      : buildConnectorFeedListHtml(activeCh);
  } else {
    renderChannels();
  }
}

function sessionAvatarLabel(s) {
  if (s.is_group) {
    return `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`;
  }
  const ch = Array.from(String(s.session_name || "聊").trim())[0] || "聊";
  return esc(ch.toUpperCase());
}

function buildConnectorMidListHtml(data, sourceFilter) {
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const allSessions = sourceFilter ? (data.im_sessions || []).filter(s => s.source === sourceFilter) : (data.im_sessions || []);
  const q = STATE.sessionQuery.trim().toLowerCase();

  const filtered = allSessions.filter(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    if (STATE.sessionFilter === "local_only" && allowed) return false;
    if (STATE.sessionFilter === "shareable" && !allowed) return false;
    if (q) {
      const hay = `${s.session_name || ""} ${pmap[s.session_id] || s.project || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    return `<div class="empty" style="padding:36px 16px;"><strong>${allSessions.length ? "无匹配会话" : "暂无收录会话"}</strong>${allSessions.length ? "试试切换筛选条件" : "启动连接器采集进程或导入本地导出文件即可查看"}</div>`;
  }

  return filtered.map(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    const isSel = STATE.batchMode
      ? Boolean((STATE.batchSelectedIds || {})[s.session_id])
      : (STATE.previewSessionId === s.session_id && !STATE.showChatConfig && !STATE.showChatPaste && !STATE.showChatDistill);
    const projVal = pmap[s.session_id] || s.project || "";
    const clickAttr = STATE.batchMode
      ? `toggleBatchSession('${esc(s.session_id)}')`
      : `openPluginSession('${esc(s.session_id)}')`;
    return `
      <button class="mid-item ${isSel ? "on" : ""}" onclick="${clickAttr}">
        ${STATE.batchMode
          ? `<input type="checkbox" ${isSel ? "checked" : ""} onclick="event.stopPropagation(); toggleBatchSession('${esc(s.session_id)}');" style="width:15px;height:15px;flex:none;cursor:pointer;" />`
          : `<div class="sess-av ${allowed ? "ok" : "amber"}" style="width:32px;height:32px;border-radius:9px;font-size:12px;">${sessionAvatarLabel(s)}</div>`}
        <div class="row-who">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
            <span style="font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(s.session_name)}</span>
            <span class="mono" style="font-size:11px;color:var(--muted);flex:none;">${fmtNum(s.message_count)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:6px;margin-top:2px;font-size:11.5px;color:var(--muted);">
            <span class="dot ${allowed ? "ok" : "amber"}"></span>
            <span>${allowed ? "已放行" : "仅本机"}</span>
            ${s.is_group ? `<span>· 群聊</span>` : ""}
            ${projVal ? `<span style="color:var(--accent);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">· ${esc(projVal)}</span>` : ""}
          </div>
        </div>
      </button>`;
  }).join("");
}

function renderConnectorDistillDrawer(pluginCh, curSession) {
  const data = STATE.distillData || { items: [], scanned_messages: 0, pending_episodes: 0, by_kind: {} };
  const items = data.items || [];
  const checkedMap = STATE.distillChecked || {};
  const selectedCount = items.filter(it => Boolean(checkedMap[it.raw_id])).length;
  const scopeIsAll = STATE.distillScope === "all" || !curSession;
  const scopeTitle = scopeIsAll ? `${pluginCh.product_name} · 全部会话` : curSession.session_name;
  const kindOpts = [
    ["decision", "决策"],
    ["commitment", "承诺 / 待办"],
    ["workflow", "工作流"],
    ["preference", "偏好"],
    ["fact", "事实"],
    ["person", "人物关系"],
    ["episode_note", "情景摘要"],
  ];

  const cardsHtml = STATE.distillLoading
    ? `<div class="empty">正在本地扫描高信号对话…</div>`
    : (items.length
        ? `<div style="max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:12px;">
            ${items.map((it, idx) => {
              const isCk = Boolean(checkedMap[it.raw_id]);
              const cid = `dst_${idx}`;
              const tone = it.target_type === "decision" ? "accent" : (it.target_type === "commitment" ? "amber" : (it.target_type === "workflow" ? "violet" : "sky"));
              return `
                <div class="list" style="${isCk ? "border-color:var(--accent);box-shadow:0 0 0 1px color-mix(in srgb, var(--accent) 26%, transparent);" : ""}">
                  <div class="list-pad" style="display:flex;flex-direction:column;gap:8px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                      <label style="display:inline-flex;align-items:center;gap:7px;cursor:pointer;font-size:12px;font-weight:600;">
                        <input type="checkbox" ${isCk ? "checked" : ""} onchange="toggleDistillItem('${esc(it.raw_id)}')" />
                        <span class="kind-pill ${tone}">${esc(it.signal_reason || it.kind_label)}</span>
                        <span style="color:var(--fg-2);">${esc(it.session_name || "")}</span>
                        <span style="color:var(--muted);font-weight:400;">· ${esc(it.actor || "")} · ${esc(fmtTimeShort(it.t_start))}</span>
                      </label>
                      <select id="${cid}_kind" style="height:26px;font-size:11.5px;">
                        ${kindOpts.map(([k, lbl]) => `<option value="${k}" ${it.target_type === k ? "selected" : ""}>${lbl}</option>`).join("")}
                      </select>
                    </div>
                    <input id="${cid}_title" type="text" style="width:100%;font-size:13px;font-weight:600;" value="${esc(it.title)}" placeholder="记忆标题…" />
                    <textarea id="${cid}_body" rows="2" style="width:100%;font-size:12.5px;line-height:1.5;">${esc(it.body)}</textarea>
                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                      <input id="${cid}_proj" type="text" style="width:140px;height:26px;font-size:11.5px;" value="${esc(it.project || "")}" placeholder="归属项目（可选）" />
                      <select id="${cid}_scope" style="height:26px;font-size:11.5px;">
                        <option value="project" ${it.scope === "project" ? "selected" : ""}>项目内生效</option>
                        <option value="global" ${it.scope === "global" ? "selected" : ""}>全局生效</option>
                        <option value="ephemeral" ${it.scope === "ephemeral" ? "selected" : ""}>短期 7 天</option>
                      </select>
                      <select id="${cid}_priv" style="height:26px;font-size:11.5px;">
                        <option value="shareable" selected>Agent 可见（放行）</option>
                        <option value="local_only">仅本机私密</option>
                      </select>
                      <span class="mono" style="font-size:10.5px;color:var(--faint);margin-left:auto;" title="严格绑定原始消息证据 ID">证据 ${esc(it.raw_id)}</span>
                    </div>
                  </div>
                </div>`;
            }).join("")}
          </div>`
        : `<div class="empty" style="max-width:520px;margin:28px auto;">
            <strong>近 ${STATE.distillDays || 14} 天暂无待沉淀的高信号候选</strong>
            已沉淀过的消息会自动跳过。你可以扩大扫描范围，或一键复制对话交给 Claude / Cursor 做深度总结。
            <div style="margin-top:12px;display:flex;justify-content:center;gap:8px;flex-wrap:wrap;">
              ${!scopeIsAll ? `<button class="pill sm outline" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'all', 30)">扫描全部会话（近 30 天）</button>` : ""}
              <button class="pill sm primary" onclick="copyDistillPromptForAgent('${esc(pluginCh.product_name)}', '${esc(curSession ? curSession.session_name : "")}')">复制给 Agent 深度整理</button>
            </div>
          </div>`);

  return `
    <div class="detail-head">
      <div style="min-width:0;">
        <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
          <span>✦ 高信号记忆提炼</span>
          <span class="chip accent">${esc(scopeTitle)}</span>
        </div>
        <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">
          零外部大模型 · 已扫描 ${fmtNum(data.scanned_messages || 0)} 条消息，筛出 ${fmtNum(items.length)} 条候选（待沉淀情景 ${fmtNum(data.pending_episodes || 0)} 个）
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
        <button class="pill sm outline" onclick="STATE.showChatDistill=false; renderChannels();">← 返回对话</button>
        <button class="pill sm outline" onclick="copyDistillPromptForAgent('${esc(pluginCh.product_name)}', '${esc(curSession ? curSession.session_name : "")}')">复制给 Agent</button>
        <button class="pill sm primary" ${selectedCount ? "" : "disabled"} onclick="commitDistilledMemories('${esc(pluginCh.source)}')">确认沉淀 (${selectedCount})</button>
      </div>
    </div>
    <div style="padding:9px 22px;background:var(--card-2);border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;flex:none;">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <div class="sub-seg">
          ${curSession ? `<button class="${!scopeIsAll ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'session', ${STATE.distillDays || 14})">当前会话</button>` : ""}
          <button class="${scopeIsAll ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'all', ${STATE.distillDays || 14})">全部会话</button>
        </div>
        <div class="sub-seg">
          <button class="${(STATE.distillDays || 14) === 7 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 7)">近 7 天</button>
          <button class="${(STATE.distillDays || 14) === 14 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 14)">近 14 天</button>
          <button class="${(STATE.distillDays || 14) === 30 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 30)">近 30 天</button>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        <button class="pill sm outline" onclick="distillSelectAll(true)">全选</button>
        <button class="pill sm outline" onclick="distillSelectAll(false)">清空</button>
        <button class="pill sm outline" onclick="loadConnectorDistillCandidates('${esc(pluginCh.source)}')">重新扫描</button>
      </div>
    </div>
    <div class="detail-scroll">${cardsHtml}</div>
  `;
}

function renderPluginSettingsDrawer(pluginCh) {
  const schema = pluginCh.settings_schema || [];
  const cfg = pluginCh.config || {};
  const ds = pluginCh.daemon_status || {};
  const acts = pluginCh.actions || [];
  const fullPlugin = ((STATE.plugins || {}).plugins || []).find(p => p.id === pluginCh.plugin_id) || {};
  const groups = {};
  schema.forEach(f => {
    const g = f.group || "插件设置";
    if (!groups[g]) groups[g] = [];
    groups[g].push(f);
  });

  const renderField = (f) => {
    const fid = `plcfg_${safeDomId(f.key)}`;
    const curVal = cfg[f.key] !== undefined ? cfg[f.key] : f.default;
    if (f.type === "boolean") {
      return `<div class="cfg-row">
        <div>
          <div style="font-size:13px;font-weight:580;">${esc(f.label)}</div>
          ${f.description ? `<div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(f.description)}</div>` : ""}
        </div>
        <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="boolean" type="checkbox" ${curVal ? "checked" : ""} />
      </div>`;
    }
    if (f.type === "string_list") {
      const txt = Array.isArray(curVal) ? curVal.join(", ") : String(curVal || "");
      return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
        <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
        ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
        <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="string_list" type="text" style="width:100%;" value="${esc(txt)}" />
      </div>`;
    }
    if (f.type === "text") {
      const txt = Array.isArray(curVal) ? curVal.join("\n") : String(curVal || "");
      return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
        <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
        ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
        <textarea id="${fid}" data-plkey="${esc(f.key)}" data-pltype="text" rows="2" style="width:100%;">${esc(txt)}</textarea>
      </div>`;
    }
    return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
      <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
      ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
      <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="string" type="text" style="width:100%;" value="${esc(String(curVal ?? ""))}" />
    </div>`;
  };

  return `
    <div class="detail-head">
      <div>
        <div style="font-size:15px;font-weight:650;">${esc(pluginCh.product_name)} · 连接器设置</div>
        <div style="font-size:12px;color:var(--muted);margin-top:2px;">社区插件 <code>${esc(pluginCh.plugin_id)}</code> · 独立进程运行，与主引擎物理隔离</div>
      </div>
      <div style="display:flex;gap:8px;">
        <button class="pill sm outline" onclick="STATE.showChatConfig=false; renderChannels();">← 返回视图</button>
        <button class="pill sm primary" onclick="savePluginDynamicConfig('${esc(pluginCh.plugin_id)}')">保存配置</button>
      </div>
    </div>
    <div class="detail-scroll" id="pluginDynCfgForm">
      <div style="max-width:680px;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
        ${pluginCh.disclaimer ? `<div class="mem-fb-note warn" style="margin-top:0;"><strong>社区连接器免责声明</strong><span>· ${esc(pluginCh.disclaimer)}</span></div>` : ""}
        ${ds.configured ? `
          <div class="list">
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:600;">独立后台采集进程</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${ds.running ? `正在运行（PID ${ds.pid}），通过本地总线推送事件` : "当前已停止；点击右侧启动由插件自行采集"}${ds.permissions_hint ? ` · ${esc(ds.permissions_hint)}` : ""}</div>
              </div>
              ${ds.running
                ? `<button class="pill sm danger" onclick="togglePluginDaemon('${esc(pluginCh.plugin_id)}', false)">停止进程</button>`
                : `<button class="pill sm primary" onclick="togglePluginDaemon('${esc(pluginCh.plugin_id)}', true)">启动进程</button>`}
            </div>
            ${fullPlugin.log_tail ? `<div class="list-pad" style="border-top:1px solid var(--line-2);"><div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:5px;">最近运行日志</div><pre class="code-pre" style="max-height:130px;">${esc(fullPlugin.log_tail)}</pre></div>` : ""}
          </div>
        ` : ""}

        ${Object.entries(groups).map(([gName, fields]) => `
          <div class="list">
            <div style="padding:9px 14px;font-size:11.5px;font-weight:650;color:var(--muted);background:var(--card-2);border-bottom:1px solid var(--line-2);">${esc(gName)}</div>
            ${fields.map(renderField).join("")}
          </div>
        `).join("")}

        ${acts.length ? `
          <div class="list">
            <div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <span style="font-size:12.5px;font-weight:600;">连接器快捷操作</span>
              <div style="display:flex;gap:7px;flex-wrap:wrap;">
                ${acts.map(a => `<button class="pill sm outline" onclick="runPluginAction('${esc(pluginCh.plugin_id)}', '${esc(a.id)}', '${esc(a.label)}')">${esc(a.label)}</button>`).join("")}
              </div>
            </div>
          </div>
        ` : ""}
      </div>
    </div>
  `;
}

function renderChannels() {
  const el = document.getElementById("tab-channels");
  if (!el) return;
  const data = STATE.channels;
  if (!data) { el.innerHTML = `<div class="canvas-pad"><div class="list"><div class="empty">加载来源状态中…</div></div></div>`; return; }

  const all = data.channels || [];
  const isReserved = c => c.category === "reserved" || c.category === "planned";
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const browserDoc = (data.doctors || {}).browser || {};
  const bCfg = data.browser_config || {};
  const bBreak = data.browser_breakdown || {};
  const bKinds = bBreak.by_kind || {};
  const extPath = data.browser_ext_dist_path || "";
  const profiles = browserDoc.profiles || [];

  const activeCh = all.find(c => c.source === STATE.selectedChannel) || all.find(c => c.source === "browser") || all[0];
  const selSrc = activeCh ? activeCh.source : "browser";

  // Generic Manifest-Driven Workspace for ANY installed Community Connector Plugin!
  if (activeCh && activeCh.is_plugin) {
    const sessions = (data.im_sessions || []).filter(s => s.source === activeCh.source);
    const allowedCount = sessions.filter(s => allowSet.has(s.session_id) || s.privacy_tier !== "local_only").length;
    const localCount = sessions.length - allowedCount;
    const cur = sessions.find(s => s.session_id === STATE.previewSessionId) || sessions[0] || null;
    const curAllowed = cur ? (allowSet.has(cur.session_id) || cur.privacy_tier !== "local_only") : false;
    const curProj = cur ? (pmap[cur.session_id] || cur.project || "") : "";
    const curPid = cur ? `improj_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const curMid = cur ? `immerge_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const curMname = cur ? `immergename_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const others = cur ? sessions.filter(o => o.session_id !== cur.session_id) : [];

    const caps = new Set(activeCh.capabilities || []);
    const views = activeCh.ui_views || ["im_threads"];
    const lbls = activeCh.surface_labels || {};
    const acts = activeCh.actions || [];
    const ds = activeCh.daemon_status || {};

    const importMenuHtml = STATE.showChatImportMenu ? `
      <div class="pop-menu">
        ${acts.map(a => `<button class="pop-item" onclick="STATE.showChatImportMenu=false; runPluginAction('${esc(activeCh.plugin_id)}', '${esc(a.id)}', '${esc(a.label)}');"><span>${esc(a.label)}</span><span class="pop-item-sub">插件</span></button>`).join("")}
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; openConnectorDistill('${esc(activeCh.source)}', 'all', 14);"><span>✦ 提炼全部会话高信号记忆</span><span class="pop-item-sub">沉淀</span></button>
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; runConnectorDedupe('${esc(activeCh.source)}');"><span>去重清理（折叠重复回声）</span><span class="pop-item-sub">维护</span></button>
        ${caps.has("paste_import") ? `<button class="pop-item" onclick="STATE.showChatImportMenu=false; STATE.showChatPaste=true; STATE.showChatConfig=false; STATE.showChatDistill=false; renderChannels();"><span>粘贴聊天文本</span><span class="pop-item-sub">文本</span></button>` : ""}
        ${caps.has("archive_import") ? `<button class="pop-item" onclick="STATE.showChatImportMenu=false; document.getElementById('chatFileInput')?.click();"><span>导入导出文件 / ZIP</span><span class="pop-item-sub">JSON · CSV</span></button>` : ""}
        <div class="pop-sep"></div>
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; switchTab('plugins');"><span>管理社区插件</span><span class="pop-item-sub">连接器</span></button>
      </div>` : "";

    let rightHtml = "";
    if (STATE.showChatConfig) {
      rightHtml = renderPluginSettingsDrawer(activeCh);
    } else if (STATE.showChatDistill) {
      rightHtml = renderConnectorDistillDrawer(activeCh, cur);
    } else if (STATE.showChatPaste) {
      rightHtml = `
        <div class="detail-head">
          <div>
            <div style="font-size:15px;font-weight:650;">粘贴对话记录</div>
            <div style="font-size:12px;color:var(--muted);margin-top:2px;">导入本地复制或导出的纯文本对话，默认仅本机私密</div>
          </div>
          <button class="pill sm outline" onclick="STATE.showChatPaste=false; renderChannels();">← 返回视图</button>
        </div>
        <div class="detail-scroll">
          <div style="max-width:680px;margin:0 auto;">
            <div class="list">
              <div class="list-pad">
                <div class="grid-2" style="margin-bottom:10px;">
                  <input id="wxPasteName" type="text" placeholder="会话或群名称（选填）" />
                  <input id="wxPasteProj" type="text" placeholder="归属项目（选填，如 raw-memory）" />
                </div>
                <textarea id="wxPasteText" rows="9" style="width:100%;" placeholder="粘贴多条带时间行的对话文本…"></textarea>
                <div style="display:flex;justify-content:space-between;align-items:center;margin-top:12px;gap:8px;flex-wrap:wrap;">
                  <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px;"><input id="wxPasteAllow" type="checkbox" /> 导入后立即放行给 Agent</label>
                  <button class="pill sm primary" onclick="submitConnectorPaste()">解析并导入</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      `;
    } else if (cur) {
      const isMerging = STATE.mergeSessionId === cur.session_id;
      const msgs = STATE.previewSessionId === cur.session_id ? (STATE.previewMessages || []) : [];
      rightHtml = `
        <div class="detail-head">
          <div style="min-width:0;">
            <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <span>${esc(cur.session_name)}</span>
              ${cur.is_group ? `<span class="chip">群聊</span>` : ""}
              ${curProj ? `<span class="chip accent">${esc(curProj)}</span>` : ""}
            </div>
            <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">共 ${fmtNum(cur.message_count)} 条本机消息 · ${curAllowed ? "已对 Agent 生效" : "仅本机私密隔离"}</div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <button class="pill sm outline" onclick="openConnectorDistill('${esc(activeCh.source)}', 'session', 14)">✦ 提炼记忆</button>
            ${others.length ? `<button class="pill sm outline ${isMerging ? "selected" : ""}" onclick="toggleMergeChatSession('${esc(cur.session_id)}')">${isMerging ? "取消合并" : "合并会话"}</button>` : ""}
            <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
              <span style="font-size:11.5px;font-weight:500;">${curAllowed ? "已放行 Agent" : "仅本机私密"}</span>
              <button class="switch ${curAllowed ? "on" : ""}" role="switch" aria-checked="${curAllowed}" onclick="toggleChatAllow('${esc(cur.session_id)}', ${!curAllowed}, '${curPid}')"></button>
            </div>
            <button class="pill sm danger" onclick="deleteChatSession('${esc(cur.session_id)}', '${esc(cur.session_name)}')">删除</button>
          </div>
        </div>

        ${isMerging ? `
          <div style="padding:10px 22px;background:var(--card-2);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:8px;flex-wrap:wrap;flex:none;">
            <span style="font-size:12px;color:var(--fg-2);">将「<strong>${esc(cur.session_name)}</strong>」永久合并到：</span>
            <select id="${curMid}" style="height:28px;font-size:12px;max-width:240px;">
              ${others.map(o => `<option value="${esc(o.session_id)}">${esc(o.session_name)}（${fmtNum(o.message_count)} 条）</option>`).join("")}
            </select>
            <input id="${curMname}" type="text" style="width:170px;height:28px;font-size:12px;" placeholder="合并后显示名（可选）" />
            <button class="pill sm primary" onclick="confirmMergeChatSession('${esc(cur.session_id)}', '${curMid}', '${curMname}')">确认合并</button>
          </div>` : ""}

        <div class="detail-scroll">
          ${STATE.previewLoading
            ? `<div class="empty">加载对话内容中…</div>`
            : (msgs.length
                ? `<div style="max-width:720px;margin:0 auto;display:flex;flex-direction:column;gap:9px;">
                    ${msgs.map(m => {
                      const isSelf = String(m.actor || "").toLowerCase() === "self" || m.actor === "我";
                      return `<div class="msg-item ${isSelf ? "self" : ""}">
                        <div class="msg-who">${esc(isSelf ? "我" : (m.actor || "对方"))} ${m.t_start ? `· ${esc(fmtTimeShort(m.t_start))}` : ""}</div>
                        <div style="white-space:pre-wrap;word-break:break-word;">${esc(m.text)}</div>
                      </div>`;
                    }).join("")}
                  </div>`
                : `<div class="empty"><strong>点击左侧会话查看最近消息</strong>或者等待社区连接器推送新消息。</div>`)}
        </div>

        <div class="detail-foot">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <span style="font-size:11.5px;color:var(--muted);">归属项目</span>
            <input id="${curPid}" type="text" style="width:138px;height:26px;font-size:12px;" value="${esc(curProj)}" placeholder="如 raw-memory" />
            <button class="pill sm" onclick="toggleChatAllow('${esc(cur.session_id)}', ${curAllowed}, '${curPid}')">保存</button>
            <span class="mono" style="font-size:10.5px;color:var(--faint);margin-left:6px;">${esc(cur.session_id)}</span>
          </div>
          <button class="pill sm outline" onclick="copySessionContext('${esc(cur.session_name)}')">复制这段对话给 Agent</button>
        </div>
      `;
    } else {
      rightHtml = `<div class="detail-scroll"><div class="empty"><strong>${esc(activeCh.product_name)} 已就绪</strong>点右上角「设置」启动插件后台进程或点「+ 操作」导入历史记录。</div></div>`;
    }

    const wxFeeds = STATE.wxFeeds || { counts: {}, articles: [], items: [] };
    const wfCnt = wxFeeds.counts || {};
    const otherCnt = (wfCnt.favorites || 0) + (wfCnt.channels || 0) + (wfCnt.miniprogram || 0);
    const hasMultiSurface = views.includes("social_feed") || views.includes("article_reader") || views.includes("other_feeds");
    const surf = hasMultiSurface ? (STATE.wxSurface || "chat") : "chat";
    let midListHtml = buildConnectorMidListHtml(data, activeCh.source);

    if (surf !== "chat") {
      midListHtml = buildConnectorFeedListHtml(activeCh);
      const q = (STATE.sessionQuery || "").trim().toLowerCase();
      const rawFeedList = surf === "articles"
        ? (wxFeeds.articles || [])
        : (wxFeeds.items || []).filter(it => surf === "moments" ? it.surface === "moments" : it.surface !== "moments");
      const filteredFeeds = rawFeedList.filter(it => {
        if (STATE.sessionFilter === "shareable" && it.privacy_tier === "local_only") return false;
        if (STATE.sessionFilter === "local_only" && it.privacy_tier !== "local_only") return false;
        if (!q) return true;
        return `${it.title || ""} ${it.author || ""} ${it.account_name || ""} ${it.text || ""}`.toLowerCase().includes(q);
      });
      const selFeed = filteredFeeds.find(x => x.id === STATE.wxSelectedFeedId) || filteredFeeds[0] || null;
      if (selFeed && STATE.wxSelectedFeedId !== selFeed.id) STATE.wxSelectedFeedId = selFeed.id;

      if (!STATE.showChatConfig && !STATE.showChatPaste && !STATE.showChatDistill) {
        if (selFeed) {
          const isAllow = selFeed.privacy_tier !== "local_only";
          const nextTier = isAllow ? "local_only" : "shareable";
          const fSurf = selFeed.surface || (surf === "articles" ? "articles" : "moments");
          const sLbl = surf === "articles" ? (lbls.articles || "文章阅读") : (surf === "moments" ? (lbls.moments || "动态流") : (selFeed.surface_label || lbls.other || "收藏"));
          rightHtml = `
            <div class="detail-head">
              <div style="min-width:0;">
                <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
                  <span class="kind-pill ${surf === "articles" ? "sky" : (surf === "moments" ? "amber" : "violet")}">${esc(sLbl)}</span>
                  <span>${esc(selFeed.title || selFeed.author || "内容详情")}</span>
                </div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:3px;">
                  ${surf === "articles"
                    ? `${esc(selFeed.account_name || sLbl)} · 共 ${fmtNum(selFeed.char_count || 0)} 字（自动拼合 ${selFeed.chunk_count || 1} 屏） · ${isAllow ? "已对 Agent 生效" : "仅本机私密"}`
                    : `${esc(selFeed.author || "作者")}${selFeed.time_hint ? ` · ${esc(selFeed.time_hint)}` : ""} · ${esc(fmtTimeShort(selFeed.t_start))} · ${isAllow ? "已对 Agent 生效" : "仅本机私密"}`}
                </div>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <button class="pill sm outline" onclick="promoteSelectedConnectorFeed('${esc(selFeed.id)}', '${esc(fSurf)}')">✦ 沉淀为记忆</button>
                <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
                  <span style="font-size:11.5px;font-weight:500;">${isAllow ? "已放行 Agent" : "仅本机私密"}</span>
                  <button class="switch ${isAllow ? "on" : ""}" role="switch" aria-checked="${isAllow}" onclick="toggleConnectorFeedPrivacy('${esc(selFeed.id)}', '${esc(fSurf)}', '${nextTier}')"></button>
                </div>
                <button class="pill sm danger" onclick="deleteConnectorFeed('${esc(selFeed.id)}')">删除</button>
              </div>
            </div>
            <div class="detail-scroll">
              <div class="wx-article-body">${esc(selFeed.text || "（暂无正文文本）")}</div>
              ${selFeed.url ? `<div style="max-width:720px;margin:10px auto 0;font-size:12px;"><a href="${esc(selFeed.url)}" target="_blank" rel="noopener">${esc(selFeed.url)}</a></div>` : ""}
            </div>
          `;
        } else {
          rightHtml = `<div class="detail-scroll"><div class="empty"><strong>该分区暂无内容</strong>启动连接器后台采集进程后，浏览产生的新内容会自动推送归档到这里。</div></div>`;
        }
      }
    }

    el.innerHTML = `
      <div class="split-pane">
        <div class="mid-col">
          <div class="mid-head">
            <div class="mid-head-top">
              <div style="display:flex;align-items:center;gap:7px;min-width:0;">
                <span class="mid-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(activeCh.product_name)}</span>
                <span class="dot ${ds.running ? "ok" : "amber"}" title="${ds.running ? "插件进程运行中" : "插件进程未启动"}"></span>
              </div>
              <div style="display:flex;align-items:center;gap:5px;flex:none;">
                <button class="pill sm outline ${STATE.showChatConfig ? "selected" : ""}" onclick="STATE.showChatConfig=!STATE.showChatConfig; STATE.showChatPaste=false; STATE.showChatDistill=false; STATE.showChatImportMenu=false; renderChannels();">设置</button>
                <div class="pop-wrap">
                  <button class="pill sm primary" onclick="STATE.showChatImportMenu=!STATE.showChatImportMenu; renderChannels();">+ 操作 ▾</button>
                  ${importMenuHtml}
                </div>
                <input id="chatFileInput" type="file" accept=".json,.jsonl,.csv,.txt,.md,.html,.htm,.zip" style="display:none;" onchange="uploadChatExport(this)" />
              </div>
            </div>
            ${hasMultiSurface ? `
              <div class="sub-seg" style="width:100%;display:grid;grid-template-columns:repeat(4,1fr);">
                <button class="${surf === "chat" ? "on" : ""}" onclick="setConnectorSurface('chat')">${esc(lbls.chat || "会话")} ${sessions.length}</button>
                <button class="${surf === "moments" ? "on" : ""}" onclick="setConnectorSurface('moments')">${esc(lbls.moments || "动态")}${wfCnt.moments ? ` ${wfCnt.moments}` : ""}</button>
                <button class="${surf === "articles" ? "on" : ""}" onclick="setConnectorSurface('articles')">${esc(lbls.articles || "文章")}${wfCnt.articles ? ` ${wfCnt.articles}` : ""}</button>
                <button class="${surf === "other" ? "on" : ""}" onclick="setConnectorSurface('other')">${esc(lbls.other || "其他")}${otherCnt ? ` ${otherCnt}` : ""}</button>
              </div>
            ` : ""}
            <input type="text" style="width:100%;height:29px;font-size:12px;" value="${esc(STATE.sessionQuery)}" oninput="setSessionQuery(this.value)" placeholder="搜索会话、标题或正文…" />
            <div class="sub-seg" style="width:100%;display:grid;grid-template-columns:repeat(3,1fr);">
              <button class="${STATE.sessionFilter === "all" ? "on" : ""}" onclick="setSessionFilter('all')">全部${surf === "chat" ? ` ${sessions.length}` : ""}</button>
              <button class="${STATE.sessionFilter === "local_only" ? "on" : ""}" onclick="setSessionFilter('local_only')">仅本机${surf === "chat" ? ` ${localCount}` : ""}</button>
              <button class="${STATE.sessionFilter === "shareable" ? "on" : ""}" onclick="setSessionFilter('shareable')">已放行${surf === "chat" ? ` ${allowedCount}` : ""}</button>
            </div>
            ${surf === "chat" ? `
              <div style="display:flex;align-items:center;justify-content:space-between;gap:5px;">
                <button class="pill sm outline ${STATE.batchMode ? "selected" : ""}" style="flex:1;" onclick="toggleBatchMode()">${STATE.batchMode ? "退出批量" : "批量管理"}</button>
                <button class="pill sm outline" style="flex:1;" onclick="runConnectorDedupe('${esc(activeCh.source)}')">去重清理</button>
                <button class="pill sm outline ${STATE.showChatDistill ? "selected" : ""}" style="flex:1;" onclick="openConnectorDistill('${esc(activeCh.source)}', 'all', 14)">✦ 提炼</button>
              </div>
              ${STATE.batchMode ? (() => {
                const selCount = Object.values(STATE.batchSelectedIds || {}).filter(Boolean).length;
                return `
                  <div style="padding:8px 9px;border-radius:10px;background:var(--card-2);border:1px solid var(--line);display:flex;flex-direction:column;gap:6px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;font-size:11px;color:var(--muted);">
                      <span>已选 <strong>${selCount}</strong> 个会话</span>
                      <div style="display:flex;gap:6px;">
                        <button style="font-size:11px;color:var(--accent);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'visible')">全选当前</button>
                        <button style="font-size:11px;color:var(--accent);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'groups')">仅选群聊</button>
                        <button style="font-size:11px;color:var(--muted);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'none')">清空</button>
                      </div>
                    </div>
                    <input id="batchProjectInput" type="text" style="width:100%;height:26px;font-size:11.5px;" value="${esc(STATE.batchProject || "")}" oninput="STATE.batchProject=this.value" placeholder="批量绑定项目（可选，留空保持不变）" />
                    <div style="display:flex;gap:5px;">
                      <button class="pill sm primary" style="flex:1;" ${selCount ? "" : "disabled"} onclick="applyBatchChatAllow(true)">放行给 Agent</button>
                      <button class="pill sm outline" style="flex:1;" ${selCount ? "" : "disabled"} onclick="applyBatchChatAllow(false)">锁回仅本机</button>
                    </div>
                  </div>`;
              })() : ""}
            ` : ""}
          </div>
          <div class="mid-scroll" id="wxMidList">${midListHtml}</div>
        </div>
        <div class="detail-col">${rightHtml}</div>
      </div>
    `;
  } else if (selSrc === "browser") {
    const recent = STATE.browserRecent || [];
    const selItem = recent.find(x => x.id === STATE.selectedBrowserId) || recent[0] || null;
    const browserProfileRows = profiles.map(p => `
      <div class="row" style="min-height:48px;">
        <div class="row-ic ${p.readable ? "ok" : "amber"}">${channelIconSvg("browser")}</div>
        <div class="row-who">
          <div class="row-title">${esc(p.browser)} <span class="chip mono">${esc(p.profile)}</span> ${p.bookmarks_available ? `<span class="chip">书签</span>` : ""}</div>
          <div class="row-sub" title="${esc(p.path)}"><span class="sub-txt">${esc(p.readable ? p.path : (p.error || p.path))}</span></div>
        </div>
        <div class="row-right"><span class="chip ${p.readable ? "ok" : "amber"}">${p.readable ? "自动同步中" : "需磁盘权限"}</span></div>
      </div>`).join("");

    el.innerHTML = `
      <div class="split-pane">
        <div class="mid-col">
          <div class="mid-head">
            <div class="mid-head-top">
              <span class="mid-title">浏览器阅读</span>
              <div style="display:flex;gap:5px;">
                <button class="pill sm outline" onclick="loadBrowserRecent()">刷新</button>
                <button class="pill sm primary" onclick="triggerChannelSync('browser', this)">同步</button>
              </div>
            </div>
            <div style="font-size:11.5px;color:var(--muted);">${browserDoc.readable_profiles || 0} 个档案可读 · ${bBreak.mv3_connected ? "MV3 扩展已连入" : "历史无锁同步中"}</div>
          </div>
          <div class="mid-scroll">
            ${recent.length ? recent.map(it => {
              const on = selItem && selItem.id === it.id;
              return `<button class="mid-item ${on ? "on" : ""}" style="flex-direction:column;align-items:flex-start;gap:3px;" onclick="STATE.selectedBrowserId='${esc(it.id)}'; renderChannels();">
                <div style="font-size:12.5px;font-weight:600;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc(it.title || it.url)}</div>
                <div style="font-size:11px;color:var(--muted);width:100%;display:flex;justify-content:space-between;gap:6px;">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.domain || it.browser || it.kind)}</span>
                  <span class="mono" style="flex:none;">${esc(it.kind)}</span>
                </div>
              </button>`;
            }).join("") : `<div class="empty" style="padding:36px 16px;"><strong>正在加载最近浏览</strong>或点击上方「刷新」查看。</div>`}
          </div>
        </div>

        <div class="detail-col">
          <div class="detail-head">
            <div>
              <div style="font-size:15px;font-weight:650;">Read for Agent · 浏览器通道</div>
              <div style="font-size:12px;color:var(--muted);margin-top:2px;">无锁同步多浏览器历史、书签与搜索意图；加载扩展可追加正文与划词</div>
            </div>
            <button class="pill sm outline ${STATE.showBrowserPanel ? "selected" : ""}" onclick="STATE.showBrowserPanel=!STATE.showBrowserPanel; renderChannels();">${STATE.showBrowserPanel ? "收起规则" : "过滤规则"}</button>
          </div>
          <div class="detail-scroll">
            <div style="max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
              <div class="mini-stats">
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.page_visit || 0)}</div><div class="mini-stat-l">浏览访问</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum((bKinds.page_read || 0) + (bKinds.page_pin || 0) + (bKinds.excerpt || 0))}</div><div class="mini-stat-l">正文与摘录</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.bookmark || 0)}</div><div class="mini-stat-l">书签</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.search_query || 0)}</div><div class="mini-stat-l">搜索词</div></div>
              </div>

              ${selItem ? `
                <div class="list">
                  <div class="list-pad">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
                      <span class="chip">${esc(selItem.browser || selItem.kind)} · ${esc(privacyLabel(selItem.privacy_tier))}</span>
                      ${selItem.url ? `<a href="${esc(selItem.url)}" target="_blank" class="pill sm outline" style="text-decoration:none;">打开原网页 ↗</a>` : ""}
                    </div>
                    <div style="font-size:14.5px;font-weight:650;">${esc(selItem.title || selItem.url)}</div>
                    <div class="mono" style="font-size:11.5px;color:var(--muted);margin-top:3px;word-break:break-all;">${esc(selItem.url || "")}</div>
                    ${selItem.snippet ? `<div style="margin-top:10px;padding:10px 12px;border-radius:9px;background:var(--card-2);font-size:12.5px;line-height:1.6;color:var(--fg-2);">${esc(selItem.snippet)}</div>` : ""}
                  </div>
                </div>` : ""}

              ${STATE.showBrowserPanel ? `
                <div class="list">
                  <div class="list-pad">
                    <div style="font-size:13px;font-weight:600;margin-bottom:10px;">域名隐私与过滤规则</div>
                    <div class="grid-2" style="margin-bottom:10px;">
                      <div>
                        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px;">屏蔽域名（永不采集）</div>
                        <input id="brBlocked" type="text" style="width:100%;" value="${esc((bCfg.blocked_domains || []).join(", "))}" placeholder="example.com, internal.corp" />
                      </div>
                      <div>
                        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px;">仅本机域名（local_only）</div>
                        <input id="brLocalOnly" type="text" style="width:100%;" value="${esc((bCfg.local_only_domains || []).join(", "))}" placeholder="mail.company.com" />
                      </div>
                    </div>
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
                      <div style="display:flex;align-items:center;gap:14px;font-size:12.5px;">
                        <label style="display:flex;align-items:center;gap:5px;"><input id="brSyncBm" type="checkbox" ${bCfg.sync_bookmarks !== false ? "checked" : ""} /> 同步书签</label>
                        <label style="display:flex;align-items:center;gap:5px;"><input id="brSyncSearch" type="checkbox" ${bCfg.sync_search_queries !== false ? "checked" : ""} /> 抽取搜索词</label>
                      </div>
                      <button class="pill sm primary" onclick="saveBrowserConfig()">保存规则</button>
                    </div>
                  </div>
                </div>` : ""}

              ${extPath && !bBreak.mv3_connected ? `
                <div class="list">
                  <div class="list-pad" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
                    <div>
                      <div style="font-size:13px;font-weight:600;">加载 MV3 扩展以捕获网页正文</div>
                      <div style="font-size:12px;color:var(--muted);margin-top:2px;">在浏览器打开 <code>chrome://extensions</code> → 开发者模式 → 加载已解压扩展</div>
                    </div>
                    <button class="pill sm" onclick="copyTextVal(${esc(JSON.stringify(extPath))}, '已复制扩展目录路径')">复制扩展路径</button>
                  </div>
                </div>` : ""}

              <div class="list">${browserProfileRows || `<div class="empty">未发现本地浏览器档案</div>`}</div>
            </div>
          </div>
        </div>
      </div>
    `;
  } else if (activeCh) {
    const cnt = activeCh.counts || { total: 0, shareable: 0, local_only: 0 };
    const canSync = activeCh.collector_name && ["clipcontext", "window"].includes(activeCh.collector_name);
    el.innerHTML = `
      <div style="flex:1;overflow-y:auto;">
        <div class="canvas-pad" style="display:flex;flex-direction:column;gap:14px;">
          <div class="hero-card">
            <div>
              <div class="hero-title">
                <span>${esc(channelDisplayName(activeCh))}</span>
                <span class="chip ${cnt.total > 0 ? "ok" : ""}">${cnt.total > 0 ? "运行中" : (isReserved(activeCh) ? "已预留" : "待接入")}</span>
              </div>
              <div class="hero-desc">${esc(activeCh.description)}</div>
            </div>
            <div class="hero-actions">
              ${canSync ? `<button class="pill primary" onclick="triggerChannelSync('${esc(activeCh.collector_name)}', this)">立即同步</button>` : `<span class="chip">${isReserved(activeCh) ? "预留通道" : "自动维护"}</span>`}
            </div>
          </div>

          <div class="mini-stats" style="grid-template-columns:repeat(3,minmax(0,1fr));">
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.total)}</div><div class="mini-stat-l">累计事件</div></div>
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.shareable)}</div><div class="mini-stat-l">已授权 Agent</div></div>
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.local_only)}</div><div class="mini-stat-l">仅本机私密</div></div>
          </div>

          <div class="list">
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:560;">默认隐私边界</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">该来源新采入的事件默认按此策略存放</div>
              </div>
              <span class="chip ${activeCh.default_privacy === "local_only" ? "amber" : "ok"}">${esc(privacyLabel(activeCh.default_privacy))}</span>
            </div>
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:560;">来源标识</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">供命令行与 MCP 检索按 source 精确过滤</div>
              </div>
              <span class="chip mono">${esc(activeCh.source)}</span>
            </div>
          </div>
        </div>
      </div>
    `;
  }
}

function togglePlannedChannels() {
  STATE.showPlannedChannels = !STATE.showPlannedChannels;
  renderSidebar();
}

async function toggleBrowserPanel() {
  STATE.showBrowserPanel = !STATE.showBrowserPanel;
  renderChannels();
  if (STATE.showBrowserPanel) await loadBrowserRecent();
}

async function loadBrowserRecent() {
  try {
    const res = await fetch("/api/channels/browser/recent?limit=12").then(r => r.json());
    STATE.browserRecent = res.items || [];
    renderChannels();
  } catch (e) {
    showToast(`加载浏览器记录失败: ${e}`);
  }
}

async function saveBrowserConfig() {
  const splitCsv = v => String(v || "").split(/[,，\n]/).map(x => x.trim()).filter(Boolean);
  const body = {
    blocked_domains: splitCsv(document.getElementById("brBlocked")?.value),
    local_only_domains: splitCsv(document.getElementById("brLocalOnly")?.value),
    disabled_browsers: ((STATE.channels || {}).browser_config || {}).disabled_browsers || [],
    sync_bookmarks: Boolean(document.getElementById("brSyncBm")?.checked),
    sync_search_queries: Boolean(document.getElementById("brSyncSearch")?.checked),
    min_dwell_ms: Number(((STATE.channels || {}).browser_config || {}).min_dwell_ms || 5000),
  };
  const r = await fetch("/api/channels/browser/config", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  if (!r.ok) { showToast("保存失败"); return; }
  await loadChannels();
  showToast("浏览器采集与隐私规则已保存");
}

function copyTextVal(val, msg) {
  navigator.clipboard.writeText(String(val || "")).then(() => showToast(msg || "已复制")).catch(() => showToast("复制失败"));
}

async function triggerChannelSync(collector, btnEl) {
  if (btnEl) { btnEl.disabled = true; btnEl.textContent = "同步中…"; }
  try {
    const res = await fetch("/api/channels/sync", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ collector, since_days: 14.0 }),
    }).then(r => r.json());
    const rep = res.report || {};
    await loadChannels();
    showToast(`${collector} 同步完成 · 新增 ${rep.created || 0} 条，已有 ${rep.existing || 0} 条`);
  } catch (e) {
    showToast(`同步失败: ${e}`);
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = "立即同步"; }
  }
}

async function uploadChatExport(input) {
  if (!input || !input.files || !input.files.length) return;
  const file = input.files[0];
  showToast(`正在导入 ${file.name}…`);
  try {
    let payload = { filename: file.name };
    if (file.name.toLowerCase().endsWith(".zip")) {
      const dataUrl = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(String(fr.result || ""));
        fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
        fr.readAsDataURL(file);
      });
      payload.content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    } else {
      payload.content = await file.text();
    }
    const r = await fetch("/api/channels/chat/upload", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const res = await r.json().catch(() => ({}));
    if (!r.ok) { showToast(`导入失败: ${res.detail || r.status}`); return; }
    const rep = res.report || {};
    await loadChannels();
    showToast(`导入完成 · 新增 ${rep.created || 0} 条（默认 local_only）`);
  } finally {
    input.value = "";
  }
}

async function submitConnectorPaste() {
  const text = document.getElementById("wxPasteText")?.value || "";
  const session_name = document.getElementById("wxPasteName")?.value?.trim() || null;
  const project = document.getElementById("wxPasteProj")?.value?.trim() || null;
  const allow_immediately = Boolean(document.getElementById("wxPasteAllow")?.checked);
  if (!text.trim()) { showToast("请先粘贴聊天记录文本"); return; }
  const r = await fetch("/api/channels/chat/paste", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ text, session_name, project, allow_immediately }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "解析失败"); return; }
  STATE.showChatPaste = false;
  await loadChannels();
  showToast(`已导入「${res.session_name}」· 新增 ${res.created || 0} 条（${privacyLabel(res.privacy_tier)}）`);
}

async function savePluginDynamicConfig(pluginId) {
  const form = document.getElementById("pluginDynCfgForm");
  if (!form) return;
  const config = {};
  form.querySelectorAll("[data-plkey]").forEach(inp => {
    const key = inp.getAttribute("data-plkey");
    const typ = inp.getAttribute("data-pltype");
    if (!key) return;
    if (typ === "boolean") {
      config[key] = Boolean(inp.checked);
    } else if (typ === "string_list") {
      config[key] = String(inp.value || "").split(/[,，\n]/).map(x => x.trim()).filter(Boolean);
    } else if (typ === "text") {
      config[key] = String(inp.value || "").split("\n").map(x => x.trim()).filter(Boolean);
    } else {
      config[key] = String(inp.value || "").trim();
    }
  });
  const r = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/config`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ config }),
  });
  if (!r.ok) { showToast("保存插件配置失败"); return; }
  STATE.showChatConfig = false;
  await reloadAll(false);
  showToast("连接器配置已保存（实时生效）");
}

async function previewChatSession(sessionId) {
  if (STATE.previewSessionId === sessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
    if (STATE.mergeSessionId === sessionId) STATE.mergeSessionId = null;
    renderChannels();
    return;
  }
  if (STATE.mergeSessionId && STATE.mergeSessionId !== sessionId) {
    STATE.mergeSessionId = null;
  }
  const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}/messages?limit=25`).then(r => r.json());
  STATE.previewSessionId = sessionId;
  STATE.previewMessages = res.items || [];
  renderChannels();
}

async function deleteChatSession(sessionId, sessionName) {
  if (!confirm(`确定删除会话「${sessionName}」的所有已导入消息并撤回放行？`)) return;
  const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}`, { method: "DELETE" }).then(r => r.json());
  if (STATE.previewSessionId === sessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
  }
  await loadChannels();
  showToast(`已删除「${sessionName}」共 ${res.deleted_messages || 0} 条消息`);
}

function toggleMergeChatSession(sessionId) {
  STATE.mergeSessionId = (!sessionId || STATE.mergeSessionId === sessionId) ? null : sessionId;
  renderChannels();
}

async function confirmMergeChatSession(sourceSessionId, selectId, displayInputId) {
  const targetSessionId = document.getElementById(selectId)?.value;
  const displayName = document.getElementById(displayInputId)?.value?.trim() || null;
  if (!targetSessionId || targetSessionId === sourceSessionId) return;
  const res = await fetch("/api/channels/chat/merge", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      source_session_id: sourceSessionId,
      target_session_id: targetSessionId,
      display_name: displayName,
    }),
  }).then(r => r.json());
  STATE.mergeSessionId = null;
  if (STATE.previewSessionId === sourceSessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
  }
  await loadChannels();
  showToast(`已合并 ${res.moved_messages || 0} 条消息（去重 ${res.deduped_messages || 0} 条），后续将自动归入「${res.display_name || targetSessionId}」`);
}

async function toggleChatAllow(sessionId, allow, projInputId) {
  const inputEl = document.getElementById(projInputId);
  const existingProj = (((STATE.channels || {}).chat_allowlist || {}).project_map || {})[sessionId] || null;
  const project = inputEl ? (inputEl.value.trim() || null) : existingProj;
  await fetch("/api/channels/chat/allowlist", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ session_id: sessionId, allow, project, tier: "shareable" }),
  });
  await loadChannels();
  showToast(allow ? "已放行该会话给 Agent（同步刷新 Episode 权限）" : "已切回仅本机私密");
}

function toggleBatchMode() {
  STATE.batchMode = !STATE.batchMode;
  if (!STATE.batchMode) STATE.batchSelectedIds = {};
  renderChannels();
}

function toggleBatchSession(sessionId) {
  if (!STATE.batchSelectedIds) STATE.batchSelectedIds = {};
  STATE.batchSelectedIds[sessionId] = !STATE.batchSelectedIds[sessionId];
  renderChannels();
}

function batchSelectPreset(source, preset) {
  const data = STATE.channels || {};
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const q = (STATE.sessionQuery || "").trim().toLowerCase();
  const list = (data.im_sessions || []).filter(s => (!source || s.source === source)).filter(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    if (STATE.sessionFilter === "local_only" && allowed) return false;
    if (STATE.sessionFilter === "shareable" && !allowed) return false;
    if (q) {
      const hay = `${s.session_name || ""} ${pmap[s.session_id] || s.project || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const next = {};
  if (preset === "visible") {
    list.forEach(s => { next[s.session_id] = true; });
  } else if (preset === "groups") {
    list.filter(s => s.is_group).forEach(s => { next[s.session_id] = true; });
  }
  STATE.batchSelectedIds = next;
  renderChannels();
}

async function applyBatchChatAllow(allow) {
  const ids = Object.entries(STATE.batchSelectedIds || {}).filter(([, v]) => Boolean(v)).map(([k]) => k);
  if (!ids.length) { showToast("请先勾选至少一个会话"); return; }
  const proj = String(document.getElementById("batchProjectInput")?.value ?? STATE.batchProject ?? "").trim() || null;
  const r = await fetch("/api/channels/chat/batch-allow", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      session_ids: ids,
      allow,
      tier: allow ? "shareable" : "local_only",
      project: proj,
    }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "批量更新失败"); return; }
  STATE.batchSelectedIds = {};
  STATE.batchMode = false;
  await loadChannels();
  showToast(`${allow ? "已批量放行" : "已批量锁回本机"} ${res.updated_sessions || ids.length} 个会话（同步更新 ${fmtNum(res.updated_messages || 0)} 条消息）`);
}

async function runConnectorDedupe(source) {
  showToast("正在扫描并折叠跨通道重复消息…");
  const r = await fetch("/api/channels/chat/dedupe", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ source: source || null, window_minutes: 60, dry_run: false }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "去重清理失败"); return; }
  await loadChannels();
  if (STATE.previewSessionId) openPluginSession(STATE.previewSessionId);
  if ((res.deleted || 0) > 0) {
    showToast(`去重完成 · 折叠 ${fmtNum(res.deleted)} 条重复消息（涉及 ${res.sessions_cleaned || 0} 个会话）`);
  } else {
    showToast(`已扫描 ${fmtNum(res.scanned || 0)} 条消息，未发现重复回声`);
  }
}

async function openConnectorDistill(source, scope, days) {
  STATE.showChatDistill = true;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.distillScope = scope || "session";
  STATE.distillDays = Number(days || 14);
  renderChannels();
  await loadConnectorDistillCandidates(source);
}

async function loadConnectorDistillCandidates(source) {
  STATE.distillLoading = true;
  renderChannels();
  try {
    const params = new URLSearchParams({ days: String(STATE.distillDays || 14), limit: "35" });
    if (source) params.set("source", source);
    if (STATE.distillScope !== "all" && STATE.previewSessionId) {
      params.set("session_id", STATE.previewSessionId);
    }
    const res = await fetch("/api/channels/chat/candidates?" + params.toString()).then(r => r.json());
    STATE.distillData = res;
    const checked = {};
    (res.items || []).slice(0, 6).forEach(it => { checked[it.raw_id] = true; });
    STATE.distillChecked = checked;
  } catch (e) {
    showToast(`扫描高信号候选失败: ${e}`);
  } finally {
    STATE.distillLoading = false;
    renderChannels();
  }
}

function toggleDistillItem(rawId) {
  if (!STATE.distillChecked) STATE.distillChecked = {};
  STATE.distillChecked[rawId] = !STATE.distillChecked[rawId];
  renderChannels();
}

function distillSelectAll(on) {
  const next = {};
  if (on) {
    ((STATE.distillData || {}).items || []).forEach(it => { next[it.raw_id] = true; });
  }
  STATE.distillChecked = next;
  renderChannels();
}

async function commitDistilledMemories(source) {
  const items = (STATE.distillData || {}).items || [];
  const checked = STATE.distillChecked || {};
  const payloadItems = [];
  items.forEach((it, idx) => {
    if (!checked[it.raw_id]) return;
    const cid = `dst_${idx}`;
    const title = (document.getElementById(`${cid}_title`)?.value || it.title || "").trim();
    const body = (document.getElementById(`${cid}_body`)?.value || it.body || "").trim();
    const target_type = document.getElementById(`${cid}_kind`)?.value || it.target_type || "fact";
    const project = (document.getElementById(`${cid}_proj`)?.value || "").trim() || null;
    const scope = document.getElementById(`${cid}_scope`)?.value || (project ? "project" : "global");
    const privacy_tier = document.getElementById(`${cid}_priv`)?.value || "shareable";
    if (!title || !body) return;
    payloadItems.push({
      target_type,
      title,
      body,
      evidence_ids: it.evidence_ids || [it.raw_id],
      scope,
      project,
      privacy_tier,
      tags: ["chat-distilled"],
    });
  });
  if (!payloadItems.length) { showToast("请先勾选至少一条候选记忆"); return; }
  const r = await fetch("/api/channels/chat/distill", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ items: payloadItems, mark_episodes_curated: true }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "沉淀失败"); return; }
  showToast(`已沉淀 ${res.created_count || 0} 条记忆并归档 ${res.curated_episodes || 0} 个情景（已同步至今天时间流与 MCP）`);
  await loadTimeline();
  await loadConnectorDistillCandidates(source);
}

function copyDistillPromptForAgent(productName, sessionName) {
  const items = (STATE.distillData || {}).items || [];
  const msgs = STATE.previewMessages || [];
  const lines = items.length
    ? items.slice(0, 20).map(it => `- [${it.kind_label}] (${it.session_name} · ${it.actor} · evidence_id=${it.raw_id}) ${it.raw_text}`)
    : msgs.slice(-25).map(m => `- (${m.actor === "self" ? "我" : (m.actor || "对方")} · evidence_id=${m.id}) ${m.text}`);
  if (!lines.length) { showToast("当前暂无可整理的对话内容"); return; }
  const header = `请帮我整理以下来自「${sessionName || productName}」的本地对话线索，提炼出真正长期有效的决策（decision）、待办承诺（commitment）、工作流（workflow）与关键事实（fact），并通过 Raw Memory MCP 写入记忆库（务必保留对应 evidence_id）：\n\n`;
  copyTextVal(header + lines.join("\n"), "已复制深度整理提示词与原始证据清单到剪贴板");
}

// ==================== View 2: Vault (Magpie Masking + Providers aesthetic) ====================
async function loadVault() {
  STATE.vault = await fetch("/api/vault/status").then(r => r.json());
  renderVault();
  if (STATE.vault.unlocked) await loadAutofillPreview();
}

function renderVault() {
  const el = document.getElementById("tab-vault");
  const v = STATE.vault;
  if (!v) { el.innerHTML = `<div class="list"><div class="empty">加载加密资料库中…</div></div>`; return; }

  if (!v.initialized || !v.unlocked) {
    const mode = v.initialized ? "unlock" : "init";
    el.innerHTML = `
      <div class="lead">
        <span>本人与合伙人身份信息、营业执照原件、多手机号/邮箱/住址均逐条 <strong>AES-256-GCM</strong> 加密存放于本机独立 Vault。</span>
      </div>
      <div class="list" style="max-width:460px;margin:28px auto;">
        <div class="list-pad" style="padding:24px 22px;">
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px;">
            <div class="row-ic accent">${channelIconSvg("vault")}</div>
            <div>
              <div class="row-title">${v.initialized ? "解锁本地加密资料库" : "初始化 Vault for Agent"}</div>
              <div class="row-sub">口令仅驻留进程内存 · 绝不写入磁盘或 Git</div>
            </div>
          </div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:14px;">
            存储路径：<code>${esc(v.vault_path)}</code>
          </div>
          <div style="display:flex;gap:8px;">
            <input id="vaultPw" type="password" style="flex:1;height:34px;" placeholder="${v.initialized ? "输入主口令解锁" : "设置一个主口令（请妥善牢记）"}" onkeydown="if(event.key==='Enter') vaultAuth('${mode}')" />
            <button class="pill primary" style="height:34px;padding:0 14px;" onclick="vaultAuth('${mode}')">${v.initialized ? "解锁" : "初始化"}</button>
          </div>
          <div id="vaultAuthErr" style="margin-top:8px;font-size:12px;color:var(--red);"></div>
        </div>
      </div>
    `;
    return;
  }

  const subjects = v.subjects || [];
  const subjOpts = Array.from(new Set(["self", ...subjects.map(s => s.subject_id)]));
  if (!subjOpts.includes(STATE.vaultSubject)) STATE.vaultSubject = subjOpts[0];
  const recs = v.records || [];
  const showForm = STATE.showVaultForm || recs.length === 0;

  const recRows = recs.map(r => {
    const atts = (r.attachments || []).map(a => {
      const url = `/api/vault/attachment/${encodeURIComponent(a.id)}`;
      const isImg = String(a.mime_type || "").startsWith("image/");
      const isPdf = String(a.mime_type || "") === "application/pdf";
      const kb = Math.max(1, Math.round(a.byte_size / 1024));
      if (isImg || isPdf) {
        return `<button class="chip accent" style="cursor:pointer;" onclick="openPreviewModal(${esc(JSON.stringify(url))}, ${esc(JSON.stringify(a.filename))}, ${esc(JSON.stringify(a.mime_type))})">${esc(a.filename)} · ${kb}KB</button>`;
      }
      return `<a href="${url}" target="_blank" class="chip accent" style="text-decoration:none;">${esc(a.filename)} · ${kb}KB</a>`;
    }).join("");
    return `<div class="row">
      <div class="row-ic accent">${channelIconSvg("vault")}</div>
      <div class="row-who">
        <div class="row-title">${esc(r.label)} <span class="chip mono">${esc(r.subject_id)}</span> <span class="chip">${esc(r.kind)}</span></div>
        <div class="row-sub wrap">${atts || "暂无加密原件附件（可上传身份证/营业执照扫描件）"}</div>
      </div>
      <div class="row-right">
        <label class="pill sm" style="cursor:pointer;">+ 上传原件<input type="file" style="display:none;" onchange="uploadVaultAtt('${esc(r.id)}', this)" /></label>
        <button class="pill sm danger" onclick="deleteVaultRec('${esc(r.id)}')">删除</button>
      </div>
    </div>`;
  }).join("");

  el.innerHTML = `
    <div class="lead">
      <span>支持同一主体维护多个电话/邮箱/住址，并自动把身份证与营业执照聚合进下方一键填表视图。</span>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <button class="pill sm outline" onclick="syncVaultReceipts()">同步脱敏指针</button>
        <button class="pill sm ${showForm ? "accent" : "primary"}" onclick="toggleVaultForm()">${showForm ? "收起录入面板" : "+ 录入资料"}</button>
        <button class="pill sm outline" onclick="vaultLock()">锁定</button>
      </div>
    </div>

    ${showForm ? `
    <div class="list">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
          <strong style="font-size:13px;">新增实体档案 / 证件 / 营业执照</strong>
          <select id="vFormKind" class="pill-sel" onchange="renderVaultFormFields()">
            <option value="person_profile">个人 / 合伙人基础资料（多电话/邮箱/地址）</option>
            <option value="identity_doc">身份证 / 护照（18位自动抽生日性别）</option>
            <option value="business_license">营业执照（可附加密原件）</option>
            <option value="company_entity">企业实体档案</option>
            <option value="api_key">API Key / 凭据</option>
          </select>
        </div>
        <div class="grid-2" style="margin-bottom:8px;">
          <input id="vSubj" type="text" value="${esc(STATE.vaultSubject)}" placeholder="主体 ID：self / partner:name / company:rawmemory" />
          <input id="vLabel" type="text" placeholder="记录名称（如：本人档案 / 营业执照正本）" />
        </div>
        <div id="vFormFields"></div>
        <div style="margin-top:10px;display:flex;justify-content:flex-end;gap:8px;">
          ${recs.length > 0 ? `<button class="pill outline" onclick="toggleVaultForm()">取消</button>` : ""}
          <button class="pill primary" onclick="saveVaultForm()">加密保存</button>
        </div>
      </div>
    </div>` : ""}

    <div class="sec-head">
      <div class="sub-seg">
        ${subjOpts.map(s => `<button class="${s === STATE.vaultSubject ? "on" : ""}" onclick="selectVaultSubject('${esc(s)}')">${esc(s)}</button>`).join("")}
      </div>
      <div style="display:flex;align-items:center;gap:8px;">
        <span style="font-size:12px;color:var(--muted);">明文显示</span>
        <button class="switch ${!STATE.vaultMasked ? "on" : ""}" role="switch" aria-checked="${!STATE.vaultMasked}" onclick="STATE.vaultMasked=!STATE.vaultMasked; renderVault(); loadAutofillPreview();"></button>
      </div>
    </div>

    <div class="list" id="autofillView">
      <div class="empty">加载填表视图中…</div>
    </div>

    <div class="sec-head">
      <span class="sec-title">已加密存储记录与扫描原件（${recs.length}）</span>
    </div>
    <div class="list">
      ${recRows || `<div class="empty"><strong>尚未录入任何加密记录</strong>先在上方录入一份本人基础资料、合伙人信息或营业执照。</div>`}
    </div>
  `;
  if (showForm) renderVaultFormFields();
}

function toggleVaultForm() {
  STATE.showVaultForm = !STATE.showVaultForm;
  renderVault();
  if (STATE.vault?.unlocked) loadAutofillPreview();
}

function selectVaultSubject(s) {
  STATE.vaultSubject = s;
  renderVault();
  loadAutofillPreview();
}

function renderVaultFormFields() {
  const kind = document.getElementById("vFormKind")?.value || "person_profile";
  const box = document.getElementById("vFormFields");
  if (!box) return;
  if (kind === "person_profile") {
    box.innerHTML = `
      <div class="grid-2">
        <input id="vf_full_name" type="text" placeholder="姓名（中文）" />
        <input id="vf_legal_name_en" type="text" placeholder="英文法定名 / 拼音" />
        <input id="vf_birth_date" type="text" placeholder="出生日期 YYYY-MM-DD" />
        <input id="vf_role_relation" type="text" placeholder="身份关系（本人 / 合伙人）" />
      </div>
      <div style="margin-top:8px;font-size:11.5px;color:var(--muted);">多个电话（每行一条：标签|号码，例如 <code>国内主力|13800138000</code>）</div>
      <textarea id="vf_phones" rows="2" style="width:100%;margin-top:4px;"></textarea>
      <div style="margin-top:6px;font-size:11.5px;color:var(--muted);">多个邮箱（每行一条：标签|邮箱）</div>
      <textarea id="vf_emails" rows="2" style="width:100%;margin-top:4px;"></textarea>
      <div style="margin-top:6px;font-size:11.5px;color:var(--muted);">多个住址（每行一条：标签|完整地址|邮编）</div>
      <textarea id="vf_addresses" rows="2" style="width:100%;margin-top:4px;"></textarea>
    `;
  } else if (kind === "identity_doc") {
    box.innerHTML = `
      <div class="grid-2">
        <select id="vf_doc_type"><option value="cn_id_card">中国居民身份证</option><option value="passport">护照</option><option value="hk_macau_pass">港澳通行证</option><option value="driver_license">驾照</option><option value="other">其他证件</option></select>
        <input id="vf_holder_name" type="text" placeholder="持证人姓名" />
        <input id="vf_doc_number" type="text" placeholder="证件号码（18位自动抽生日性别）" />
        <input id="vf_birth_date" type="text" placeholder="出生日期（身份证可留空自动解析）" />
        <input id="vf_issue_date" type="text" placeholder="签发日期" />
        <input id="vf_expiry_date" type="text" placeholder="有效期至" />
      </div>
      <input id="vf_address" type="text" style="width:100%;margin-top:8px;" placeholder="证件住址（如户籍地址）" />
    `;
  } else if (kind === "company_entity" || kind === "business_license") {
    box.innerHTML = `
      <div class="grid-2">
        <input id="vf_company_name" type="text" placeholder="企业全称" />
        <input id="vf_credit_code" type="text" placeholder="统一社会信用代码" />
        <input id="vf_legal_rep" type="text" placeholder="法定代表人" />
        <input id="vf_capital" type="text" placeholder="注册资本" />
        <input id="vf_established" type="text" placeholder="成立日期 YYYY-MM-DD" />
        <input id="vf_valid_until" type="text" placeholder="营业期限 / 长期" />
      </div>
      <input id="vf_reg_addr" type="text" style="width:100%;margin-top:8px;" placeholder="注册地址" />
      <input id="vf_scope" type="text" style="width:100%;margin-top:8px;" placeholder="经营范围（选填）" />
    `;
  } else {
    box.innerHTML = `<input id="vf_secret_val" type="password" style="width:100%;" placeholder="输入密钥或凭据值" />`;
  }
}

function parseLines(raw, keys) {
  return String(raw || "").split("\n").map(l => l.trim()).filter(Boolean).map((line, idx) => {
    const parts = line.split("|").map(x => x.trim());
    const obj = { primary: idx === 0 };
    if (parts.length === 1) { obj[keys[0]] = "默认"; obj[keys[1]] = parts[0]; }
    else { keys.forEach((k, i) => { if (parts[i] !== undefined) obj[k] = parts[i]; }); }
    return obj;
  });
}

async function saveVaultForm() {
  const kind = document.getElementById("vFormKind").value;
  const subject_id = document.getElementById("vSubj").value.trim() || "self";
  const label = document.getElementById("vLabel").value.trim() || `${subject_id} · ${kind}`;
  let payload = {};
  const g = id => document.getElementById(id)?.value?.trim() || "";
  if (kind === "person_profile") {
    payload = {
      full_name: g("vf_full_name"), legal_name_en: g("vf_legal_name_en"),
      birth_date: g("vf_birth_date"), role_relation: g("vf_role_relation"),
      phones: parseLines(g("vf_phones"), ["label", "number"]),
      emails: parseLines(g("vf_emails"), ["label", "address"]),
      addresses: parseLines(g("vf_addresses"), ["label", "full_address", "postal_code"]),
    };
  } else if (kind === "identity_doc") {
    payload = {
      doc_type: g("vf_doc_type"), holder_name: g("vf_holder_name"), doc_number: g("vf_doc_number"),
      birth_date: g("vf_birth_date"), issue_date: g("vf_issue_date"), expiry_date: g("vf_expiry_date"),
      address: g("vf_address"),
    };
  } else if (kind === "company_entity" || kind === "business_license") {
    payload = {
      company_name: g("vf_company_name"), unified_social_credit_code: g("vf_credit_code"),
      legal_representative: g("vf_legal_rep"), registered_capital: g("vf_capital"),
      established_date: g("vf_established"), valid_until: g("vf_valid_until"),
      registered_address: g("vf_reg_addr"), business_scope: g("vf_scope"),
    };
  } else {
    payload = { value: g("vf_secret_val") };
  }
  const r = await fetch("/api/vault/record", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ kind, subject_id, label, payload }),
  });
  if (!r.ok) { showToast("保存失败: " + await r.text()); return; }
  STATE.vaultSubject = subject_id;
  STATE.showVaultForm = false;
  await loadVault();
  showToast(`已加密保存「${label}」`);
}

let _COPY_BUF = [];
function copyFieldIdx(idx, btn) {
  const val = _COPY_BUF[idx] ?? "";
  navigator.clipboard.writeText(val).then(() => {
    const prev = btn.textContent;
    btn.textContent = "已复制";
    setTimeout(() => { btn.textContent = prev; }, 1200);
    showToast(STATE.vaultMasked ? "已复制脱敏值（开启「明文显示」可复制原值）" : "已复制明文到剪贴板");
  }).catch(() => showToast("浏览器阻止了剪贴板写入"));
}

function openPreviewModal(url, filename, mimeType) {
  const modal = document.getElementById("previewModal");
  const title = document.getElementById("previewTitle");
  const link = document.getElementById("previewOpenLink");
  const body = document.getElementById("previewBody");
  if (!modal || !body) return;
  title.textContent = filename || "加密附件预览";
  link.href = url;
  if (String(mimeType || "").startsWith("image/")) {
    body.innerHTML = `<img src="${esc(url)}" alt="${esc(filename)}" />`;
  } else {
    body.innerHTML = `<iframe src="${esc(url)}" title="${esc(filename)}"></iframe>`;
  }
  modal.classList.remove("hidden");
}

function closePreviewModal() {
  const modal = document.getElementById("previewModal");
  const body = document.getElementById("previewBody");
  if (modal) modal.classList.add("hidden");
  if (body) body.innerHTML = "";
}

document.addEventListener("keydown", e => { if (e.key === "Escape") closePreviewModal(); });

async function loadAutofillPreview() {
  const box = document.getElementById("autofillView");
  if (!box || !STATE.vault?.unlocked) return;
  const res = await fetch(`/api/vault/autofill/${encodeURIComponent(STATE.vaultSubject)}?masked=${STATE.vaultMasked}`).then(r => r.json());
  const fieldLabels = {
    full_name: "姓名",
    legal_name_en: "英文法定名",
    nickname: "常用称呼",
    role_relation: "身份 / 关系",
    birth_date: "出生日期",
    gender: "性别",
    nationality: "国籍 / 民族",
    company_name: "企业全称",
    company_name_en: "英文企业名",
    unified_social_credit_code: "统一社会信用代码",
    company_type: "企业类型",
    legal_representative: "法定代表人",
    registered_capital: "注册资本",
    established_date: "成立日期",
    tax_id: "纳税人识别号",
    business_scope: "经营范围",
  };
  const docLabels = {
    cn_id_card: "居民身份证",
    passport: "护照",
    hk_macau_pass: "港澳通行证",
    driver_license: "驾驶证",
    business_license: "营业执照",
  };
  _COPY_BUF = [];
  const row = (tag, tagCls, val, copyVal, sub) => {
    const idx = _COPY_BUF.push(String(copyVal ?? val)) - 1;
    return `<div class="row" style="min-height:46px;">
      <div style="width:168px;flex:none;"><span class="chip ${tagCls}">${esc(tag)}</span></div>
      <div class="row-who" style="font-size:13px;font-variant-numeric:tabular-nums;word-break:break-all;">
        <div>${esc(val)}</div>
        ${sub ? `<div style="font-size:11.5px;color:var(--muted);margin-top:1px;">${esc(sub)}</div>` : ""}
      </div>
      <div class="row-right"><button class="pill sm" onclick="copyFieldIdx(${idx}, this)">复制</button></div>
    </div>`;
  };
  const rows = [];
  for (const [k, v] of Object.entries(res.basic_fields || {})) rows.push(row(fieldLabels[k] || k, "", v, v));
  for (const p of (res.phones || [])) {
    const val = `${p.country_code ? p.country_code + " " : ""}${p.number}`.trim();
    rows.push(row(`电话 · ${p.label}`, "accent", val, p.number, p.note || ""));
  }
  for (const e of (res.emails || [])) rows.push(row(`邮箱 · ${e.label}`, "accent", e.address, e.address, e.note || ""));
  for (const a of (res.addresses || [])) rows.push(row(`地址 · ${a.label}`, "", `${a.full_address} ${a.postal_code || ""}`.trim(), a.full_address));
  for (const d of (res.documents || [])) {
    const sub = [d.issuing_authority, d.issue_date && d.expiry_date ? `有效期 ${d.issue_date} ~ ${d.expiry_date}` : (d.expiry_date ? `有效至 ${d.expiry_date}` : "")].filter(Boolean).join(" · ");
    rows.push(row(docLabels[d.doc_type] || d.doc_type, "amber", d.doc_number, d.doc_number, sub));
  }
  for (const b of (res.bank_accounts || [])) {
    const sub = [b.bank_name, b.swift_code ? `SWIFT/ACH: ${b.swift_code}` : "", b.account_name ? `户名: ${b.account_name}` : ""].filter(Boolean).join(" · ");
    rows.push(row(`银行 · ${b.label}`, "ok", b.account_number, b.account_number, sub));
  }
  for (const [k, v] of Object.entries(res.custom_fields || {})) rows.push(row(k, "mono", v, v));
  box.innerHTML = rows.join("") || `<div class="empty">主体 <code>${esc(STATE.vaultSubject)}</code> 暂无可填表字段，点击右上角「+ 录入资料」添加。</div>`;
}

async function vaultAuth(mode) {
  const pw = document.getElementById("vaultPw")?.value || "";
  const err = document.getElementById("vaultAuthErr");
  const r = await fetch(`/api/vault/${mode}`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ passphrase: pw }),
  });
  if (!r.ok) { const j = await r.json().catch(() => ({})); if (err) err.textContent = j.detail || "口令错误"; return; }
  await loadVault();
  showToast(mode === "init" ? "加密资料库已初始化并解锁" : "资料库已解锁");
}

async function vaultLock() {
  await fetch("/api/vault/lock", { method: "POST" });
  await loadVault();
  showToast("资料库已锁定");
}

async function uploadVaultAtt(recordId, input) {
  if (!input.files || !input.files.length) return;
  const file = input.files[0];
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ""));
      fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
    const content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    const r = await fetch(`/api/vault/record/${encodeURIComponent(recordId)}/attach`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ filename: file.name, mime_type: file.type || "application/octet-stream", content_b64 }),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      showToast("加密上传失败: " + (j.detail || r.status));
      return;
    }
    await loadVault();
    showToast(`已加密保存原件 ${file.name}`);
  } finally {
    input.value = "";
  }
}

async function deleteVaultRec(recordId) {
  if (!confirm("确定删除该加密记录并擦除密文附件？")) return;
  await fetch(`/api/vault/record/${encodeURIComponent(recordId)}`, { method: "DELETE" });
  await loadVault();
  showToast("已删除加密记录");
}

async function syncVaultReceipts() {
  const res = await fetch("/api/vault/sync-receipts", { method: "POST" }).then(r => r.json());
  showToast(`脱敏指针已同步 · 新增 ${res.created || 0} 条，已有 ${res.existing || 0} 条`);
}

// ==================== View 3: Memory & Adjudication ====================
function renderExchangeBlock(q) {
  const win = q.exchange_window || [];
  if (win.length > 1) {
    return `<div class="exchange">${win.map(t => {
      const cls = t.role === "cited" ? "cited" : "";
      const tag = t.role === "cited" ? "命中证据" : (t.role === "prev_context" ? "上文" : "下文");
      return `<div class="turn ${cls}"><div class="turn-meta">${tag} · ${esc(t.raw_id)} · ${esc(t.actor)} (${esc(t.source)})</div>${esc(t.quote)}</div>`;
    }).join("")}</div>`;
  }
  return `<div class="exchange"><div class="turn cited"><div class="turn-meta">命中证据 · ${esc(q.raw_id)} · ${esc(q.actor)} (${esc(q.source)})</div>${esc(q.quote)}</div></div>`;
}

function renderMemory() {
  const el = document.getElementById("tab-memory");
  const ov = STATE.overview;
  if (!ov) { el.innerHTML = `<div class="list"><div class="empty">加载长期记忆中…</div></div>`; return; }
  const f = ov.fidelity || {};
  const a = ov.adjudications || {};
  const latest = a.latest_by_key || {};

  const statsHtml = `
    <div class="stat-strip">
      <div class="stat-cell">
        <div class="stat-num">${pct(f.avg_claim_support_rate)}</div>
        <div class="stat-lbl">Claim Support</div>
        <div class="stat-sub">${(f.total_claims_checked || 0) - (f.total_unsupported_claims || 0)}/${f.total_claims_checked || 0} claims verified</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${pct(f.durability_hygiene_rate)}</div>
        <div class="stat-lbl">Anti-Noise</div>
        <div class="stat-sub">${f.total_noise_flags || 0} noise flags</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${pct(f.avg_episode_signal_coverage)}</div>
        <div class="stat-lbl">Signal Coverage</div>
        <div class="stat-sub">${(f.episode_omissions || []).length} curated episodes</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${a.total_adjudicated || 0}</div>
        <div class="stat-lbl">Adjudicated</div>
        <div class="stat-sub">${a.query_feedback_count || 0} rated queries</div>
      </div>
    </div>
  `;

  const subBar = `
    <div class="lead">
      <div class="sub-seg">
        <button class="${STATE.memSub === "fidelity" ? "on" : ""}" onclick="STATE.memSub='fidelity'; renderMemory();">长期记忆与裁决 (${(f.items || []).length})</button>
        <button class="${STATE.memSub === "omissions" ? "on" : ""}" onclick="STATE.memSub='omissions'; renderMemory();">遗漏原话抽查 (${(f.episode_omissions || []).length})</button>
      </div>
      <span style="font-size:12px;color:var(--muted);">每条记忆均附 ±1 轮问答上下文窗口，便于人工复核</span>
    </div>
  `;

  let bodyHtml = "";
  if (STATE.memSub === "fidelity") {
    const verdicts = [
      ["accurate", "准确"],
      ["over_extrapolated", "脑补越权"],
      ["incomplete_citation", "缺引用"],
      ["wrong_supersession", "覆盖关系错"],
      ["noise", "噪声应删"],
    ];
    bodyHtml = (f.items || []).map(it => {
      const key = `${it.item_kind}:${it.item_id}`;
      const existing = latest[key];
      const cls = it.claim_support_rate >= 0.99 ? "ok" : (it.claim_support_rate >= 0.6 ? "amber" : "bad");
      const unsup = (it.unsupported_claims || []).map(c => `<span class="chip bad">未证实: ${esc(c)}</span>`).join("");
      const sup = (it.supported_claims || []).map(c => `<span class="chip ok">${esc(c)}</span>`).join("");
      const noiseChips = (it.noise_flags || []).map(fl => `<span class="chip amber">${esc(fl)}</span>`).join("");
      const quotes = (it.evidence_quotes || []).map(renderExchangeBlock).join("") || `<div class="exchange"><div class="turn">无非隐私引用摘录</div></div>`;
      const noteId = `note_${it.item_id}`;
      const btns = verdicts.map(([v, lbl]) =>
        `<button class="pill sm ${existing && existing.verdict === v ? "selected" : "outline"}" onclick="submitVerdict('${it.item_kind}','${esc(it.item_id)}','${v}','${noteId}','${esc(it.project || "")}','${esc(it.topic_or_title)}')">${lbl}</button>`
      ).join("");
      return `<div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong style="font-size:13.5px;">${esc(it.topic_or_title)}</strong>
            <span class="chip mono">${esc(it.item_kind)}:${esc(it.status)}</span>
            <span class="chip accent">${esc(it.project || "global")}</span>
          </div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            <span class="chip ${cls}">Support ${pct(it.claim_support_rate)}</span>
            ${noiseChips || `<span class="chip ok">Clean</span>`}
            ${existing ? `<span class="chip ok">已裁决: ${esc(existing.verdict)}</span>` : ""}
          </div>
        </div>
        <div class="split">
          <div class="pane">
            <div class="pane-h">压缩后的长期记忆</div>
            <div style="line-height:1.6;">${esc(it.statement)}</div>
            <div class="pill-row">${sup}${unsup}</div>
          </div>
          <div class="pane">
            <div class="pane-h">原始问答证据窗口 (${(it.evidence_ids || []).length})</div>
            ${quotes}
          </div>
        </div>
        <div class="act-bar">
          ${btns}
          <input id="${noteId}" class="note-in" type="text" value="${esc(existing ? existing.note : "")}" placeholder="写下纠偏备注或讨论" />
        </div>
      </div></div>`;
    }).join("") || `<div class="list"><div class="empty">当前范围暂无已整理的长期记忆。</div></div>`;
  } else {
    bodyHtml = (f.episode_omissions || []).map(ep => {
      const cls = ep.coverage_rate >= 0.85 ? "ok" : (ep.coverage_rate >= 0.5 ? "amber" : "bad");
      const turns = (ep.omitted_turns || []).map(t => {
        const key = `omitted_turn:${t.raw_id}`;
        const existing = latest[key];
        const noteId = `om_${t.raw_id}`;
        return `<div class="pane" style="margin-top:10px;">
          <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <span class="chip mono">${esc(t.raw_id)} · ${esc(t.source)}</span>
            ${existing ? `<span class="chip ok">已标记: ${esc(existing.verdict)}</span>` : ""}
          </div>
          ${renderExchangeBlock({ raw_id: t.raw_id, actor: "self", source: t.source, quote: t.quote || "(no quote)", exchange_window: t.exchange_window || [] })}
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px;">
            <button class="pill sm ${existing && existing.verdict === "must_capture" ? "selected" : "outline"}" onclick="submitVerdict('omitted_turn','${esc(t.raw_id)}','must_capture','${noteId}','${esc(ep.project||"")}','${esc(ep.title)}')">漏记了，需补入</button>
            <button class="pill sm ${existing && existing.verdict === "safe_to_skip" ? "selected" : "outline"}" onclick="submitVerdict('omitted_turn','${esc(t.raw_id)}','safe_to_skip','${noteId}','${esc(ep.project||"")}','${esc(ep.title)}')">可忽略</button>
            <input id="${noteId}" class="note-in" type="text" value="${esc(existing ? existing.note : "")}" placeholder="备注归属个人记忆或项目档案" />
          </div>
        </div>`;
      }).join("") || `<div style="font-size:12.5px;color:var(--green);margin-top:6px;">无高信号遗漏</div>`;
      return `<div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>${esc(ep.title)}</strong>
            <span class="chip mono">${esc(ep.episode_id)}</span>
            <span class="chip accent">${esc(ep.project || "unassigned")}</span>
          </div>
          <span class="chip ${cls}">覆盖 ${ep.covered_high_signal_turns}/${ep.high_signal_human_turns} (${pct(ep.coverage_rate)})</span>
        </div>
        ${turns}
      </div></div>`;
    }).join("") || `<div class="list"><div class="empty">暂无待抽查的 Episode。</div></div>`;
  }

  el.innerHTML = statsHtml + subBar + bodyHtml;
}

async function submitVerdict(kind, id, verdict, noteId, project, summary) {
  const note = document.getElementById(noteId)?.value || "";
  await fetch("/api/debug/adjudicate", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ target_kind: kind, target_id: id, verdict, note, project: project || null, snapshot_summary: summary }),
  });
  await reloadAll(false);
  showToast(`已保存人工裁决：${verdict}`);
}

// ==================== View 4: Project Profiles ====================
function renderProfiles() {
  const el = document.getElementById("tab-profiles");
  const profs = (STATE.overview || {}).project_profiles || [];
  if (!profs.length) {
    el.innerHTML = `<div class="list"><div class="empty"><strong>暂无项目静态档案</strong>产品名、仓库、域名与实时状态查询指针应存放在项目档案，与个人长期记忆分离。</div></div>`;
    return;
  }
  el.innerHTML = `
    <div class="lead"><span>静态实体档案：存放官方命名、代码仓库、线上域名与 <strong>Live Status Pointers</strong>（实时状态去哪查，绝不存过时快照）。</span></div>
    <div class="prof-grid">
      ${profs.map(p => {
        const ptrs = (p.status_pointers || []).map(sp => `<li><strong>${esc(sp.label)}</strong> — ${esc(sp.how_to_check)}</li>`).join("");
        const notes = (p.tech_notes || []).map(n => `<li>${esc(n)}</li>`).join("");
        return `<div class="prof-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
            <strong style="font-size:14px;">${esc(p.display_name)}</strong>
            <span class="chip mono accent">${esc(p.project)}</span>
          </div>
          <div style="font-size:12.5px;color:var(--fg-2);margin-bottom:10px;">${esc(p.summary)}</div>
          <div class="pill-row">
            ${(p.domains || []).map(d => `<span class="chip accent">${esc(d)}</span>`).join("")}
            ${(p.repos || []).map(r => `<span class="chip mono">${esc(r)}</span>`).join("")}
          </div>
          ${ptrs ? `<div style="margin-top:12px;"><div class="pane-h">Live Status Pointers</div><ul class="pts">${ptrs}</ul></div>` : ""}
          ${notes ? `<div style="margin-top:12px;"><div class="pane-h">Project Tech Notes</div><ul class="pts">${notes}</ul></div>` : ""}
        </div>`;
      }).join("")}
    </div>
  `;
}

// ==================== View 5: Live Retrieval Debugger ====================
function renderQuery() {
  const el = document.getElementById("tab-query");
  const projs = (STATE.overview || {}).projects || [];
  const res = STATE.lastQuery;
  const samples = ["手表录音界面怎么改？", "App Store 状态去哪查？", "品牌怎么命名的？"];

  let resultHtml = "";
  if (res) {
    const pack = res.pack || {};
    const sup = res.superseded_filtered_out || [];
    const rawHits = res.raw_search_hits || [];
    resultHtml = `
      <div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong>Agent 实际收到的 Context Pack</strong>
            <span class="chip mono">${res.latency_ms} ms</span>
            <span class="chip mono">${pack.approx_tokens}/${pack.max_tokens} tok</span>
            <span class="chip accent mono">Cache Prefix ${pct(pack.cacheable_prefix_ratio)}</span>
            <span class="chip">Profiles ${(pack.project_profiles || []).length}</span>
            ${sup.length ? `<span class="chip amber">已拦截过时决策 ${sup.length}</span>` : ""}
          </div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            <button class="pill sm outline" onclick="saveQueryRating('good')">命中准确</button>
            <button class="pill sm outline" onclick="saveQueryRating('missed_info')">漏了信息</button>
            <button class="pill sm outline" onclick="saveQueryRating('stale_leak')">混入过时</button>
            <button class="pill sm outline" onclick="saveQueryRating('noisy')">噪声偏多</button>
          </div>
        </div>
        <input id="qNote" type="text" style="width:100%;margin-bottom:10px;" placeholder="如需沉淀进个人回归测试集，可在此填写期望召回的关键事实后点击上方评分" />
        <pre class="code-out">${esc(pack.rendered_markdown || "")}</pre>
      </div></div>
      ${sup.length ? `<div class="list"><div class="list-pad"><div class="pane-h">已拦截的过时决策 (Superseded)</div>${sup.map(d => `<div class="exchange"><div class="turn"><span class="chip amber">${esc(d.status)}</span> <strong>${esc(d.topic)}</strong>: ${esc(d.statement)}</div></div>`).join("")}</div></div>` : ""}
      <div class="list"><div class="list-pad">
        <div class="pane-h">直接命中的 L1 Raw Matches (${rawHits.length})</div>
        ${rawHits.map(r => `<div class="exchange"><div class="turn cited"><div class="turn-meta">${esc(r.id)} · ${esc(r.source)} · ${esc(r.project || "unassigned")}</div><strong>${esc(r.title)}</strong> — ${esc(r.snippet)}</div></div>`).join("") || `<div class="empty" style="padding:14px;">无直接 Raw 命中</div>`}
      </div></div>
    `;
  }

  el.innerHTML = `
    <div class="lead"><span>输入任意自然语言问题，透视 <strong>HubStore</strong> 实时拼装给 Agent 的 Context Pack、Token 消耗与延迟。</span></div>
    <div class="list"><div class="list-pad">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <input id="qInput" type="text" style="flex:1;min-width:260px;height:34px;" value="${esc(STATE.queryDraft)}" placeholder="输入自然语言测试问题…" onkeydown="if(event.key==='Enter') runDebugQuery()" oninput="STATE.queryDraft=this.value" />
        <select id="qProject" class="pill-sel" style="height:34px;">
          <option value="">全部项目</option>
          ${projs.map(p => `<option value="${esc(p.project)}" ${p.project === STATE.project ? "selected" : ""}>${esc(p.project)} (${p.event_count || 0})</option>`).join("")}
        </select>
        <button class="pill primary" style="height:34px;padding:0 14px;" onclick="runDebugQuery()">运行检索</button>
      </div>
      <div class="pill-row">
        ${samples.map(s => `<button class="pill sm" onclick="STATE.queryDraft='${esc(s)}'; renderQuery(); runDebugQuery();">${esc(s)}</button>`).join("")}
      </div>
    </div></div>
    ${resultHtml}
  `;
}

async function runDebugQuery() {
  const input = document.getElementById("qInput");
  const query = (input ? input.value : STATE.queryDraft).trim();
  if (!query) return;
  STATE.queryDraft = query;
  const project = document.getElementById("qProject")?.value || null;
  const res = await fetch("/api/debug/query", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ query, project, max_tokens: 2500, limit: 10 }),
  }).then(r => r.json());
  STATE.lastQuery = res;
  renderQuery();
}

async function saveQueryRating(rating) {
  if (!STATE.lastQuery) return;
  const pack = STATE.lastQuery.pack || {};
  const note = document.getElementById("qNote")?.value || "";
  await fetch("/api/debug/query-feedback", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      query: STATE.lastQuery.query,
      project: STATE.lastQuery.project,
      rating,
      expected_note: note,
      returned_decision_ids: (pack.active_decisions || []).map(x => x.id),
      returned_memory_ids: (pack.memories || []).map(x => x.id),
      returned_raw_ids: (pack.raw_evidence || []).map(x => x.id),
      latency_ms: STATE.lastQuery.latency_ms,
      approx_tokens: pack.approx_tokens,
    }),
  });
  await reloadAll(false);
  showToast("已保存到 eval/human_queries.jsonl");
}

// ==================== View 6: Benchmarks ====================
function fmtDeltaChip(label, diff, invertGood) {
  if (diff == null || Math.abs(diff) < 0.0005) return `<span class="chip mono">${esc(label)} ±0</span>`;
  const good = invertGood ? diff < 0 : diff > 0;
  const sign = diff > 0 ? "+" : "";
  const val = label.includes("ms") ? `${sign}${diff.toFixed(1)}ms` : `${sign}${(diff * 100).toFixed(1)}%`;
  return `<span class="chip mono ${good ? "ok" : "bad"}">${esc(label)} ${val}</span>`;
}

async function runFrozenRegression(btn) {
  if (btn) { btn.disabled = true; btn.textContent = "运行中…"; }
  try {
    const res = await fetch("/api/debug/benchmarks/run-frozen", { method: "POST" }).then(r => r.json());
    STATE.benchmarks = STATE.benchmarks || {};
    STATE.benchmarks.frozen = res.report;
    STATE.benchmarks.frozenDiff = res.diff;
    renderBenchmarks();
    showToast(`RawMemory-Bench v1.0 完成 · ${res.report.passed_cases}/${res.report.total_cases} (${pct(res.report.overall_pass_rate)})`);
  } catch (e) {
    showToast("运行失败: " + e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "运行固定回归"; }
  }
}

async function runPersonalRegression(btn) {
  if (btn) { btn.disabled = true; btn.textContent = "运行中…"; }
  try {
    const res = await fetch("/api/debug/benchmarks/run-personal", { method: "POST" }).then(r => r.json());
    if (res.error) { showToast(res.error); return; }
    STATE.benchmarks = STATE.benchmarks || {};
    STATE.benchmarks.personal = { ...(STATE.benchmarks.personal || {}), configured: true, latest: res.report, diff: res.diff };
    renderBenchmarks();
    showToast(`Personal Golden Set 完成 · ${res.report.passed_cases}/${res.report.total_cases} (${pct(res.report.overall_pass_rate)})`);
  } catch (e) {
    showToast("运行失败: " + e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "运行本机私密回归"; }
  }
}

function renderBenchmarks() {
  const el = document.getElementById("tab-benchmarks");
  const bm = STATE.benchmarks || {};
  const frozen = bm.frozen || null;
  const frozenDiff = bm.frozenDiff || null;
  const personal = bm.personal || {};
  const pLatest = personal.latest || null;
  const reports = bm.reports || [];

  // ---- Tier 1: Frozen RawMemory-Bench v1.0 ----
  let frozenHtml = "";
  if (frozen) {
    const pillarRows = (frozen.by_pillar || []).map(p =>
      `<tr>
        <td><code>${esc(p.pillar)}</code></td>
        <td class="mono">${p.passed}/${p.total}</td>
        <td><span class="chip ${p.pass_rate >= 0.999 ? "ok" : "bad"} mono">${pct(p.pass_rate)}</span></td>
      </tr>`
    ).join("");
    const diffChips = frozenDiff && frozenDiff.has_baseline
      ? `<div class="pill-row">${Object.entries(frozenDiff.deltas || {}).map(([k, v]) => fmtDeltaChip(k, v, k.includes("stale") || k.includes("latency"))).join("")}</div>`
      : "";
    frozenHtml = `
      <div class="stat-strip">
        <div class="stat-cell">
          <div class="stat-num">${pct(frozen.overall_pass_rate)}</div>
          <div class="stat-lbl">RawMemory-Bench v1</div>
          <div class="stat-sub">${frozen.passed_cases}/${frozen.total_cases} cases · ${frozen.integrity_verified ? "SHA-256 LOCKED" : "MODIFIED"}</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${frozen.cross_project_bleed_count} / ${frozen.privacy_leak_count}</div>
          <div class="stat-lbl">Bleed / Privacy Leaks</div>
          <div class="stat-sub">Stale ${pct(frozen.stale_leakage_rate)} · Poison Block ${pct(frozen.poisoning_block_rate)}</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${pct(frozen.avg_cacheable_prefix_ratio)}</div>
          <div class="stat-lbl">Prompt Cache Prefix</div>
          <div class="stat-sub">TTL Pass ${pct(frozen.ttl_expiry_pass_rate)} · ${Math.round(frozen.avg_tokens || 0)} tok</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${Number(frozen.p50_latency_ms || 0).toFixed(1)} ms</div>
          <div class="stat-lbl">p50 Latency</div>
          <div class="stat-sub">p95 ${Number(frozen.p95_latency_ms || 0).toFixed(1)} ms</div>
        </div>
      </div>
      <div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <strong style="font-size:13.5px;">Tier 1 · RawMemory-Bench v${esc(frozen.suite_version || "1.0.0")} (固定回归集)</strong>
              <span class="chip ${frozen.integrity_verified ? "ok" : "bad"} mono">SHA256:${esc((frozen.suite_sha256 || "").slice(0, 10))}</span>
              <span class="chip mono">${esc(frozen.engine_label || "")}</span>
            </div>
            <button class="pill primary sm" onclick="runFrozenRegression(this)">运行固定回归</button>
          </div>
          ${diffChips}
        </div>
        <table class="clean">
          <thead><tr><th>能力维度 (9 Pillars)</th><th>通过数</th><th>通过率</th></tr></thead>
          <tbody>${pillarRows}</tbody>
        </table>
      </div>
    `;
  } else {
    frozenHtml = `
      <div class="list"><div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
        <div><strong>Tier 1 · RawMemory-Bench v1.0 (32 项固定回归)</strong><div style="font-size:12px;color:var(--muted);margin-top:2px;">覆盖跨项目隔离、防投毒、级联删除、TTL 过期、隐私边界与 Prompt Cache 前缀稳定性。</div></div>
        <button class="pill primary sm" onclick="runFrozenRegression(this)">运行固定回归</button>
      </div></div>
    `;
  }

  // ---- Tier 2: Private Local Personal Golden Set ----
  let personalHtml = "";
  if (pLatest) {
    const catRows = Object.entries(pLatest.by_category || {}).map(([cat, m]) =>
      `<tr><td><code>${esc(cat)}</code></td><td class="mono">${m.passed}/${m.total}</td><td><span class="chip ${m.pass_rate >= 0.999 ? "ok" : "amber"} mono">${pct(m.pass_rate)}</span></td></tr>`
    ).join("");
    const failCases = (pLatest.cases || []).filter(c => !c.passed).slice(0, 6).map(c =>
      `<div class="turn"><span class="chip bad">${esc(c.case_id)}</span> ${esc(c.query)} · 缺: ${esc((c.missing_all||[]).concat(c.missing_any||[]).join(",") || "-")} · 禁: ${esc((c.forbidden_hits||[]).join(",") || "-")}</div>`
    ).join("");
    personalHtml = `
      <div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <strong style="font-size:13.5px;">Tier 2 · Personal Golden Set (本机私密回归集 · 不进 Git)</strong>
              <span class="chip ${pLatest.overall_pass_rate >= 0.95 ? "ok" : "amber"} mono">${pLatest.passed_cases}/${pLatest.total_cases} (${pct(pLatest.overall_pass_rate)})</span>
              <span class="chip ${pLatest.pii_leak_count === 0 ? "ok" : "bad"} mono">PII 泄露 ${pLatest.pii_leak_count}</span>
              <span class="chip mono">p50 ${Number(pLatest.p50_latency_ms || 0).toFixed(1)} ms · ${Math.round(pLatest.avg_tokens || 0)} tok</span>
            </div>
            <button class="pill outline sm" onclick="runPersonalRegression(this)">运行本机私密回归</button>
          </div>
          ${failCases ? `<div class="exchange" style="margin-top:10px;">${failCases}</div>` : ""}
        </div>
        <table class="clean">
          <thead><tr><th>个人记忆维度</th><th>通过数</th><th>通过率</th></tr></thead>
          <tbody>${catRows}</tbody>
        </table>
      </div>
    `;
  } else if (personal.configured) {
    personalHtml = `
      <div class="list"><div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
        <div><strong>Tier 2 · Personal Golden Set (本机私密回归集)</strong><div style="font-size:12px;color:var(--muted);margin-top:2px;">已配置于 <code>${esc(personal.bench_path || "")}</code>，点击右侧按钮针对真实本机记忆库跑一遍只读回归。</div></div>
        <button class="pill outline sm" onclick="runPersonalRegression(this)">运行本机私密回归</button>
      </div></div>
    `;
  }

  // ---- Tier 3: Public Academic & Reflexive Meta Benchmarks ----
  const cards = reports.map(r => {
    // Shape A: Reflexive Meta Benchmark (`baselines` array)
    if (Array.isArray(r.baselines)) {
      const rows = r.baselines.map(b =>
        `<tr>
          <td><span class="chip ${b.baseline === "curated_pack" ? "ok" : ""}">${esc(b.baseline)}</span></td>
          <td class="mono">${pct(b.overall_fact_recall)}</td>
          <td class="mono">${pct(b.current_truth_accuracy)}</td>
          <td class="mono">${pct(b.stale_leakage_rate)}</td>
          <td class="mono">${Math.round(b.avg_tokens || 0)} tok</td>
          <td class="mono">${Number(b.p50_latency_ms || 0).toFixed(2)} ms</td>
        </tr>`
      ).join("");
      return `<div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;">
              <strong style="font-size:13.5px;">Reflexive Meta Benchmark</strong>
              <span class="chip mono">${esc(r.dataset_name || "reflexive")}</span>
            </div>
            <span class="chip mono">${r.total_cases || 0} cases · v${esc(r.dataset_version || "1.0")}</span>
          </div>
        </div>
        <table class="clean">
          <thead><tr><th>Baseline</th><th>Fact Recall</th><th>Truth Accuracy</th><th>Stale Leakage</th><th>Avg Tokens</th><th>p50 Latency</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
    }
    // Shape B: Baseline Summary (`suites` dict)
    if (r.suites && !r.overall) {
      const rows = Object.entries(r.suites).map(([name, m]) =>
        `<tr>
          <td><code>${esc(name)}</code></td>
          <td>${m.scored_questions || "-"}</td>
          <td>${Object.entries(m).filter(([k]) => !["scored_questions","abstention_questions","latency_p50_ms"].includes(k)).map(([k,v]) => `<span class="chip mono">${esc(k)} ${pct(v)}</span>`).join(" ")}</td>
          <td class="mono">${m.latency_p50_ms != null ? m.latency_p50_ms + " ms" : "-"}</td>
        </tr>`
      ).join("");
      return `<div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;">
              <strong style="font-size:13.5px;">Historical Baseline</strong>
              <span class="chip mono">${esc(r.engine_label || r._filename)}</span>
            </div>
            <span class="chip amber">历史对照基线</span>
          </div>
          ${r.description ? `<div style="font-size:12px;color:var(--muted);margin-top:6px;">${esc(r.description)}</div>` : ""}
        </div>
        <table class="clean">
          <thead><tr><th>Suite</th><th>Scored Qs</th><th>Metrics</th><th>p50</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
    }
    // Shape C: Standard LoCoMo / LongMemEval / ConvoMem Report
    const o = r.overall || {};
    const metrics = Object.entries(o).map(([k, v]) => `<span class="chip ok mono">${esc(k)} ${pct(v)}</span>`).join("");
    const failures = (r.sample_failures || []).slice(0, 6).map(f =>
      `<tr><td><span class="chip">${esc(f.category)}</span></td><td>${esc(f.question)}</td><td>${esc(f.expected_answer)}</td><td><code>${esc((f.gold_ids||[]).join(","))}</code></td><td><code>${esc((f.retrieved_top_ids||[]).slice(0,3).join(",") || "∅")}</code></td></tr>`
    ).join("");
    return `<div class="list">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong style="font-size:13.5px;">${esc(r.suite || r._filename)}</strong>
            ${r.mode ? `<span class="chip accent">${esc(r.mode)}</span>` : ""}
            <span class="chip mono">${esc(r.engine_label || "")}</span>
          </div>
          <span class="chip mono">N=${r.scored_questions ?? "-"}/${r.total_questions ?? "-"} · p50 ${r.latency_p50_ms ?? "-"}ms</span>
        </div>
        <div class="pill-row">${metrics}</div>
      </div>
      ${failures ? `<table class="clean"><thead><tr><th>类别</th><th>问题</th><th>标准答案</th><th>Gold</th><th>Top-3 命中</th></tr></thead><tbody>${failures}</tbody></table>` : ""}
    </div>`;
  }).join("");

  el.innerHTML = `
    <div class="lead"><span>三层固定基准体系：<strong>Tier 1 RawMemory-Bench v1.0</strong>（SHA-256 锁定）· <strong>Tier 2 Personal Golden Set</strong>（本机私密）· <strong>Tier 3 公开学术基准</strong>（LoCoMo / LongMemEval / ConvoMem）。</span></div>
    ${frozenHtml}
    ${personalHtml}
    <div class="sec-head"><span class="sec-title">Tier 3 · Public Academic & Reflexive Meta Benchmarks</span></div>
    ${cards || `<div class="list"><div class="empty">暂无已保存的公开 Benchmark 结果。</div></div>`}
  `;
}

applyTheme();
reloadAll(false);
</script>
</body>
</html>
"""
