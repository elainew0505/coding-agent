"""
runner.py - `coding-agent eval`: run the agent on many tasks (docs/decisions/0008-eval.md).

Each run has a folder, runs/<run id>/, with its settings, the fixes and a log per task. A
run that was stopped carries on with `--run-id`, and skips the tasks it already did. It
calls Claude, so it costs money. Grading and the report come with Task 10.
"""

import json
import os
import re
import sys
from dataclasses import asdict
from datetime import datetime
from importlib.metadata import version

from coding_agent.__main__ import agent_version, summary
from coding_agent.agent import Run, run_task, write_trajectory
from coding_agent.config import MODEL, TOOL_SET
from coding_agent.eval.dataset import (
    DATASET,
    DEV_TASKS,
    EVALS,
    REVISION,
    load_tasks,
    pick,
    read_exclusions,
    read_ids,
    write_tasks,
)
from coding_agent.eval.images import docker_running
from coding_agent.eval.mode import ImageSetup, RecordPrediction
from coding_agent.model import Model
from coding_agent.sandbox import Sandbox, SandboxError

RUNS = EVALS.parent / "runs"  # git-ignored
TRIAL = 1  # each task runs once; the file names leave room for more (A6)

USAGE = """usage: coding-agent eval [--model ID] [--bash-only] [--dev]
                         [--limit N | --instances ID,...] [--run-id ID]
  --dev         the development set, instead of the test set
  --run-id ID   the run's name; with the name of a stopped run, carry on with it"""

INSTALL_HELP = """Error: the eval needs extra packages. In the coding-agent folder, run:
  uv tool install --editable '.[eval]'   (for the coding-agent command)
  uv sync --extra eval                   (for uv run coding-agent)"""


def parse_args(args):
    """The options that were given, by name, or None if the command line is wrong."""
    flags = {"--bash-only": ("tool_set", "bash"), "--dev": ("set", "dev")}
    values = {"--model": "model", "--limit": "limit", "--instances": "instances"}
    values["--run-id"] = "run_id"
    options, args = {}, list(args)
    while args:
        option = args.pop(0)
        if option in flags:
            name, value = flags[option]
        elif option in values and args:
            name, value = values[option], args.pop(0)
        else:
            return None
        options[name] = value
    if "limit" in options:
        if not options["limit"].isdecimal() or "instances" in options:
            return None
        options["limit"] = int(options["limit"])
    if "instances" in options:
        options["instances"] = options["instances"].split(",")
    run_id = options.get("run_id", "new")
    if not re.fullmatch(r"\w[\w.-]*", run_id, re.ASCII) or run_id.startswith("known-fixes"):
        return None  # it names a folder, and known-fixes is the known-fix check's
    return options


def chosen_ids(options):
    dev = options.get("set") == "dev"
    ids, excluded = (read_ids(DEV_TASKS), {}) if dev else (read_ids(), read_exclusions())
    return pick(ids, excluded, options.get("instances"), options.get("limit"))


def start(folder, options):
    """Save what a new run is made of. Returns (meta, tasks)."""
    ids = chosen_ids(options)
    meta = {
        "set": options.get("set", "test"),
        "model": options.get("model", MODEL),
        "tool_set": options.get("tool_set", TOOL_SET),
        "settings": asdict(ImageSetup.settings),
        "agent": agent_version(),
        "dataset": {"name": DATASET, "revision": REVISION},
        "grader": grader_version(),
        "tasks": ids,
    }
    tasks = load_tasks(ids)
    folder.mkdir(parents=True)
    write_tasks(folder / "tasks.jsonl", tasks)
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), "utf-8")
    return meta, tasks


def resume(folder, options):
    """Read a run back. Raises ValueError if it can't go on the way it began (A1): half its
    results would come from something else."""
    meta = json.loads((folder / "meta.json").read_text("utf-8"))
    for name in ("set", "model", "tool_set"):
        if name in options and options[name] != meta[name]:
            raise ValueError(f"{folder.name} was started with another {name}: {meta[name]}")
    asked = {"limit", "instances"} & options.keys()
    if asked and chosen_ids({"set": meta["set"], **options}) != meta["tasks"]:
        raise ValueError(f"{folder.name} was started with another list of tasks")
    if meta["settings"] != asdict(ImageSetup.settings):
        raise ValueError(f"{folder.name} was started with another version of the eval's settings")
    if meta["agent"] != agent_version():
        print("Warning: coding-agent's code has changed since this run was started.")
    lines = (folder / "tasks.jsonl").read_text("utf-8").splitlines()
    return meta, [json.loads(line) for line in lines]


