"""
locked_grader.py - run the official grader with its containers locked down
(docs/decisions/0008-eval.md). It tests code an AI wrote, and by default gives that code
the network and the SYS_ADMIN permission.

It takes swebench's own options and changes nothing else. grade.py starts it:
  python -m coding_agent.eval.locked_grader --dataset_name ... --predictions_path ...
"""

import runpy

LOCKDOWN = {
    "network_mode": "none",
    "cap_add": [],
    "cap_drop": ["ALL"],
    "security_opt": ["no-new-privileges"],
    "mem_limit": "4g",  # as much as the agent gets in the eval
    "pids_limit": 256,
}


def lock_down(containers):
    """Make `containers.create` always use LOCKDOWN, whatever it is asked for. `containers`
    is docker's ContainerCollection: everything that starts a container goes through it."""
    create = containers.create

    def locked_create(self, image, command=None, **kwargs):
        return create(self, image, command, **{**kwargs, **LOCKDOWN})

    containers.create = locked_create


if __name__ == "__main__":
    from docker.models.containers import ContainerCollection  # pyright: ignore[reportMissingImports]

    lock_down(ContainerCollection)
    runpy.run_module("swebench.harness.run_evaluation", run_name="__main__")
