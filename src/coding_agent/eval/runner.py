"""
runner.py - `coding-agent eval`: run the agent on many tasks (docs/decisions/0008-eval.md).

Each run has a folder, runs/<run id>/, with its settings, the fixes and a log per task. A
run that was stopped carries on with `--run-id`, and skips the tasks it already did. It
calls Claude, so it costs money. A finished run is graded, and report.py adds it up.
"""

import json
import os
import re
import sys
from dataclasses import asdict
from datetime import datetime
from importlib.metadata import version

from coding_agent import tracing
from coding_agent.__main__ import agent_version, summary
from coding_agent.agent import Run, run_task, visible, write_trajectory
from coding_agent.config import EVAL_MAX_COST, MODEL, PRICES, TOOL_SET
from coding_agent.cost import total_cost
from coding_agent.eval.dataset import (
    DATASET,
    DEV_TASKS,
    EVALS,
    REVISION,
    load_tasks,
    pick,
    read_exclusions,
    read_ids,
    read_lines,
    write_tasks,
)
from coding_agent.eval.images import docker_running
from coding_agent.eval.mode import ImageSetup, RecordPrediction, settings_for
from coding_agent.eval.report import TRIAL, spent, write_report
from coding_agent.model import Model
from coding_agent.sandbox import Sandbox, SandboxError

RUNS = EVALS.parent / "runs"  # git-ignored

USAGE = """usage: coding-agent eval [--model ID] [--bash-only] [--dev] [--trace]
                         [--limit N | --instances ID,...] [--max-cost DOLLARS] [--run-id ID]
  --dev         the development set, instead of the test set
  --trace       show each task in Phoenix, which must be running
  --max-cost N  start no new task once the run has cost about this much (default: 5)
  --run-id ID   the run's name; with the name of a stopped run, carry on with it"""

INSTALL_HELP = """Error: the eval needs extra packages. In the coding-agent folder, run:
  uv tool install --editable '.[{extras}]'   (for the coding-agent command)
  uv sync {flags}   (for uv run coding-agent)"""


