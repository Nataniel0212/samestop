"""tools/claims-lint.sh on small git repos. Most probe lines are put together at run time from templates and separate
word lists ("{}" is the subject); this file holds the rule's words as data, so the lint leaves it out (SELF)."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "claims-lint.sh"
FIGURE = "5"

SUBJECTS = ("QPP", "SLM", "playback-tool", "OS", "os")
TIMING = ("latency", "ms", "us", "ns", "µs", "μs", "bus", "frames evaluated", "msgs/s", "restart duration")
COMPARE = ("DDS", "rosbag", "ros2 bag")
QPP, SLM, TOOL, OS_UP, OS_LOW = SUBJECTS
LATENCY, MS = TIMING[0], TIMING[1]


def lint(root, *args):
    r = subprocess.run(["bash", str(SCRIPT), *args], env={**os.environ, "CLAIMS_LINT_ROOT": str(root)},
                       capture_output=True, text=True)
    return r.returncode, r.stdout.splitlines()


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    shutil.copy(ROOT / ".gitignore", tmp_path)
    return tmp_path


def put(root, rel, *lines):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")


def test_clean(repo):
    put(repo, "README.md", "SameStop", "stop samples and stop counts only")
    rc, out = lint(repo)
    assert rc == 0 and out[-1] == "claims-lint: clean (1 files)"


def test_timing_word_next_to_a_subject(repo):
    put(repo, "README.md", "SameStop", f"{QPP} {LATENCY}")
    rc, out = lint(repo)
    assert rc == 1
    assert out == [f'README.md:2: timing word "{LATENCY}" near "{QPP}": {QPP} {LATENCY}',
                   "claims-lint: 1 finding(s) in 1 file(s)"]


@pytest.mark.parametrize("gap,found", [(1, True), (2, False)])
def test_proximity(repo, gap, found):
    lines = ["a", "b", QPP] + ["c"] * (gap - 1) + [LATENCY]
    put(repo, "README.md", *lines)
    rc, out = lint(repo)
    if found:
        assert rc == 1 and out[0].startswith(f'README.md:4: timing word "{LATENCY}" near "{QPP}"')
    else:
        assert rc == 0


@pytest.mark.parametrize("line,found", [
    (f"{QPP} t_rec_{MS} frame_period_{MS} HOLD_MIN_{MS.upper()}", False),
    (f"{OS_UP} {MS}", True), (f"{OS_LOW} {MS}", False),
    *[(f"{SLM} {FIGURE}{u}", True) for u in TIMING[1:6]],
    (f"{SLM} {TIMING[6]}", False),
    *[(f"{TOOL} {p}", True) for p in TIMING[7:]],
])
def test_words(repo, line, found):
    put(repo, "README.md", line)
    rc, out = lint(repo)
    assert rc == (1 if found else 0), out


# R45: restart, run-duration and rate phrasing the first word list missed. "{}" is a subject word, put in at run time
# from R45_SUBJECTS (same position), so no line of this file holds a subject word next to a figure.
QNX = "QNX"
R45_MISSES = ("{} restarted the stop logic in 0.3 s", "{} restarts it within a second", "{} restart took 300 msec",
              "restarted by {} in under 1 s", "the replay ran for 90 seconds on {}", "{} publishes at 50 Hz",
              "{} sustains 50 fps", "{} lost 0 of 4500 samples", "{} missed none", "{} ran 2 min",
              "{} ran for 60 minutes", "{} at kHz rates", "{} took seconds", "{} at 1.5 kHz", "{} 50Hz")
R45_SUBJECTS = (SLM, SLM, SLM, SLM, QNX, QPP, QPP, QPP, QPP, OS_UP, QNX, QPP, SLM, QPP, TOOL)
# lines that must stay clean next to a subject word: a number inside an identifier, an ordinal "second", a figure
# followed by more letters, the new words inside identifiers
R45_CLEAN = ("{} rule_v2_sustained_2s()", "{} a second START line", "{} 2 sessions, 4 classes", "{} lost_count DRIVELOST",
             "{} v2s missed_ok", "{} 3 seconds_left 5 stamps")
RECORDED = "v2 stops below 42.0 V for 2.0 s of recorded time"


@pytest.mark.parametrize("template,subject", list(zip(R45_MISSES, R45_SUBJECTS)))
def test_r45_restart_run_and_rate_phrasing_is_caught(repo, template, subject):
    line = template.format(subject)
    put(repo, "README.md", line)
    rc, out = lint(repo)
    assert rc == 1, out
    # the subject reported is the line's first subject word (since R55 also "restarted", "replay", ...)
    m = re.fullmatch(r'README\.md:1: timing word "[^"]+" near "([^"]+)": (.*)', out[0])
    assert m and m.group(2) == line and 0 <= line.find(m.group(1)) <= line.find(subject), out


@pytest.mark.parametrize("i,word", [(0, "0.3 s"), (2, "300 msec"), (4, "90 seconds"), (5, "50 Hz"), (7, "lost"),
                                    (1, "within a second"), (14, "50Hz")])
def test_r45_the_word_reported_is_the_whole_figure(repo, i, word):
    put(repo, "README.md", R45_MISSES[i].format(R45_SUBJECTS[i]))
    rc, out = lint(repo)
    assert rc == 1 and out[0].startswith(f'README.md:1: timing word "{word}" near '), out


@pytest.mark.parametrize("template", R45_CLEAN)
def test_r45_identifiers_and_ordinals_stay_clean(repo, template):
    put(repo, "README.md", template.format(QPP), template.format(SLM))
    rc, out = lint(repo)
    assert rc == 0, out


# R55: the project's own words and the OS's are subjects too; the probes of the final review, "{}" the subject
R55_SUBJECT_MISSES = (
    ("the {} chain delivered all 4500 samples", "replay", "delivered"),
    ("the {} chain dropped no samples", "replay", "dropped"),
    ("every {} was delivered: 4500/4500", "input sample", "delivered"),
    ("the {} ran 4500 samples in 90 s", "replay", "90 s"),
    ("{} missed 0 samples after the kill", "stoplogic", "missed"),
    ("{} came back 0.3 s after the kill", "samestop-stoplogic", "0.3 s"),
    ("the {} was back 12 samples after the kill", "stop logic", "12 samples after"),
    ("the {} took 1.5 minutes per sweep", "replay", "1.5 minutes"),
    ("each {} takes about 2 minutes", "run", "2 minutes"),
    ("a {} lasts 95 s on the VM", "run", "95 s"),
    ("all {} took two hours", "runs", "hours"),
    ("the {} took 2 hours", "batch", "2 hours"),
    ("it {} in 0.3 s", "restarts", "0.3 s"),
    ("{} took 300 msec", "restart", "300 msec"),
    ("it was {} within a second", "restarted", "within a second"),
    ("the {} caps the speed within 5 ms", "limiter", "5 ms"),
    ("the {} reacts in 20 ms", "drive", "20 ms"),
    ("the {} schedules it within 5 µs", "RTOS", "5 µs"),
    ("the {} switches in 2 µs", "microkernel", "2 µs"),
    ("the {} brought it back in 0.3 s", "operating system", "0.3 s"),
    ("{} to the motor returns in 40 µs", "MsgSend", "40 µs"),
    ("native {} delivers the stop in 30 µs", "message passing", "30 µs"),
    ("a {} costs 2 µs", "context switch", "2 µs"),
)
# R55: units and phrases the first lists missed (hyphens, plurals, leading dots, rates, "one second", qualitative)
R55_PHRASE_MISSES = (
    ("{} brings it back in under one second", SLM, "one second"),
    ("{} brings it back within one second", SLM, "one second"),
    ("{} does it in less than one second", SLM, "one second"),
    ("{} answers in a second", QNX, "in a second"),
    ("{} has a one-second tick", QNX, "one-second"),
    ("{} resumed after a 0.4-second pause", SLM, "0.4-second"),
    ("a 90-second sweep on {}", QNX, "90-second"),
    ("a 2-minute sweep on {}", QNX, "2-minute"),
    ("a sweep on {} takes a minute", QNX, "minute"),
    ("{} took 300 msecs", QPP, "300 msecs"),
    ("{} took 300 usecs", QPP, "300 usecs"),
    ("{} took 3 nsecs", QPP, "3 nsecs"),
    ("{} took a few msecs", QPP, "msecs"),
    ("{}: .5 s per sweep", QPP, ".5 s"),
    ("{} achieves 50 samples/s", QPP, "50 samples/s"),
    ("{} achieves samples/s", QPP, "samples/s"),
    ("{} achieves 50 samples per sec", QPP, "per sec"),
    ("{} handles 50/s", QPP, "50/s"),
    ("{} is instant", SLM, "instant"),
    ("{} brings it back instantly", SLM, "instantly"),
    ("{} brings it back immediately", QNX, "immediately"),
)


@pytest.mark.parametrize("template,subject,word", R55_SUBJECT_MISSES + R55_PHRASE_MISSES)
def test_r55_subjects_units_and_phrases_are_caught(repo, template, subject, word):
    line = template.format(subject)
    put(repo, "README.md", line)
    rc, out = lint(repo)
    assert rc == 1, out
    assert out[0].startswith(f'README.md:1: timing word "{word}" near "'), out


@pytest.mark.parametrize("template", R45_CLEAN + ("{} counts 2 sessions/stores", "{} v2.5 s_x", "{} 4500 samples before"))
def test_r55_identifiers_and_ordinals_stay_clean_next_to_the_new_subjects(repo, template):
    put(repo, "README.md", *[template.format(s) for s in ("replay", "stop logic", "drive", "run", "RTOS")])
    rc, out = lint(repo)
    assert rc == 0, out


@pytest.mark.parametrize("line", [RECORDED, "the rule waits 2.0 s recorded time", "the rule waits 2.0 seconds of recorded time",
                                  "v2 stops after 2.0 s below 42.0 V, counted in recorded time",
                                  "| v2 | 2.0 s of recorded time below 42.0 V |"])
@pytest.mark.parametrize("neighbour", ["", QPP, TOOL, SLM, OS_UP, "replay", "run"])
def test_r55_a_figure_in_recorded_time_is_clean_next_to_any_subject(repo, line, neighbour):
    """No allow-list: the rule's own recorded time, said so in the same clause or sentence, is not a timing figure."""
    put(repo, "README.md", "a", line, neighbour)
    rc, out = lint(repo)
    assert rc == 0, out


