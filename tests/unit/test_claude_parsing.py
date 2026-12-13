"""Parsing Claude's answers, both back-ends (Anthropic API and the local `claude` CLI), and the request blocks
sent to it. No real calls: the client / subprocess are replaced by stubs fed with recorded answers. Priority 1."""

from __future__ import annotations

import base64
import json
import subprocess
from types import SimpleNamespace

import pytest

import pipeline
from qa_support import DATA, data_url, png_bytes

SCHEMA = pipeline.SCORE_SCHEMA
REAL_CLAUDE_BIN = pipeline._claude_bin   # taken before the autouse fixture blocks it


# ---------------------------------------------------------------- API back-end

class FakeMessages:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.resp


def api(monkeypatch, stop_reason="end_turn", text='{"scores": []}', blocks=None):
    blocks = blocks if blocks is not None else [SimpleNamespace(type="text", text=text)]
    msgs = FakeMessages(SimpleNamespace(stop_reason=stop_reason, content=blocks))
    monkeypatch.setattr(pipeline, "BACKEND", "api")
    monkeypatch.setattr(pipeline, "client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=msgs)))
    return msgs


def test_api_answer_is_parsed_as_json(monkeypatch):
    msgs = api(monkeypatch, text='{"scores": [{"index": 0, "score": 7}]}')
    content = [{"type": "text", "text": "hi"}]
    assert pipeline.claude_json(content, SCHEMA, max_tokens=123, effort="low") == {"scores": [{"index": 0, "score": 7}]}
    kw = msgs.kwargs
    assert kw["model"] == pipeline.MODEL and kw["max_tokens"] == 123 and kw["system"] == pipeline.SYSTEM_PROMPT
    assert kw["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}
    assert kw["messages"] == [{"role": "user", "content": content}]


def test_api_skips_non_text_blocks(monkeypatch):
    api(monkeypatch, blocks=[SimpleNamespace(type="thinking", text="ignored"),
                             SimpleNamespace(type="text", text='{"ok": true}')])
    assert pipeline.claude_json([], SCHEMA) == {"ok": True}


@pytest.mark.parametrize("stop, message", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_api_refusal_and_truncation_raise_readable_errors(monkeypatch, stop, message):
    api(monkeypatch, stop_reason=stop, text='{"scores": [')
    with pytest.raises(RuntimeError, match=message):
        pipeline.claude_json([], SCHEMA)


def test_api_invalid_json_raises(monkeypatch):
    api(monkeypatch, text="Sure! Here are the scores: ...")
    with pytest.raises(json.JSONDecodeError):
        pipeline.claude_json([], SCHEMA)


# ---------------------------------------------------------------- CLI back-end (stream-json)

def cli(monkeypatch, stdout: str, returncode=0, stderr=""):
    seen = {}

    def run(cmd, input, capture_output, text, timeout):
        seen.update(cmd=cmd, input=input, timeout=timeout)
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    monkeypatch.setattr(pipeline, "BACKEND", "cli")
    monkeypatch.setattr(pipeline, "_claude_bin", lambda: "/fake/bin/claude")
    monkeypatch.setattr(pipeline.subprocess, "run", run)
    return seen


def test_cli_structured_output_is_returned(monkeypatch):
    seen = cli(monkeypatch, (DATA / "claude/cli_stream_ok.jsonl").read_text())
    out = pipeline.claude_json([{"type": "text", "text": "x"}], SCHEMA)
    assert out["scores"][0]["score"] == 7 and out["scores"][0]["rig_kind"] == "humanoid"
    cmd = seen["cmd"]
    assert cmd[0] == "/fake/bin/claude" and "-p" in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == SCHEMA
    assert cmd[cmd.index("--tools") + 1] == ""                       # no tools: answer only
    assert "--no-session-persistence" in cmd


def test_cli_strips_cache_control_from_the_message(monkeypatch):
    seen = cli(monkeypatch, (DATA / "claude/cli_stream_ok.jsonl").read_text())
    pipeline.claude_json([{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}], SCHEMA)
    msg = json.loads(seen["input"])
    assert msg["message"]["content"] == [{"type": "text", "text": "x"}] and msg["type"] == "user"


def test_cli_passes_the_model_when_set(monkeypatch):
    seen = cli(monkeypatch, (DATA / "claude/cli_stream_ok.jsonl").read_text())
    monkeypatch.setattr(pipeline, "CLI_MODEL", "sonnet")
    pipeline.claude_json([], SCHEMA)
    assert seen["cmd"][seen["cmd"].index("--model") + 1] == "sonnet"


@pytest.mark.parametrize("fixture, message", [
    ("cli_stream_error.jsonl", "Credit balance is too low"),
    ("cli_stream_no_structured.jsonl", "prose instead of JSON"),
])
def test_cli_error_results_raise_with_claudes_message(monkeypatch, fixture, message):
    cli(monkeypatch, (DATA / "claude" / fixture).read_text())
    with pytest.raises(RuntimeError, match=message):
        pipeline.claude_json([], SCHEMA)


def test_cli_without_a_result_event_reports_exit_code_and_stderr(monkeypatch):
    cli(monkeypatch, '{"type": "system"}\n', returncode=1, stderr="Not logged in")
    with pytest.raises(RuntimeError, match=r"exit 1.*Not logged in"):
        pipeline.claude_json([], SCHEMA)


def test_missing_cli_says_how_to_fix_it(monkeypatch):
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: None)
    monkeypatch.setattr(pipeline.os.path, "expanduser", lambda p: "/nonexistent/claude")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        REAL_CLAUDE_BIN()


# ---------------------------------------------------------------- request blocks

def test_image_block_from_data_url_keeps_media_type():
    b = pipeline._image_block("data:image/webp;base64,QUJD")
    assert b == {"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": "QUJD"}}


@pytest.mark.parametrize("head, media", [
    (b"\x89PNG\r\n\x1a\n" + b"0" * 8, "image/png"),
    (b"RIFF0000WEBPVP8 ", "image/webp"),
    (b"GIF89a" + b"0" * 10, "image/gif"),
    (b"\xff\xd8\xff\xe0" + b"0" * 10, "image/jpeg"),
    (b"unknown bytes", "image/jpeg"),
])
def test_image_block_from_bytes_sniffs_media_type(head, media):
    b = pipeline._image_block(head)
    assert b["source"]["media_type"] == media and base64.b64decode(b["source"]["data"]) == head


def test_reference_images_are_shrunk_for_scoring():
    from PIL import Image
    import io
    big = "data:image/png;base64," + base64.b64encode(png_bytes(size=(2000, 1000))).decode()
    im = Image.open(io.BytesIO(pipeline._small_ref(big)))
    assert im.format == "JPEG" and max(im.size) == 512 and im.size == (512, 256)


def test_brief_schema_limits_sources_to_the_enabled_ones():
    s = pipeline.brief_schema(["sketchfab", "polyhaven"])
    assert s["properties"]["sources"]["items"]["enum"] == ["sketchfab", "polyhaven"]
    assert set(s["required"]) == set(s["properties"]) and s["additionalProperties"] is False


def test_score_schema_requires_every_field_the_results_page_reads():
    item = SCHEMA["properties"]["scores"]["items"]
    assert set(item["required"]) == {"index", "score", "reason", "ip_risk", "riggable", "rig_kind"}
    assert item["properties"]["rig_kind"]["enum"] == ["humanoid", "quadruped", "other_creature", "none"]


def test_analyze_style_sends_images_first_then_the_instructions(fake_claude):
    brief = pipeline.analyze_style("chunky toy", "heroes", [data_url(), data_url()], ["sketchfab", "polypizza"])
    kind, content, schema = fake_claude.calls[0]
    assert kind == "brief" and [b["type"] for b in content] == ["image", "image", "text"]
    text = content[-1]["text"]
    assert "chunky toy" in text and "heroes" in text and "style references" in text
    assert "Never put names of games, franchises" in text           # the fan-art rule reaches Claude
    assert "- sketchfab:" in text and "- polyhaven:" not in text      # only the enabled sources are offered
    assert brief["sources"] == ["sketchfab", "polypizza"] and brief["is_character"] is True


def test_score_batch_labels_each_candidate_and_asks_for_ip_risk(fake_claude, candidate):
    batch = [(3, candidate(name="Knight"), png_bytes()), (4, candidate(name="Chair", faces=None), png_bytes())]
    out = pipeline._score_batch([{"type": "text", "text": "PREFIX"}], batch, subject="")
    _, content, _ = fake_claude.calls[0]
    texts = [b["text"] for b in content if b["type"] == "text"]
    assert texts[0] == "PREFIX"
    assert 'Candidate 3: "Knight" (1000 faces)' in texts and 'Candidate 4: "Chair" (? faces)' in texts
    assert "ip_risk" in texts[-1] and "judge style only" in texts[-1]
    assert [s["index"] for s in out] == [3, 4] and out[0]["score"] == 9


def test_score_batch_counts_subject_when_given(fake_claude, candidate):
    pipeline._score_batch([], [(0, candidate(), png_bytes())], subject="treasure chests")
    assert "The team wants: treasure chests" in fake_claude.calls[0][1][-1]["text"]
