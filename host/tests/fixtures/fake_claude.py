"""Stand-in for the Claude Code CLI in offline tests (never talks to a model). Driven by environment variables:

  FAKE_CLAUDE_LOG      append one JSON line per invocation: argv, stdin, names of CLAUDE* variables it saw
  FAKE_CLAUDE_STDOUT   file whose text is written to stdout (the CLI's JSON envelope, or anything else)
  FAKE_CLAUDE_EXIT     exit code (default 0)
  FAKE_CLAUDE_SLEEP    seconds to wait before answering (timeout tests)
  FAKE_CLAUDE_VERSION  answer to --version (default "9.9.9 (Claude Code)")
Like the real CLI, it refuses to make a call when CLAUDECODE is set (started inside a Claude Code session).
"""
import json
import os
import sys
import time

args = sys.argv[1:]
version = args == ["--version"]
stdin = "" if version else sys.stdin.read()
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": args, "stdin": stdin,
                            "env_names": sorted(k for k in os.environ if k.startswith("CLAUDE"))}) + "\n")
if version:
    print(os.environ.get("FAKE_CLAUDE_VERSION", "9.9.9 (Claude Code)"))
    sys.exit(0)
if os.environ.get("CLAUDECODE"):
    sys.stderr.write("Error: Claude Code cannot be launched inside another Claude Code session.\n")
    sys.exit(1)
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
out = os.environ.get("FAKE_CLAUDE_STDOUT")
if out:
    with open(out, encoding="utf-8") as f:
        sys.stdout.write(f.read())
sys.exit(int(os.environ.get("FAKE_CLAUDE_EXIT", "0")))
