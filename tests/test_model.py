"""Entity ids, task normalisation and the one HTTP helper's path building."""

import pytest

from app.logic import vikunja_client as api
from app.model import limits
from app.model.entities import EntityRef, parse_entity_id
from app.model.tasks import Snapshot, Task, attributes, due_text, read_task, todo_items


@pytest.mark.parametrize(
    ("value", "ref"),
    [
        ("todo.project_1", EntityRef(1)),
        ("todo.project_42_view_7", EntityRef(42, 7)),
        ("todo.project_999999999", EntityRef(999999999)),
        ("todo.project_1_view_999999999", EntityRef(1, 999999999)),
    ],
)
def test_valid_entity_ids(value, ref):
    assert parse_entity_id(value) == ref and ref.entity_id == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        5,
        "",
        "project_1",
        "todo.project_",
        "todo.project_0",
        "todo.project_01",
        "todo.project_1_view_0",
        "todo.project_1_view_01",
        "todo.project_1_view_",
        "todo.project_1_view_2_view_3",
        "todo.project_1000000000",
        "todo.project_-1",
        "todo.project_1\n",
        "todo.project_1 ",
        "todo.project_1/../x",
        "todo.project_1?x=1",
        "todo.project_١",  # an Arabic-Indic digit
        "TODO.project_1",
        "todo.Project_1",
        "light.project_1",
    ],
)
def test_invalid_entity_ids(value):
    assert parse_entity_id(value) is None


@pytest.mark.parametrize("value", [0, -1, 1_000_000_000, True, "1", 1.0, None])
def test_paths_are_built_from_integers_only(value):
    with pytest.raises(ValueError, match="integer"):
        api.project_path(value)
    with pytest.raises(ValueError, match="integer"):
        api.view_tasks_path(1, value)


def test_paths():
    assert api.project_path(3) == "/api/v1/projects/3"
    assert api.project_tasks_path(3) == "/api/v1/projects/3/tasks"
    assert api.view_tasks_path(3, 4) == "/api/v1/projects/3/views/4/tasks"
    assert api.page_query(2, 50, open_only=True) == {"page": "2", "per_page": "50", "filter": "done = false"}
    with pytest.raises(ValueError, match="integer"):
        api.page_query(0, 50)


def test_read_task_keeps_only_what_may_leave():
    raw = {
        "id": 5,
        "title": "T" * 500,
        "done": False,
        "due_date": "2030-05-06T07:08:09+02:00",
        "priority": 4,
        "description": "never",
        "labels": [{"title": "never"}],
        "assignees": [{"username": "never"}],
    }
    task = read_task(raw, bucket="B" * 300)
    assert task == Task(5, "T" * limits.MAX_TITLE, "2030-05-06T05:08:09Z", 4, "B" * limits.MAX_BUCKET_TITLE)
    assert "never" not in repr(task)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"id": 1, "title": "x", "done": True},
        {"id": 0, "title": "x"},
        {"id": True, "title": "x"},
        {"id": "1", "title": "x"},
        {"id": 1, "title": ""},
        {"id": 1, "title": 5},
        {"id": 1},
    ],
)
def test_read_task_drops_what_is_no_open_task(raw):
    assert read_task(raw) is None


def test_odd_values_are_normalised():
    assert read_task({"id": 1, "title": "x", "priority": 99}).priority == 0
    assert read_task({"id": 1, "title": "x", "priority": "3"}).priority == 0
    assert due_text("0001-01-01T00:00:00Z") is None
    assert due_text("not a date") is None
    assert due_text(5) is None
    assert due_text("2030-01-02T10:00:00Z") == "2030-01-02T10:00:00Z"
    assert due_text("2030-01-02T10:00:00") == "2030-01-02T10:00:00Z"


def test_text_is_passed_as_plain_text():
    task = read_task({"id": 1, "title": "<b>bold</b> & <script>alert(1)</script>"})
    assert task.title == "<b>bold</b> & <script>alert(1)</script>"


def test_attributes_and_items():
    snapshot = Snapshot(
        "Name",
        (Task(1, "One", None, 0, "Todo"), Task(2, "Two", "2030-01-02T10:00:00Z", 5, "Todo")),
        buckets=(("Todo", 2), ("Done", 0)),
        truncated=True,
    )
    assert attributes(snapshot, "Name", board=True) == {
        "friendly_name": "Name",
        "buckets": [{"title": "Todo", "count": 2}, {"title": "Done", "count": 0}],
        "truncated": True,
    }
    assert attributes(Snapshot("N", ()), "N", board=False) == {"friendly_name": "N"}
    assert todo_items(snapshot) == [
        {"summary": "One", "uid": "1", "status": "needs_action", "bucket": "Todo"},
        {
            "summary": "Two",
            "uid": "2",
            "status": "needs_action",
            "due": "2030-01-02T10:00:00Z",
            "priority": 5,
            "bucket": "Todo",
        },
    ]
