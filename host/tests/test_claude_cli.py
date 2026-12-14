"""samestop draft --provider claude-code-cli, offline: a stub CLI (fixtures/fake_claude.py) stands in for `claude`."""
import codecs
import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from samestop import claude_cli
from samestop.catalog import load_catalog
from samestop.cli import main
from samestop.mapping import CACHED_DRAFT, OUTPUT_SCHEMA, SYSTEM, build_request
from samestop.mcapio import inventory

ROOT = Path(__file__).resolve().parents[2]
CATALOG = str(ROOT / "catalog" / "samestop-amr_v1.json")
MCAP = str(ROOT / "recordings" / "ramp_sag.mcap")
STUB = Path(__file__).resolve().parent / "fixtures" / "fake_claude.py"
DRAFT = {k: v for k, v in json.load(open(CACHED_DRAFT, encoding="utf-8")).items() if k != "_provenance"}
PROV_KEYS = {"kind", "model", "effort", "cli", "at", "prompt_sha256", "via"}
SESSION_ENV = {"CLAUDECODE": "1", "CLAUDE_PID": "4242", "CLAUDE_EFFORT": "max", "CLAUDE_CODE_ENTRYPOINT": "cli",
               "CLAUDE_CODE_SESSION_ID": "parent-session"}
CLI_VERSION = ("--cli-version", "2.1.346 (Claude Code)")


@pytest.fixture(scope="module")
def user():
    return build_request(inventory(MCAP), load_catalog(CATALOG))["messages"][0]["content"]