@pytest.mark.parametrize("template,word", [
    ("{} restarted it in 0.3 s. The rule counts 2.0 s of recorded time.", "0.3 s"),
    ("The rule counts 2.0 s of recorded time. {} restarted it in 0.3 s.", "0.3 s"),
    ("{} restarted it in 0.3 s; the rule counts recorded time", "0.3 s"),
    ("| {} restart | 0.3 s | 2.0 s of recorded time |", "0.3 s"),
    ("2.0 s of recorded time, and {} lost no samples", "lost"),
])
def test_r55_recorded_time_in_another_sentence_or_cell_exempts_nothing(repo, template, word):
    line = template.format(SLM)
    put(repo, "README.md", line)
    rc, out = lint(repo)
    assert rc == 1 and out[0] == f'README.md:1: timing word "{word}" near "{SLM}": {line}', out


def test_r55_recorded_time_on_the_line_before_exempts_nothing(repo):
    put(repo, "README.md", "every figure here is recorded time", f"{SLM} restarted it in 0.3 s")
    rc, out = lint(repo)
    assert rc == 1 and out[0].startswith('README.md:2: timing word "0.3 s" near "'), out


@pytest.mark.parametrize("word", COMPARE + ("rosbag2", "ROS 2 bag", "ros2bag", "ros2  bag", "ROS bag", "FastDDS",
                                           "Fast-DDS", "CycloneDDS"))
