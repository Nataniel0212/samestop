import json
import shutil
from pathlib import Path

import pytest
import yaml

from samestop.casefile import CLASS_KEYS, RE_SCALAR, CaseError, class_problems, load_case, select_classes

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "cases/SS-0001-ramp-sag"
IDS = ["rs-v1-k1500", "rs-v1-k2500", "rs-v2-k1500", "sl-v2-k1500"]


def test_real_case_classes():
    c = load_case(CASE)
    assert [k["id"] for k in c["classes"]] == IDS
    assert [k["expect_stop"] for k in c["classes"]] == [2010, 2010, None, 2103]
    assert all(list(k) == list(CLASS_KEYS) for k in c["classes"])
    assert c["id"] == "SS-0001"
    assert c["title"] == "Pallet robot stopped mid-aisle at 19% battery"
    assert c["fault"] == "Battery ramp sag stops the robot on a single low reading"
    assert class_problems(CASE, c["classes"]) == []


def test_scalars_for_the_bridge_regex():
    c = load_case(CASE)
    found = RE_SCALAR.findall((CASE / "case.yaml").read_text(encoding="utf-8"))
    keys = [k for k, _ in found]
    assert sorted(keys) == sorted(["id", "title", "synthetic", "frame_period_ms", "battery_threshold_v", "v2_hold_ms"])
    got = dict(found)
    assert got["title"] == c["title"]
    assert got["synthetic"] == "true" and got["frame_period_ms"] == "20"
    assert got["battery_threshold_v"] == "42.0" and got["v2_hold_ms"] == "2000"


def test_select_classes():
    c = load_case(CASE)
    assert len(select_classes(c)) == 4 and len(select_classes(c, "all")) == 4
    assert [k["id"] for k in select_classes(c, "sl-v2-k1500,rs-v1-k1500")] == ["rs-v1-k1500", "sl-v2-k1500"]
    with pytest.raises(CaseError, match="unknown class"):
        select_classes(c, "rs-v1-k9999")
    with pytest.raises(CaseError, match="twice"):
        select_classes(c, "rs-v1-k1500,rs-v1-k1500")


def tmp_case(tmp_path, sessions_from=None):
    """case.yaml (and expected.json) in tmp/cases/SS-0001-ramp-sag/, sessions empty unless copied from sessions_from"""
    d = tmp_path / "cases" / "SS-0001-ramp-sag"
    (d / "sessions").mkdir(parents=True)
    shutil.copy(CASE / "case.yaml", d)
    shutil.copy(CASE / "sessions/expected.json", d / "sessions")
    for rec in ("ramp_sag", "sustained_low"):
        if sessions_from:
            shutil.copy(sessions_from / f"{rec}.jsonl", d / "sessions")
        else:
            (d / "sessions" / f"{rec}.jsonl").write_text("")
    return d


def rewrite(d, change):
    c = yaml.safe_load((d / "case.yaml").read_text(encoding="utf-8"))
    change(c)
    (d / "case.yaml").write_text(yaml.safe_dump(c, sort_keys=False, allow_unicode=True), encoding="utf-8")


def setk(k, v):
    def change(c):
        c["classes"][0][k] = v
    return change


def delk(k):
    def change(c):
        del c["classes"][0][k]
    return change


def twice(c):
    c["classes"].append(dict(c["classes"][0]))


@pytest.mark.parametrize("change,words", [
    (setk("id", "rs-v1-k1501"), r"id must be rs-v1-k1500"),
    (setk("rec", "other"), r"rec 'other'"),
    (setk("rule", "v3"), r"rule must be v1 or v2"),
    (setk("kill_at", 0), r"kill_at must be an integer >= 1"),
    (setk("kill_at", True), r"kill_at must be an integer >= 1"),
    (delk("kill_at"), r"keys must be exactly .*missing kill_at"),
    (setk("expect_stop", "2010"), r"expect_stop must be an integer or null"),
    (setk("short", ""), r"short must be one non-empty line"),
    (setk("label", "a\nb"), r"label must be one non-empty line"),
    (setk("note", "x"), r"keys must be exactly .*extra note"),
    (twice, r"twice"),
])
def test_bad_class_is_refused(tmp_path, change, words):
    d = tmp_case(tmp_path)
    load_case(d)   # the copy itself is valid
    rewrite(d, change)
    with pytest.raises(CaseError, match=words):
        load_case(d)


def test_a_scalar_the_bridge_cannot_read_is_refused(tmp_path):
    d = tmp_case(tmp_path)
    text = (d / "case.yaml").read_text(encoding="utf-8")
    (d / "case.yaml").write_text(text.replace("v2_hold_ms: 2000\n", "v2_hold_ms:\n  2000\n"), encoding="utf-8")
    with pytest.raises(CaseError, match="v2_hold_ms"):
        load_case(d)


def test_class_problems_against_the_oracle(tmp_path):
    c = load_case(CASE)
    a = c["classes"][0]
    probs = class_problems(CASE, [dict(a, expect_stop=2011)])
    assert len(probs) == 1 and "oracle" in probs[0], probs
    probs = class_problems(CASE, [dict(a, id="rs-v1-k2012", kill_at=2012)])
    assert len(probs) == 1 and "sensitive range" in probs[0], probs
    probs = class_problems(CASE, [dict(a, id="sl-v2-k2103", rec="sustained_low", rule="v2", kill_at=2103,
                                       expect_stop=2103)])
    assert any("decision frame" in p for p in probs), probs
    d = tmp_case(tmp_path, sessions_from=CASE / "sessions")
    exp = json.loads((d / "sessions/expected.json").read_text())
    exp["ramp_sag"]["v1"] = 2011
    (d / "sessions/expected.json").write_text(json.dumps(exp, indent=1) + "\n")
    probs = class_problems(d, [a])
    assert len(probs) == 1 and "expected.json" in probs[0], probs