@pytest.fixture
def stub(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    # hermetic: no CLAUDE* variable of the machine running the tests (a login token, an install path) gets in
    for name in [k for k in os.environ if k.startswith("CLAUDE")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SAMESTOP_CLAUDE_CMD", shlex.join([sys.executable, str(STUB)]))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    # what a parent Claude Code session puts in the environment
    for name, value in SESSION_ENV.items():
        monkeypatch.setenv(name, value)

    def answer(envelope=None, raw=None, exit=0):
        p = tmp_path / "stub_stdout.txt"
        p.write_text(raw if raw is not None else json.dumps(envelope), encoding="utf-8")
        monkeypatch.setenv("FAKE_CLAUDE_STDOUT", str(p))
        monkeypatch.setenv("FAKE_CLAUDE_EXIT", str(exit))

    def calls():
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    return SimpleNamespace(answer=answer, calls=calls)


def envelope(**kw):
    """the shape of `claude -p --output-format json`; account/cost/usage fields must never reach the draft"""
    e = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 98765, "num_turns": 2,
         "result": "", "session_id": "sess-MUST-NOT-LEAK", "total_cost_usd": 0.987654,
         "usage": {"input_tokens": 31337, "output_tokens": 4242},
         "modelUsage": {"claude-opus-5-5": {"inputTokens": 31337, "outputTokens": 4242, "costUSD": 0.987654}}}
    e.update(kw)
    return e


def draft_argv(out, *extra):
    return ["draft", MCAP, CATALOG, str(out), "--provider", "claude-code-cli", *extra]


def check_draft(out, user, via, cli="Claude Code 9.9.9", model="claude-opus-5-5"):
    text = out.read_text(encoding="utf-8")
    m = yaml.safe_load(text)
    assert len(m["entries"]) == len(DRAFT["entries"]) and len(m["ignore"]) == len(DRAFT["ignore"])
    assert all(e["approved"] is False for e in m["entries"] + m["ignore"])
    assert m["approval"] is None
    p = m["drafted_by"]
    assert set(p) == PROV_KEYS
    assert (p["kind"], p["model"], p["effort"], p["cli"], p["via"]) == ("claude-code-cli", model, "high", cli, via)
    assert p["prompt_sha256"] == hashlib.sha256((SYSTEM + user).encode("utf-8")).hexdigest()
    for leak in ("sess-MUST-NOT-LEAK", "0.987654", "98765", "31337", "4242", "cost", "usage", "session"):
        assert leak not in text


def flag(argv, name):
    return argv[argv.index(name) + 1]


def test_structured_output_via_subprocess(tmp_path, stub, user):
    stub.answer(envelope(structured_output=DRAFT))
    out = tmp_path / "d.yaml"
    assert main(draft_argv(out, "--yes-call-api")) in (None, 0)
    check_draft(out, user, "subprocess")
    calls = stub.calls()
    assert [c["argv"] for c in calls][0] == ["--version"]
    (call,) = [c for c in calls if c["argv"] != ["--version"]]
    argv = call["argv"]
    assert call["stdin"] == user and user not in argv  # the user prompt goes on stdin, not argv
    assert "-p" in argv and flag(argv, "--output-format") == "json"
    assert flag(argv, "--json-schema") == json.dumps(OUTPUT_SCHEMA, separators=(",", ":"))
    assert (flag(argv, "--model"), flag(argv, "--effort")) == ("claude-opus-5-5", "high")
    assert flag(argv, "--system-prompt") == SYSTEM
    assert flag(argv, "--tools") == ""
    for f in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands", "--safe-mode"):
        assert f in argv
    assert "--bare" not in argv  # --bare skips the OAuth login
    assert not (tmp_path / "d.yaml.cli").exists()


def test_child_env_has_no_session_variables(tmp_path, stub):
    stub.answer(envelope(structured_output=DRAFT))
    assert main(draft_argv(tmp_path / "d.yaml", "--yes-call-api")) in (None, 0)
    calls = stub.calls()
    assert len(calls) == 2
    for c in calls:  # the --version check and the call: none of the session's variables (SESSION_ENV)
        assert c["env_names"] == [], c["env_names"]


def test_child_env_keeps_login_and_install_settings(tmp_path, stub, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "t")
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", "C:/Git/bin/bash.exe")
    stub.answer(envelope(structured_output=DRAFT))
    assert main(draft_argv(tmp_path / "d.yaml", "--yes-call-api")) in (None, 0)
    for c in stub.calls():
        assert c["env_names"] == ["CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_OAUTH_TOKEN"]


def test_child_env_unit():
    env = claude_cli.child_env({**SESSION_ENV, "CLAUDE_CODE_SESSION_ID": "x", "PATH": "/usr/bin", "HOME": "/root",
                                "CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_CODE_GIT_BASH_PATH": "g"})
    assert env == {"PATH": "/usr/bin", "HOME": "/root", "CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_CODE_GIT_BASH_PATH": "g"}


def test_command_from_env():
    assert claude_cli.base_command({}) == ["claude"]
    assert claude_cli.base_command({"SAMESTOP_CLAUDE_CMD": "/opt/my claude/wrap.sh"}) == ["/opt/my", "claude/wrap.sh"]
    assert claude_cli.base_command({"SAMESTOP_CLAUDE_CMD": "'/opt/my claude/wrap.sh' --x"}) == ["/opt/my claude/wrap.sh", "--x"]


def test_result_text_with_fenced_json(tmp_path, stub, user):
    stub.answer(envelope(result="Here is the draft.\n```json\n" + json.dumps(DRAFT, indent=1) + "\n```\n"))
    out = tmp_path / "d.yaml"
    assert main(draft_argv(out, "--yes-call-api")) in (None, 0)
    check_draft(out, user, "subprocess")


def test_result_text_plain_json(tmp_path, stub, user):
    stub.answer(envelope(result=json.dumps(DRAFT)))
    out = tmp_path / "d.yaml"
    assert main(draft_argv(out, "--yes-call-api")) in (None, 0)
    check_draft(out, user, "subprocess")


@pytest.mark.parametrize("kw, text", [
    ({"is_error": True, "result": "Invalid API key - please run /login"}, "Invalid API key - please run /login"),
    ({"is_error": True, "subtype": "error_during_execution", "result": None, "errors": ["model refused"]}, "model refused"),
    ({"subtype": "error_max_structured_output_retries", "errors": ["no valid structured output"]},
     "error_max_structured_output_retries"),
])
def test_error_envelope_is_a_clean_exit(tmp_path, stub, kw, text):
    stub.answer(envelope(**kw), exit=1)
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out, "--yes-call-api"))
    assert text in str(ex.value.code)
    assert not out.exists()


def test_non_json_stdout_is_a_clean_exit(tmp_path, stub):
    stub.answer(raw="Error: Claude Code cannot be launched inside another Claude Code session.\n", exit=1)
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out, "--yes-call-api"))
    msg = str(ex.value.code)
    assert "not JSON" in msg and "cannot be launched" in msg
    assert not out.exists()


def test_result_without_json_is_a_clean_exit(tmp_path, stub):
    stub.answer(envelope(result="I cannot help with that."))
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(tmp_path / "d.yaml", "--yes-call-api"))
    assert "not JSON" in str(ex.value.code)


