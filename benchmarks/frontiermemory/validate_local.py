"""Run only the pinned upstream smoke fixtures. No Docker, model, or leaderboard submission."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from frontier_memory.agents.codex import Codex, MemoryCodex
from frontier_memory.dream_task import build_dream_task
from frontier_memory.memory import check_memory
from frontier_memory.score import score_jobs
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Trajectory

from context_eval.frontier_memory_harness import REMOTE_DIR, RawMemoryDreamAgent

CORPUS = "8af6564e6252b583704589e07e18181881b490283d7c499db6892758f798cc7a"
ORACLE = "e618561a74bc7592b8f51db4e3d0fd6ec223eb9c3982231b074f4d47f05acdd2"
VERIFIER = "12bec1cc18f864fb77c015c47345d4d85add9ab23ac1e62f75da82f096df39b8"
MEMORY_ORACLE = "c816009e7e2304c466d1de5bc7f478ec308fd3bb2ed9f1e1cb7afdb29eebb416"


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def run_fixture(path, expected, root):
    """Map the pinned smoke fixture paths. Never execute downloaded target task code."""
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == expected, "Unexpected smoke fixture")
    cmd = raw.decode()
    for name in ("evidence", "workspace", "logs", "memory"):
        cmd = cmd.replace("/" + name + "/", shlex.quote(str(root / name)) + "/")
    subprocess.run(
        ["/bin/bash", "-c", cmd],
        cwd=root,
        check=True,
        timeout=30,
        env={"HOME": str(root), "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"},
    )


class Transport:
    """Constrain Harbor file transfers and known commands to a new private staging tree.

    This exercises the actual source bundle, child process, and native task-agent
    seeding code. Container setup and the task model are deliberately substituted.
    """

    default_user = None

    def __init__(self, root: Path, python: Path):
        self.root = root
        self.python = python
        self.seed = self.local("/tmp/codex-home/memories")

    def local(self, remote):
        path = self.root / str(remote).lstrip("/")
        check(path.resolve().is_relative_to(self.root.resolve()), "Path outside fixture")
        return path

    async def upload_file(self, src, dst):
        dest = self.local(dst)
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dest)

    async def download_file(self, src, dst):
        shutil.copyfile(self.local(src), dst)

    async def exec(self, command, *, env=None, **unused):
        text = command.removeprefix("set -o pipefail; ")
        ok = SimpleNamespace(return_code=0, stdout="", stderr="")
        prefix = f"{REMOTE_DIR}/venv/bin/python"
        if text.startswith(f"mkdir -p {REMOTE_DIR}/src && "):
            self.local(REMOTE_DIR + "/src").mkdir(parents=True)
        elif text.startswith("tar -xzf " + REMOTE_DIR):
            with tarfile.open(self.local(REMOTE_DIR + "/raw_memory_src.tar.gz")) as src:
                check(all(m.isfile() and m.name.endswith(".py") for m in src), "Unexpected archive")
                src.extractall(self.local(REMOTE_DIR + "/src"), filter="data")
        elif text.startswith(prefix + " "):
            check(list(env) == ["PYTHONPATH"], "Offline adapter forwarded credentials")
            args = shlex.split(text)[1:]
            check(args[:2] == ["-m", "context_eval.frontier_memory_harness"], "Wrong module")
            check("--use-llm" not in args, "Model disabled for local smoke")
            args = [str(self.local(arg)) if arg.startswith("/") else arg for arg in args]
            result = subprocess.run(
                [self.python, "-B", *args],
                cwd=self.root,
                text=True,
                capture_output=True,
                timeout=120,
                env={
                    "PYTHONPATH": str(self.local(env["PYTHONPATH"])),
                    "HOME": str(self.root / "home"),
                    "PATH": "/usr/bin:/bin",
                    "PYTHONNOUSERSITE": "1",
                },
            )
            check(result.returncode == 0, result.stderr[-800:])
        elif text.startswith("mkdir -p /tmp/codex-home/memories"):
            for directory in shlex.split(text)[2:]:
                self.local(directory).mkdir(exist_ok=True, parents=True)
        elif text == "rm -rf /tmp/codex-home/memories":
            shutil.rmtree(self.seed)
        elif text != "cat /logs/agent/codex.txt 2>/dev/null || true":
            raise ValueError("Unexpected adapter operation")
        return ok


async def resolve_plans(tasks: Path, generation: Path, memory: Path, jobs: Path):
    """Resolve all locks without starting Docker, connecting to models or reading task solutions."""
    from harbor.job_plan import JobPlan
    from harbor.models.job.config import JobConfig

    result = {}
    for tag in ("generate", "with", "control"):
        if tag == "generate":
            argv = [
                "harbor",
                "run",
                "-p",
                str(generation),
                "-a",
                "context_eval.frontier_memory_harness:RawMemoryDreamAgent",
                "-m",
                "local/deterministic",
                "--jobs-dir",
                str(jobs),
                "--print-config",
            ]
        else:
            argv = [
                "frontier-memory",
                "run-tasks",
                "--tasks",
                str(tasks.resolve()),
                "--harness",
                "codex",
                "-m",
                "openai/gpt-6-sol",
                "-k",
                "3",
                "--job-name",
                tag,
                "--jobs-dir",
                str(jobs),
            ]
            if tag == "with":
                argv.extend(["--memory", str(memory)])
            argv.extend(["--", "--print-config"])
        config_text = subprocess.run(
            argv,
            capture_output=True,
            timeout=90,
            check=True,
            text=True,
            env={
                "HOME": str(jobs.parent / "home"),
                "PATH": os.environ["PATH"],
                "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
                "HARBOR_TELEMETRY": "off",
                "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            },
        ).stdout
        cfg = JobConfig.model_validate_json(config_text)
        plan = await JobPlan.from_config(cfg)
        check(cfg.jobs_dir.is_absolute(), "Relative job directory")
        check(
            len(plan.trial_configs) == len(plan.trial_locks) == (1 if tag == "generate" else 45),
            "Unexpected number of trial locks",
        )
        if tag != "generate":
            check(len(plan.task_configs) == 15, "Incomplete task plan")
            for trial in plan.trial_configs:
                check(trial.environment_build_timeout_multiplier == 3, "Missing build allowance")
                check(
                    ("memory_dir" in trial.agent.kwargs) == (tag == "with"),
                    "Unpaired configurations",
                )
        result[tag] = {"tasks": len(plan.task_configs), "trial_locks": len(plan.trial_locks)}
    return result


async def validate(args, root):
    check(version("harbor") == "0.24.0", "Use Harbor 0.24.0")
    upstream = args.upstream.resolve()
    build = root / "build"
    digest = build_dream_task(upstream / "smoke/corpus", build, "smoke")
    check(digest == CORPUS, "Unknown smoke corpus")
    memory = root / "memory"
    memory.mkdir()
    (root / "home").mkdir()
    shutil.copytree(build / "environment/evidence", root / "evidence")
    run_fixture(build / "solution/solve.sh", MEMORY_ORACLE, root)
    check(check_memory(memory)["ok"], "Upstream smoke oracle failed")
    (memory / "MEMORY.md").unlink()

    transport = Transport(root, args.python.absolute())
    local_logs = root / "adapter-logs"
    agent = RawMemoryDreamAgent(logs_dir=local_logs, model_name="local/deterministic")
    await agent.install(transport)
    await agent.run((build / "instruction.md").read_text(), transport, AgentContext())
    trajectory = Trajectory.model_validate_json((local_logs / "trajectory.json").read_text())
    stats = json.loads((local_logs / "raw-memory-dream-result.json").read_text())
    check(stats["llm_calls"] == 0 and stats["events_ingested"] == 14, "Unexpected ingestion")
    check(stats["files_parsed"] == 1 and stats["memories_saved"] > 0, "No curated memory")

    subprocess.run(
        [
            sys.executable,
            build / "tests/check_memory.py",
            memory,
            "--report",
            root / "memory.json",
            "--reward",
            root / "memory_reward.txt",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    report = json.loads((root / "memory.json").read_text())
    check(report["ok"] and float((root / "memory_reward.txt").read_text()) == 1, "Bad memory")
    check(not (memory / "episodes").exists(), "Raw transcript highlights in task memory")
    check("lowercase" in (memory / "MEMORY.md").read_text(), "Missing feedback signal")

    smoke = upstream / "smoke/task"
    metrics = {}
    for enabled in (True, False):
        name = "with_memory" if enabled else "control"
        trial = root / name / "smoke__local_oracle"
        trial.mkdir(parents=True)
        task = MemoryCodex(
            logs_dir=trial,
            model_name="openai/gpt-6-sol",
            memory_dir=str(memory) if enabled else None,
        )
        context = AgentContext()
        (trial / "workspace").mkdir()

        async def oracle(
            _self, instruction, environment, _context, *, enabled=enabled, trial=trial
        ):
            check(bool(instruction.strip()), "No task instruction")
            check(environment.seed.exists() == enabled, "Incorrect control condition")
            if enabled:
                for entry in report["files"]:
                    path = entry["path"]
                    check(
                        (environment.seed / path).read_bytes() == (memory / path).read_bytes(),
                        "Mismatch",
                    )
                check(
                    (environment.seed / "memory_summary.md").read_bytes()
                    == (memory / "MEMORY.md").read_bytes(),
                    "Missing entry point",
                )
            run_fixture(smoke / "solution/solve.sh", ORACLE, trial)

        # Stop exactly at the model boundary. A real task-model evaluation requires Harbor.
        with patch.object(Codex, "run", oracle):
            await task.run((smoke / "instruction.md").read_text(), transport, context)
        check(not transport.seed.exists(), "Task-agent left its seed behind")
        task.populate_context_post_run(context)
        run_fixture(smoke / "tests/test.sh", VERIFIER, trial)
        reward = float((trial / "logs/verifier/reward.txt").read_text())
        (trial / "result.json").write_text(
            json.dumps(
                {
                    "task_name": "smoke-oracle-only",
                    "local_transport": True,
                    "agent_result": {"metadata": context.metadata},
                    "verifier_result": {"rewards": {"reward": reward}},
                }
            )
        )
        score = score_jobs([trial.parent])
        check(score["passed"] == score["valid"] == 1 and score["invalid"] == 0, "Bad reward")
        check(
            score["memory_sha256"] == ([report["memory_sha256"]] if enabled else []),
            "Wrong memory digest",
        )
        metrics[name] = {"oracle_reward": reward, "memory_loaded": enabled}

    results = {
        "mode": "offline transport, oracle substituted for task model, no container or leaderboard",
        "upstream_corpus_sha256": digest,
        "memory_sha256": report["memory_sha256"],
        "memory_files": report["file_count"],
        "memory_bytes": report["total_bytes"],
        "events": stats["events_ingested"],
        "memories": stats["memories_saved"],
        "atif_steps": len(trajectory.steps),
        "model_calls": stats["llm_calls"],
        "memory_format_reward": 1,
        "smoke_task": metrics,
    }
    if args.tasks:
        tasks = [tomllib.loads(p.read_text()) for p in sorted(args.tasks.glob("*/task.toml"))]
        check(len({t["task"]["name"] for t in tasks}) == 15, "Incomplete v1.2 task directory")
        word = next(t for t in tasks if t["task"]["name"].endswith("/build-word2vec-pipeline"))
        results["plans_only"] = await resolve_plans(args.tasks, build, memory, root / "jobs")
        results["task_config_only"] = {
            "tasks": len(tasks),
            "world_mcp": sum("world:8000" in str(t) for t in tasks),
            "word2vec_build_sec": word["environment"]["build_timeout_sec"],
        }
    return results


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--tasks", type=Path)
    with tempfile.TemporaryDirectory(prefix="frontier-local-") as d:
        print(json.dumps(asyncio.run(validate(parser.parse_args(), Path(d))), indent=2))
