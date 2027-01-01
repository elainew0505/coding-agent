"""
test_eval_dataset.py - which tasks an eval runs (docs/decisions/0008-eval.md, E1, E3, E4).
Unit tests only: the dataset's rows are made up here, so nothing is downloaded.

Run them like any test:
  uv run pytest tests/test_eval_dataset.py -v

Or by hand:
  uv run python tests/test_eval_dataset.py             # every test, verbose
  uv run python tests/test_eval_dataset.py exclu       # only tests whose name matches
  uv run python tests/test_eval_dataset.py --list      # list the test names
"""

import json
import sys

import pytest

from coding_agent.eval import dataset

IDS = ["django-1", "django-2", "sphinx-1"]


def test_the_test_set_is_38_tasks_from_two_projects():
    ids = dataset.read_ids()
    assert len(ids) == len(set(ids)) == 38
    assert sum(i.startswith("django__django-") for i in ids) == 19
    assert sum(i.startswith("sphinx-doc__sphinx-") for i in ids) == 19
    dataset.pick(ids, dataset.read_exclusions())  # every exclusion is a known task


def test_the_development_set_shares_no_task_with_the_test_set():
    ids = dataset.read_ids(dataset.DEV_TASKS)
    assert len(ids) == len(set(ids)) == 12
    assert sum(i.startswith("django__django-") for i in ids) == 6
    assert sum(i.startswith("sphinx-doc__sphinx-") for i in ids) == 6
    assert not set(ids) & set(dataset.read_ids())


def test_exclusions_are_an_id_and_a_reason(tmp_path):
    file = tmp_path / "exclusions.txt"
    file.write_text("# a comment\n\ndjango-1  # its own fix fails\n")
    assert dataset.read_exclusions(file) == {"django-1": "its own fix fails"}


@pytest.mark.parametrize("line", ["django-1", "django-1  #", "django-1  #  "])
def test_an_exclusion_without_a_reason_is_an_error(tmp_path, line):
    file = tmp_path / "exclusions.txt"
    file.write_text(f"# a comment\n{line}\n")
    with pytest.raises(ValueError, match="line 2.*reason"):
        dataset.read_exclusions(file)


def test_all_tasks_but_the_excluded_ones_are_picked():
    assert dataset.pick(IDS, {}) == IDS
    assert dataset.pick(IDS, {"django-2": "broken"}) == ["django-1", "sphinx-1"]


def test_an_excluded_task_that_does_not_exist_is_an_error():
    with pytest.raises(ValueError, match="django-9"):
        dataset.pick(IDS, {"django-9": "a typo"})


def test_a_limit_takes_the_first_tasks_that_are_not_excluded():
    assert dataset.pick(IDS, {"django-1": "broken"}, limit=1) == ["django-2"]
    assert dataset.pick(IDS, {}, limit=99) == IDS


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_below_one_is_an_error(limit):
    with pytest.raises(ValueError, match="at least 1"):
        dataset.pick(IDS, {}, limit=limit)


def test_instances_picks_by_id():
    assert dataset.pick(IDS, {}, instances=["sphinx-1", "django-1"]) == ["django-1", "sphinx-1"]


def test_asking_for_an_unknown_task_is_an_error():
    with pytest.raises(ValueError, match="nope-1"):
        dataset.pick(IDS, {}, instances=["django-1", "nope-1"])


def test_asking_for_an_excluded_task_is_an_error_with_its_reason():
    with pytest.raises(ValueError, match="django-1.*its own fix fails"):
        dataset.pick(IDS, {"django-1": "its own fix fails"}, instances=["django-1"])


def test_tasks_keep_every_field_and_the_order_of_the_ids():
    rows = [{"instance_id": i, "image": f"image-{i}"} for i in reversed(IDS)]
    tasks = dataset.load_tasks(["django-1", "sphinx-1"], rows)
    assert tasks == [
        {"instance_id": "django-1", "image": "image-django-1"},
        {"instance_id": "sphinx-1", "image": "image-sphinx-1"},
    ]


def test_a_task_missing_from_the_dataset_is_an_error():
    with pytest.raises(ValueError, match="sphinx-1"):
        dataset.load_tasks(["sphinx-1"], [{"instance_id": "django-1"}])


def test_the_task_file_has_one_json_line_per_task(tmp_path):
    tasks = [
        {"instance_id": "django-1", "problem_statement": "two\nlines\u2028é\x85"},
        {"instance_id": "b"},
    ]
    file = tmp_path / "tasks.jsonl"
    dataset.write_tasks(file, tasks)
    # The grader reads it with splitlines(), which also splits on characters like U+2028.
    assert [json.loads(line) for line in file.read_text("utf-8").splitlines()] == tasks


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