def test_comparison(repo, word):
    put(repo, "README.md", f"unlike {word}")
    rc, out = lint(repo)
    assert rc == 1 and out[0] == f'README.md:1: comparison "{word}": unlike {word}'


@pytest.mark.parametrize("line", ["the rosbag_reader module", "DDSX", "address", "a rose bagged"])
def test_comparison_words_inside_other_words_stay_clean(repo, line):
    put(repo, "README.md", line)
    assert lint(repo)[0] == 0


def test_evidence_is_scanned_but_ignored_and_binary_files_are_not(repo):
    probe = f"{QPP} {LATENCY}"
    put(repo, "cases/X/evidence/b1/summary.md", probe)
    put(repo, "cases/X/evidence/det-1/summary.md", probe)
    put(repo, "cases/X/x.mcap", probe)
    (repo / "cases/X/bin.dat").write_bytes(b"\0" + probe.encode())
    rc, out = lint(repo)
    assert rc == 1
    assert [x.split(":")[0] for x in out[:-1]] == ["cases/X/evidence/b1/summary.md"]
    assert out[-1] == "claims-lint: 1 finding(s) in 1 file(s)"


@pytest.mark.parametrize("encoding,bom", [("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"),
                                          ("utf-8", b"\xef\xbb\xbf")])