def test_invalid_draft_is_rejected(tmp_path, stub):
    bad = dict(DRAFT, entries=[dict(DRAFT["entries"][0], confidence=7)])
    stub.answer(envelope(structured_output=bad))
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(tmp_path / "d.yaml", "--yes-call-api"))
    assert "draft rejected" in str(ex.value.code)


def test_timeout_is_a_clean_exit(tmp_path, stub, monkeypatch):
    assert claude_cli.TIMEOUT_S == 15 * 60
    stub.answer(envelope(structured_output=DRAFT))
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "10")
    monkeypatch.setattr(claude_cli, "TIMEOUT_S", 0.5)
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(tmp_path / "d.yaml", "--yes-call-api"))
    assert "timed out" in str(ex.value.code)


def test_without_yes_call_api_writes_cli_dir_and_never_calls(tmp_path, stub, user):
    stub.answer(envelope(structured_output=DRAFT))
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out))
    assert ex.value.code not in (None, 0) and "no call was made" in str(ex.value.code)
    assert stub.calls() == []  # not even --version
    assert not out.exists()
    d = tmp_path / "d.yaml.cli"
    assert sorted(p.name for p in d.iterdir()) == ["command.txt", "schema.json", "system.txt", "user.txt"]
    assert (d / "system.txt").read_text(encoding="utf-8") == SYSTEM
    assert (d / "user.txt").read_text(encoding="utf-8") == user
    assert json.loads((d / "schema.json").read_text(encoding="utf-8")) == OUTPUT_SCHEMA
    line = (d / "command.txt").read_text(encoding="utf-8")
    argv = shlex.split(line)
    assert argv[:2] == [sys.executable, str(STUB)] and argv[2] == "-p"
    assert flag(argv, "--system-prompt") == SYSTEM and flag(argv, "--tools") == ""
    assert json.loads(flag(argv, "--json-schema")) == OUTPUT_SCHEMA
    assert user not in line


def test_envelope_file(tmp_path, stub, user):
    env_file = tmp_path / "envelope.json"
    env_file.write_text(json.dumps(envelope(structured_output=DRAFT, modelUsage={
        "claude-opus-5-5-20261201": {"inputTokens": 31337, "outputTokens": 4242}})), encoding="utf-8")
    out = tmp_path / "d.yaml"
    assert main(draft_argv(out, "--envelope", str(env_file), "--cli-version", "2.1.346 (Claude Code)")) in (None, 0)
    check_draft(out, user, "envelope file", cli="Claude Code 2.1.346", model="claude-opus-5-5-20261201")
    assert stub.calls() == []


def test_envelope_without_cli_version_is_refused(tmp_path, stub):
    """The CLI on this machine is usually not the one that wrote the envelope: its version is never asked for."""
    env_file = tmp_path / "envelope.json"
    env_file.write_text(json.dumps(envelope(structured_output=DRAFT)), encoding="utf-8")
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out, "--envelope", str(env_file)))
    assert "--envelope needs --cli-version" in str(ex.value.code)
    assert stub.calls() == [] and not out.exists()


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le-bom", "utf-16-be-bom"])
def test_envelope_file_with_a_bom(tmp_path, stub, user, encoding):
    """PowerShell writes UTF-8 with a BOM (7+) or UTF-16 with a BOM (5.1)"""
    text = json.dumps(envelope(structured_output=DRAFT))
    data = {"utf-8-sig": lambda: text.encode("utf-8-sig"), "utf-16": lambda: text.encode("utf-16"),
            "utf-16-le-bom": lambda: codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
            "utf-16-be-bom": lambda: codecs.BOM_UTF16_BE + text.encode("utf-16-be")}[encoding]()
    env_file = tmp_path / "envelope.json"
    env_file.write_bytes(data)
    out = tmp_path / "d.yaml"
    assert main(draft_argv(out, "--envelope", str(env_file), *CLI_VERSION)) in (None, 0)
    check_draft(out, user, "envelope file", cli="Claude Code 2.1.346")


@pytest.mark.parametrize("what", ["missing", "folder", "not text"])
def test_envelope_file_unreadable_is_a_clean_exit(tmp_path, stub, what):
    env_file = tmp_path / "envelope.json"
    if what == "folder":
        env_file.mkdir()
    elif what == "not text":
        env_file.write_bytes(b"\xff\xfe\x00\xd8")    # a UTF-16 BOM and half a surrogate pair
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(tmp_path / "d.yaml", "--envelope", str(env_file), *CLI_VERSION))
    msg = str(ex.value.code)
    assert msg.startswith("claude-code-cli: ") and str(env_file) in msg, msg
    assert stub.calls() == []


