"""Mapping draft through the Claude Code CLI (`claude -p`) on the engineer's own login; no API key in this repo.

The CLI gets the request that build_request() makes: same system prompt, user message (on stdin), output schema,
model and effort. The draft records which model and CLI made it and a hash of the prompt; account, cost, token,
duration and session fields of the CLI output are never copied into it. The CLI gets this process's environment
without the variables of a running Claude Code session: an ANTHROPIC_API_KEY set there is passed on, and the CLI
then uses (and bills) that key instead of the login.

--envelope FILE reads a saved `claude -p --output-format json` output (UTF-8, UTF-8 with a BOM, or UTF-16 with a
BOM, as PowerShell writes it) and needs --cli-version: the version of the CLI that wrote it is never guessed from the
CLI installed here.
"""
import codecs
import json
import os
import re
import shlex
import subprocess

from .util import now, sha256_text

TIMEOUT_S = 15 * 60
VERSION_TIMEOUT_S = 60
# set by a running Claude Code session for its children; the CLI refuses to start nested inside a session
SESSION_VARS = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"}
KEEP_VARS = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"}  # login / install settings, not session state


def base_command(environ=None):
    environ = os.environ if environ is None else environ
    s = environ.get("SAMESTOP_CLAUDE_CMD", "").strip()
    return shlex.split(s) if s else ["claude"]


def child_env(environ=None):
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items()
            if k not in SESSION_VARS and not (k.startswith("CLAUDE_CODE_") and k not in KEEP_VARS)}


def request_parts(req):
    """system, user, schema, model, effort of a build_request() request"""
    oc = req["output_config"]
    return req["system"], req["messages"][0]["content"], oc["format"]["schema"], req["model"], oc["effort"]


def build_argv(cmd, req):
    system, _, schema, model, effort = request_parts(req)
    return [*cmd, "-p", "--output-format", "json",
            "--json-schema", json.dumps(schema, separators=(",", ":")),
            "--model", model, "--effort", effort,
            "--system-prompt", system,
            "--tools", "",               # no tools
            "--strict-mcp-config",       # no MCP servers (none given with --mcp-config)
            "--no-session-persistence",
            "--disable-slash-commands",
            "--safe-mode"]               # no CLAUDE.md, hooks or plugins added to the prompt; login works as usual


