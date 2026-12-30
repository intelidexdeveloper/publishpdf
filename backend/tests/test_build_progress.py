"""A build's progress as plain steps (app.progress): the step running, how far it is, and when it
has stopped moving."""

from __future__ import annotations

from app import progress


def _states(p):
    return [(s["key"], s["state"]) for s in p["steps"]]


def test_reading_the_pdf_shows_the_page_count():
    p = progress.steps_for("extract: reading page 3 of 37", edition="web")
    assert _states(p)[0] == ("read", "running")
    run = p["steps"][0]
    assert run["detail"] == "Page 3 of 37" and (run["done"], run["total"]) == (3, 37)
    assert all(st == "todo" for _, st in _states(p)[1:])
    assert not p["stuck"]


def test_scanned_pages_say_they_are_read_off_the_scan():
    p = progress.steps_for("extract: reading scanned page 2 of 5", edition="web")
    assert p["steps"][0]["detail"] == "Reading the text on scanned page 2 of 5"


def test_the_exact_look_has_no_design_step_and_draws_every_page():
    p = progress.steps_for("render: building page 1 of 37", edition="exact")
    assert [k for k, _ in _states(p)] == ["read", "build", "save", "check", "ready"]
    assert _states(p)[:2] == [("read", "done"), ("build", "running")]
    assert p["steps"][1]["title"] == "Drawing every page"


def test_the_web_look_designs_then_builds():
    p = progress.steps_for("render: laying out page 4 of 10", edition="web")
    assert _states(p)[:3] == [("read", "done"), ("design", "running"), ("build", "todo")]
    p = progress.steps_for("render: drawing the sections", edition="web")
    assert _states(p)[:3] == [("read", "done"), ("design", "done"), ("build", "running")]


def test_saving_says_how_much_is_saved_not_a_file_count():
    p = progress.steps_for("render: saving file 50 of 200", edition="web")
    run = next(s for s in p["steps"] if s["state"] == "running")
    assert run["key"] == "save" and run["detail"] == "25% saved"


def test_checks_are_named_in_plain_words():
    p = progress.steps_for("validate: Completeness (2 of 2)", edition="web")
    run = next(s for s in p["steps"] if s["state"] == "running")
    assert run["key"] == "check" and run["detail"] == "Making sure nothing on the pages is missing"
    assert p["steps"][-1] == {"key": "ready", "title": "Ready for your review", "state": "todo"}


def test_a_rebuild_does_not_read_the_pdf_again():
    p = progress.steps_for("render: drawing the sections", edition="web", reads_pdf=False)
    assert p["steps"][0]["key"] == "design"


def test_a_step_that_stops_moving_is_said_to_be_stuck():
    p = progress.steps_for("render: building page 1 of 37", edition="exact", idle_seconds=20 * 60)
    assert p["stuck"] and p["idle_minutes"] == 20
    assert not progress.steps_for("render: building page 1 of 37", edition="exact", idle_seconds=60)["stuck"]
    # (waiting in line for a worker is not a stuck step: the screen says that separately)
    assert not progress.steps_for("render", edition="exact", idle_seconds=20 * 60, waiting=True)["stuck"]


def test_an_unknown_or_empty_stage_starts_at_the_first_step():
    for stage in (None, "", "queued", "something new"):
        p = progress.steps_for(stage, edition="web")
        assert _states(p)[0] == ("read", "running")