@pytest.mark.parametrize("bad", [
    lambda e: {k: v for k, v in e.items() if k != "target"},
    lambda e: {k: v for k, v in e.items() if k != "scale"},
    lambda e: dict(e, offset="zero"),
    lambda e: "not an object",
])
def test_malformed_entry_in_the_result_text_is_a_clean_exit(tmp_path, stub, bad):
    """The result-text fallback is not held to the schema by the CLI: a malformed entry is refused, never a KeyError."""
    d = dict(DRAFT, entries=[bad(DRAFT["entries"][0])] + DRAFT["entries"][1:])
    stub.answer(envelope(result=json.dumps(d)))
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out, "--yes-call-api"))
    assert str(ex.value.code).startswith("draft rejected: ") and "entries[1]" in str(ex.value.code)
    assert not out.exists()


def test_malformed_ignore_line_is_a_clean_exit(tmp_path, stub):
    d = dict(DRAFT, ignore=[{"reason": "no source"}] + DRAFT["ignore"])
    stub.answer(envelope(result=json.dumps(d)))
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(tmp_path / "d.yaml", "--yes-call-api"))
    assert "draft rejected: " in str(ex.value.code) and "ignore[1]" in str(ex.value.code)


def test_no_call_message_is_a_runnable_recipe(tmp_path, stub, user):
    """The recipe the no-call message prints, run as printed, makes the envelope that --envelope then reads."""
    stub.answer(envelope(structured_output=DRAFT))
    out = tmp_path / "d.yaml"
    with pytest.raises(SystemExit) as ex:
        main(draft_argv(out))
    msg = str(ex.value.code)
    assert "MSYS_NO_PATHCONV=1" in msg and "--envelope" in msg and "--cli-version" in msg
    (line,) = [x.strip() for x in msg.splitlines() if "bash -c " in x]
    # the CLI refuses to start inside a Claude Code session: the recipe drops the session's variables first
    assert line.startswith("env -u CLAUDECODE ") and " bash -c " in line, line
    assert os.environ["CLAUDECODE"] == "1"   # the shell the recipe runs in is a session's child
    r = subprocess.run(["bash", "-c", line], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    env_file = tmp_path / "d.yaml.cli" / "envelope.json"
    assert json.loads(env_file.read_text(encoding="utf-8"))["structured_output"] == DRAFT
    (call,) = stub.calls()
    assert call["stdin"] == user and call["argv"][0] == "-p"
    assert not set(call["env_names"]) & claude_cli.SESSION_VARS, call["env_names"]
    assert main(draft_argv(out, "--envelope", str(env_file), *CLI_VERSION)) in (None, 0)
    check_draft(out, user, "envelope file", cli="Claude Code 2.1.346")


def test_cli_dir_is_gitignored():
    for p in ("cases/SS-0001-ramp-sag/mapping.draft.yaml.cli/command.txt", "x.yaml.cli/user.txt"):
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", p])
        assert r.returncode == 0, p


def test_help_says_an_api_key_in_the_environment_is_billed(capsys):
    with pytest.raises(SystemExit):
        main(["draft", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "ANTHROPIC_API_KEY" in text and "bill" in text


def test_envelope_refused_with_other_provider_or_with_yes_call_api(tmp_path, stub):
    env_file = tmp_path / "envelope.json"
    env_file.write_text(json.dumps(envelope(structured_output=DRAFT)), encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["draft", MCAP, CATALOG, str(tmp_path / "d.yaml"), "--provider", "cached", "--envelope", str(env_file)])
    with pytest.raises(SystemExit):
        main(draft_argv(tmp_path / "d.yaml", "--envelope", str(env_file), "--yes-call-api", *CLI_VERSION))
    assert stub.calls() == []


def test_model_used():
    assert claude_cli.model_used({}, "claude-opus-5-5") == "claude-opus-5-5"
    assert claude_cli.model_used({"modelUsage": {}}, "claude-opus-5-5") == "claude-opus-5-5"
    mu = {"claude-haiku-4-5": {"outputTokens": 12}, "claude-opus-5-5": {"outputTokens": 9000}}
    assert claude_cli.model_used({"modelUsage": mu}, "x") == "claude-opus-5-5"


def test_version_label():
    assert claude_cli.version_label("2.1.346 (Claude Code)\n") == "Claude Code 2.1.346"
    assert claude_cli.version_label("2.1.346") == "Claude Code 2.1.346"
