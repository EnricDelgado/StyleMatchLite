"""Background job state (server.start_job): every long operation (search, score more, animate) runs as a job the
page polls. Status must go running -> done | error, with the log and the result or a readable error. Priority 2."""

from __future__ import annotations

import threading
import time

import pytest

import server


def wait(job_id: str, timeout: float = 5.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = server.JOBS[job_id]
        if job["status"] != "running":
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} still running")


def test_job_runs_in_the_background_and_reports_done():
    gate = threading.Event()

    def work(params, log):
        log("step 1")
        gate.wait(2)
        log("step 2")
        return {"echo": params["x"]}

    job_id = server.start_job({"x": 42}, work)
    assert server.JOBS[job_id]["status"] == "running"       # start_job returns before the work ends
    gate.set()
    job = wait(job_id)
    assert job == {"status": "done", "log": ["step 1", "step 2"], "result": {"echo": 42}, "error": None}


def test_job_error_keeps_the_log_and_a_readable_message():
    def work(params, log):
        log("downloading")
        raise RuntimeError("Blender not found. Install it or set BLENDER_BIN.")

    job = wait(server.start_job({}, work))
    assert job["status"] == "error" and job["result"] is None
    assert job["error"] == "RuntimeError: Blender not found. Install it or set BLENDER_BIN."
    assert job["log"] == ["downloading"]


def test_job_ids_are_short_unique_and_alphanumeric():
    ids = {server.start_job({}, lambda p, log: None) for _ in range(50)}
    assert len(ids) == 50 and all(len(i) == 10 and i.isalnum() for i in ids)


def test_default_job_is_the_search_pipeline(monkeypatch):
    seen = {}
    monkeypatch.setattr(server.pipeline, "run", lambda params, log: seen.setdefault("params", params) or "ok")
    wait(server.start_job({"q": 1}))
    assert seen["params"] == {"q": 1}


@pytest.mark.parametrize("value", [None, 0, "", [], {}])
def test_falsy_results_still_finish_as_done(value):
    job = wait(server.start_job({}, lambda p, log: value))
    assert job["status"] == "done" and job["result"] == value