def grader_version():
    return version("swebench")


def finished(folder):
    """The tasks that won't run again: recorded, or impossible to set up (R4)."""
    files = [folder / f"predictions-{TRIAL}.jsonl", folder / "errors.jsonl"]
    lines = [line for f in files if f.exists() for line in f.read_text("utf-8").splitlines()]
    return {json.loads(line)["instance_id"] for line in lines}


def run_tasks(tasks, model, folder):
    """Run the tasks that are left. Returns False if Ctrl+C stopped it (R5)."""
    done, agent = finished(folder), agent_version()
    for number, task in enumerate(tasks, start=1):
        instance_id = task["instance_id"]
        if instance_id in done:
            continue
        print(f"\n=== {instance_id} ({number} of {len(tasks)}) ===")
        try:
            run = run_one(task, model, folder, agent=agent)
        except SandboxError as e:
            if not docker_running():
                raise RuntimeError("Docker has stopped. Start it, then carry on with the run.")
            print(f"Skipped: {e}")
            with (folder / "errors.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"instance_id": instance_id, "reason": str(e)}) + "\n")
            continue
        if run.detail:
            print(run.detail)
        print(summary(run))
        if run.stop_reason == "interrupted":
            return False
        if _never_reached_claude(run):
            raise RuntimeError(run.detail)
    return True


def run_one(task, model, folder, out=print, agent=None):
    """Let the agent work on one task and record its changes, whatever made it stop (A5),
    except Ctrl+C (R5) or never reaching Claude. Its log is always saved. Returns the Run."""
    instance_id, setup = task["instance_id"], ImageSetup(task["image"])
    finish = RecordPrediction(folder / f"predictions-{TRIAL}.jsonl", instance_id, model.name)
    run, outcome = Run.for_task(task["problem_statement"], setup.first_message), "not recorded"
    try:
        with Sandbox(setup.image, setup.settings) as sandbox:
            setup.prepare(sandbox)
            run_task(run, model, sandbox, out=out, settings=setup.settings)
            if run.stop_reason != "interrupted" and not _never_reached_claude(run):
                outcome = finish.finish(sandbox.diff())
    finally:
        write_trajectory(
            folder,
            instance_id,
            run,
            outcome,
            model.name,
            model.tool_set,
            agent,
            setup.settings,
            path=folder / "trajectories" / str(TRIAL) / f"{instance_id}.json",
        )
    return run


def _never_reached_claude(run):
    """Such as a wrong key or no credit: every other task would fail the same way."""
    return run.stop_reason == "api_error" and run.calls == 0


def main(args, model=None):
    """Returns the exit code: 0 when every task is done, 1 if the run stopped or couldn't
    start, 2 on bad usage. `model` is only swapped out by tests."""
    options = parse_args(args)
    if options is None:
        print(USAGE, file=sys.stderr)
        return 2
    if model is None and not (
        os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    ):
        print("Error: set ANTHROPIC_API_KEY to your Anthropic API key.", file=sys.stderr)
        return 1
    run_id = options.get("run_id") or datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = RUNS / run_id
    carry_on = f"Carry on with: coding-agent eval --run-id {run_id}"
    try:
        if not docker_running():
            raise RuntimeError("Docker isn't running. Start Docker Desktop and try again.")
        begin = resume if (folder / "meta.json").exists() else start
        meta, tasks = begin(folder, options)
        model = model or Model(
            meta["model"], tool_set=meta["tool_set"], settings=ImageSetup.settings
        )
        print(f"Run {run_id}: {len(tasks)} tasks from the {meta['set']} set, {meta['model']}")
        complete = run_tasks(tasks, model, folder)
    except ImportError:
        print(INSTALL_HELP, file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        if (folder / "meta.json").exists():
            print(carry_on, file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # outside the agent's own work, such as opening an image
        complete = False
    print(f"\nSaved in {folder}" if complete else f"\nStopped. {carry_on}")
    return 0 if complete else 1