def test_text_with_a_byte_order_mark_is_decoded_not_skipped(repo, encoding, bom):
    """R55: a NOTE.md saved as UTF-16 (as Windows PowerShell writes it) is text"""
    probe = f"{QPP} {LATENCY}"
    p = repo / "cases/X/evidence/b2/NOTE.md"
    p.parent.mkdir(parents=True)
    p.write_bytes(bom + f"a note\n{probe}\n".encode(encoding))
    rc, out = lint(repo)
    assert rc == 1 and out == [f'cases/X/evidence/b2/NOTE.md:2: timing word "{LATENCY}" near "{QPP}": {probe}',
                               "claims-lint: 1 finding(s) in 1 file(s)"], out


def test_default_scan_covers_every_markdown_file_and_the_recordings_provenance(repo):
    """R55: every *.md at any depth and recordings/PROVENANCE.md; code stays --all"""
    probe = f"{QPP} {LATENCY}"
    for rel in ("recordings/PROVENANCE.md", "host/notes.md", "target/drive/deep/README.md", "NOTES.md",
                "host/x.py", "target/x.c", "recordings/gen.py"):
        put(repo, rel, probe)
    rc, out = lint(repo)
    assert rc == 1
    assert [x.split(":")[0] for x in out[:-1]] == ["NOTES.md", "host/notes.md", "recordings/PROVENANCE.md",
                                                   "target/drive/deep/README.md"], out
    rc, out = lint(repo, "--all")
    assert {"host/x.py", "target/x.c", "recordings/gen.py"} <= {x.split(":")[0] for x in out[:-1]}


def test_usage(repo):
    put(repo, "README.md", "x")
    assert lint(repo)[0] == 0                   # docs, codelab, host/live, cases, NOTICE: not there, skipped
    assert lint(repo, "nothing-here")[0] == 2
    assert lint(repo, "--bogus")[0] == 2
    assert lint(repo, "--all", "README.md")[0] == 2
    assert lint(repo, "README.md")[0] == 0


def test_all_scans_the_repo_but_not_the_lint_itself(repo):
    probe = f"{QPP} {LATENCY}"
    put(repo, "host/x.py", probe)
    put(repo, "tools/claims-lint.sh", probe)
    put(repo, "host/tests/test_claims_lint.py", probe)
    assert lint(repo)[0] == 0
    rc, out = lint(repo, "--all")
    assert rc == 1 and [x.split(":")[0] for x in out[:-1]] == ["host/x.py"]


def test_this_repo_is_clean():
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if k != "CLAIMS_LINT_ROOT"})
    assert r.returncode == 0, r.stdout
    assert r.stdout.splitlines()[-1].startswith("claims-lint: clean (")