def write_cli_dir(d, req, argv):
    system, user, schema, _, _ = request_parts(req)
    os.makedirs(d, exist_ok=True)
    for name, text in (("system.txt", system), ("user.txt", user), ("schema.json", json.dumps(schema, indent=1) + "\n"),
                       ("command.txt", shlex.join(argv) + "\n")):
        with open(os.path.join(d, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


def _run(argv, stdin_text, env, timeout):
    try:
        return subprocess.run(argv, input=stdin_text, stdin=None if stdin_text is not None else subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                              timeout=timeout)
    except FileNotFoundError:
        raise SystemExit(f"claude-code-cli: command not found: {argv[0]} (set SAMESTOP_CLAUDE_CMD)")
    except subprocess.TimeoutExpired:
        raise SystemExit(f"claude-code-cli: no answer within {timeout} s; the call timed out and was stopped")


def version_label(text):
    m = re.search(r"\d+\.\d+\.\d+\S*", text)
    return "Claude Code " + (m.group(0) if m else text.strip().splitlines()[0])


def cli_version(cmd, env):
    r = _run([*cmd, "--version"], None, env, VERSION_TIMEOUT_S)
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit(f"claude-code-cli: `{shlex.join(cmd)} --version` failed (exit {r.returncode}): "
                         f"{r.stderr.strip()[-300:]} (or pass --cli-version)")
    return version_label(r.stdout)


def _load_json(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    lines = [x for x in text.splitlines() if x.strip()]
    try:
        return json.loads(lines[-1]) if lines else None  # the envelope is the last line if anything came before it
    except json.JSONDecodeError:
        return None


def _draft_from_text(text):
    m = re.search(r"```(?:json)?[ \t]*\n(.*?)\n[ \t]*```", text, re.S)
    try:
        return json.loads(m.group(1) if m else text)
    except json.JSONDecodeError:
        raise SystemExit("claude-code-cli: no structured_output and the result text is not JSON: " + text.strip()[:300])


def read_envelope(path):
    """a saved CLI output -> its text: UTF-8, or UTF-8 / UTF-16 (LE or BE) with a BOM; anything else, or a file
    that cannot be read, is a clean SystemExit"""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SystemExit(f"claude-code-cli: cannot read the envelope file {path}: {e.strerror or e}") from None
    if raw.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8"
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError as e:
        raise SystemExit(f"claude-code-cli: the envelope file {path} is not UTF-8 or UTF-16 text ({e.reason})") from None


def no_call_message(cmd, cli_dir):
    """what to do without --yes-call-api: the request is in cli_dir; a recipe that runs it as printed"""
    q = shlex.quote
    env_file = os.path.join(cli_dir, "envelope.json")
    unset = " ".join(f"-u {v}" for v in sorted(SESSION_VARS))   # the CLI refuses to start inside a session
    return (f"no call was made (claude-code-cli needs --yes-call-api, or --envelope FILE with a saved output). "
            f"Request written to {cli_dir}/. To make the call yourself, run (on Git Bash, put MSYS_NO_PATHCONV=1 "
            f"in front):\n"
            f"  env {unset} bash -c \"$(cat {q(os.path.join(cli_dir, 'command.txt'))})\" "
            f"< {q(os.path.join(cli_dir, 'user.txt'))} "
            f"> {q(env_file)}\n"
            f"then the same samestop draft again with: --envelope {q(env_file)} "
            f"--cli-version \"$({shlex.join(cmd)} --version)\"")


def parse_envelope(text, context=""):
    """-> (draft dict, envelope dict); every failure is a SystemExit with the CLI's own error text"""
    env = _load_json(text)
    if isinstance(env, list):  # --verbose prints every message; the result envelope is the last one
        env = next((x for x in reversed(env) if isinstance(x, dict) and x.get("type") == "result"), None)
    if not isinstance(env, dict):
        raise SystemExit(f"claude-code-cli: CLI output is not JSON{context}: " + (text.strip()[:300] or "(empty)"))
    if env.get("is_error") or env.get("subtype") != "success":
        why = env.get("result") or "; ".join(str(x) for x in env.get("errors") or []) or "no error text"
        raise SystemExit(f"claude-code-cli: the CLI reported an error ({env.get('subtype')}): {why}")
    d = env.get("structured_output")
    if d is None:
        d = _draft_from_text(env.get("result") or "")
    if not isinstance(d, dict):
        raise SystemExit("claude-code-cli: the draft is not a JSON object")
    return d, env


def model_used(env, requested):
    """the model that answered: the model-usage key with the most output, else the one requested"""
    mu = env.get("modelUsage")
    if not isinstance(mu, dict) or not mu:
        return requested
    return max(mu, key=lambda k: mu[k].get("outputTokens", 0) if isinstance(mu[k], dict) else 0)


def draft(req, out, yes_call_api=False, envelope=None, cli_version_text=None):
    """-> (draft dict, provenance); without --yes-call-api or --envelope only <out>.cli/ is written"""
    system, user, _, model, effort = request_parts(req)
    cmd = base_command()
    argv = build_argv(cmd, req)
    if envelope and yes_call_api:
        raise SystemExit("claude-code-cli: use either --envelope (no call) or --yes-call-api (call), not both")
    if envelope:
        if not cli_version_text:
            raise SystemExit("claude-code-cli: --envelope needs --cli-version, the `claude --version` of the CLI that "
                             "wrote the envelope (the CLI installed here may be another one)")
        text = read_envelope(envelope)
        label = version_label(cli_version_text)
        d, env = parse_envelope(text, f" ({envelope})")
        via = "envelope file"
    elif yes_call_api:
        cenv = child_env()
        label = version_label(cli_version_text) if cli_version_text else cli_version(cmd, cenv)
        r = _run(argv, user, cenv, TIMEOUT_S)
        d, env = parse_envelope(r.stdout, f" (exit {r.returncode}; stderr: {r.stderr.strip()[-300:]})")
        via = "subprocess"
    else:
        cli_dir = out + ".cli"
        write_cli_dir(cli_dir, req, argv)
        raise SystemExit(no_call_message(cmd, cli_dir))
    prov = {"kind": "claude-code-cli", "model": model_used(env, model), "effort": effort, "cli": label, "at": now(),
            "prompt_sha256": sha256_text(system + user), "via": via}
    return d, prov