def parse_args(args):
    """The options that were given, by name, or None if the command line is wrong."""
    flags = {
        "--bash-only": ("tool_set", "bash"),
        "--dev": ("set", "dev"),
        "--trace": ("trace", True),
    }
    values = {"--model": "model", "--limit": "limit", "--instances": "instances"}
    values |= {"--max-cost": "max_cost", "--run-id": "run_id"}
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
    if "max_cost" in options:
        if not re.fullmatch(r"\d+(\.\d+)?", options["max_cost"], re.ASCII):
            return None
        options["max_cost"] = float(options["max_cost"])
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
    ids, model_name = chosen_ids(options), options.get("model", MODEL)
    if model_name not in PRICES:
        raise ValueError(f"no price for {model_name} in config.py, so --max-cost can't work")
    meta = {
        "set": options.get("set", "test"),
        "model": model_name,
        "tool_set": options.get("tool_set", TOOL_SET),
        "settings": asdict(settings_for(model_name)),
        "max_cost": options.get("max_cost", EVAL_MAX_COST),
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
    if meta["settings"] != asdict(settings_for(meta["model"])):
        raise ValueError(f"{folder.name} was started with another version of the eval's settings")
    if meta["agent"] != agent_version():
        print("Warning: coding-agent's code has changed since this run was started.")
    return meta, read_lines(folder / "tasks.jsonl")


def grader_version():
    return version("swebench")


def finished(folder):
    """The tasks that won't run again: recorded, or impossible to set up (R4)."""
    files = [folder / f"predictions-{TRIAL}.jsonl", folder / "errors.jsonl"]
    return {line["instance_id"] for f in files for line in read_lines(f)}


def check_cost(folder, max_cost):
    """Raises RuntimeError if no new task may start (R3)."""
    cost = spent(folder)
    if cost is None:
        raise RuntimeError("a model without a price in config.py answered, so the cost is unknown")
    if cost >= max_cost:
        raise RuntimeError(
            f"the spending limit is reached: about ${cost:.4f} of ${max_cost:g}. "
            "To carry on, add a higher --max-cost."
        )


def run_tasks(tasks, model, folder, max_cost, viewer=tracing.OFF):
    """Run the tasks that are left. Returns False if Ctrl+C stopped it (R5)."""
    done, agent = finished(folder), agent_version()
    for number, task in enumerate(tasks, start=1):
        instance_id = task["instance_id"]
        if instance_id in done:
            continue
        check_cost(folder, max_cost)
        print(f"\n=== {instance_id} ({number} of {len(tasks)}) ===")
        try:
            run = run_one(task, model, folder, agent=agent, viewer=viewer)
        except SandboxError as e:
            if not docker_running():
                raise RuntimeError("Docker has stopped. Start it, then carry on with the run.")
            print(visible(f"Skipped: {e}"))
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


def run_one(task, model, folder, out=print, agent=None, viewer=tracing.OFF):
    """Let the agent work on one task and record its changes, whatever made it stop (A5),
    except Ctrl+C (R5) or never reaching Claude. Its log is always saved. Returns the Run."""
    instance_id, setup = task["instance_id"], ImageSetup(task["image"])
    settings = settings_for(model.name)
    finish = RecordPrediction(folder / f"predictions-{TRIAL}.jsonl", instance_id, model.name)
    run, outcome = Run.for_task(task["problem_statement"], setup.first_message), "not recorded"
    try:
        with Sandbox(setup.image, settings) as sandbox:
            setup.prepare(sandbox)
            with viewer.span("agent", instance_id, task["problem_statement"]) as end_span:
                run_task(run, model, sandbox, out=out, tracing=viewer, settings=settings)
                end_span(run.stop_reason)
            if run.stop_reason != "interrupted" and not _never_reached_claude(run):
                outcome = finish.finish(sandbox.diff())
    finally:
        with (folder / "costs.jsonl").open("a", encoding="utf-8") as f:
            cost = {"instance_id": instance_id, "cost_usd": total_cost(run.steps)}
            f.write(json.dumps(cost) + "\n")
        write_trajectory(
            folder,
            instance_id,
            run,
            outcome,
            model.name,
            model.tool_set,
            agent,
            settings,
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
    trace, viewer = options.get("trace", False), tracing.OFF
    carry_on = f"Carry on with: coding-agent eval --run-id {run_id}{' --trace' * trace}"
    try:
        if not docker_running():
            raise RuntimeError("Docker isn't running. Start Docker Desktop and try again.")
        if trace:
            viewer = tracing.start()
            if viewer is tracing.OFF:  # before any money is spent
                raise RuntimeError("start it with: docker start phoenix (or leave out --trace)")
        begin = resume if (folder / "meta.json").exists() else start
        meta, tasks = begin(folder, options)
        model = model or Model(
            meta["model"], tool_set=meta["tool_set"], settings=settings_for(meta["model"])
        )
        max_cost = options.get("max_cost", meta["max_cost"])
        print(f"Run {run_id}: {len(tasks)} tasks from the {meta['set']} set, {meta['model']}")
        complete = run_tasks(tasks, model, folder, max_cost, viewer)
        if complete:
            print("\nGrading the fixes ...", flush=True)
            print(f"\n{write_report(folder)}")
    except ImportError:
        extras = ["trace", "eval"] if trace else ["eval"]  # installing one removes the other
        flags = " ".join(f"--extra {name}" for name in extras)
        print(INSTALL_HELP.format(extras=",".join(extras), flags=flags), file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        if (folder / "meta.json").exists():
            print(carry_on, file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # outside the agent's own work, such as opening an image
        complete = False
    finally:
        viewer.close()
    if (cost := spent(folder)) is not None:
        print(f"\nThe whole run so far: about ${cost:.4f}")
    print(f"\nThe report: {folder / 'report.md'}" if complete else f"\nStopped. {carry_on}")
    return 0 if complete else 1
