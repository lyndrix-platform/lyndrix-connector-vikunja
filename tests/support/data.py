"""A small, obviously synthetic Vikunja dataset for the tests."""

from __future__ import annotations

from tests.support.fake_vikunja import FakeVikunja


def seed(vk: FakeVikunja) -> None:
    """Project 1 with a board (view 11: Todo / Doing / Done), project 2 empty."""
    vk.add_project(1, "Example Project")
    vk.add_task(1, 101, "Test task one", due_date="2030-01-02T10:00:00Z", priority=3)
    vk.add_task(1, 102, "Test task two")
    vk.add_task(1, 103, "Test task three")
    vk.add_task(1, 104, "Test task finished", done=True)
    vk.add_view(1, 10, "List", kind="list")
    vk.add_view(
        1,
        11,
        "Board",
        buckets=[(1, "Todo", [101, 102]), (2, "Doing", [103]), (3, "Done", [104])],
    )
    vk.add_project(2, "Empty Project")
