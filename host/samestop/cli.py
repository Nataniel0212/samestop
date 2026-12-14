"""samestop {catalog,inspect,prompt,draft,lint,approve,convert,oracle,run,rejudge,rekey,batch,report,test}

  catalog  <spec.yaml> <out.json>                      VSS 3.0 catalog for QPP from a small spec
  inspect  <rec.mcap> <out.json>                       field inventory: schema fingerprints, leaf fields, observed ranges
  prompt   <rec.mcap> <catalog.json> <out.json>        the exact LLM request (no network)
  draft    <rec.mcap> <catalog.json> <out.yaml>        LLM (or cached/offline) mapping draft, every entry approved: false
  lint     <mapping.yaml> <rec.mcap> <catalog.json>    deterministic checks of a draft against the data + catalog
  approve  <mapping.yaml> <rec.mcap> <catalog.json> --by NAME --out approved.yaml
  convert  <rec.mcap> <approved.yaml> <catalog.json> <out.jsonl>   -> QPP playback JSONL + report
  oracle   <session.jsonl>                             expected stop sample for stop rules v1 and v2
  run      --rec R --rule v1|v2 [--kill-at N] [--vm tN] one replay on a QNX VM -> evidence folder + verdict
  rejudge  <run_dir> [...]                            judge a run folder again -> verdict.json (judging commit kept)
  rekey    <run_dir> [...]                            plain hashes of unpublished files -> salted commitments
  batch    BATCH [--count N] [--vms t1,t2] [--classes all|ID,..] [--resume]   every case class count times (det-<n>, b<n>)
  report   <batch_dir>                                 summary.json and summary.md of a batch folder
  test     <case_dir> [--vm t4] [--classes all|ID,..]  every case class once on one VM (rt<n>): a regression test
"""
import argparse

from . import batch as batchmod
from .catalog import cmd_catalog
from .convert import cmd_convert
from .mapping import CACHED_DRAFT, cmd_approve, cmd_draft, cmd_lint, cmd_prompt
from .mcapio import cmd_inspect
from .oracle import cmd_oracle
from .report import cmd_report
from .runner import cmd_rejudge, cmd_rekey, cmd_run


def build_parser():
    ap = argparse.ArgumentParser(prog="samestop", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("catalog"); p.add_argument("spec"); p.add_argument("out")
    p.set_defaults(fn=lambda a: cmd_catalog(a.spec, a.out))
    p = sp.add_parser("inspect"); p.add_argument("mcap"); p.add_argument("out"); p.set_defaults(fn=cmd_inspect)
    p = sp.add_parser("prompt"); p.add_argument("mcap"); p.add_argument("catalog"); p.add_argument("out"); p.set_defaults(fn=cmd_prompt)
    p = sp.add_parser("draft"); p.add_argument("mcap"); p.add_argument("catalog"); p.add_argument("out")
    p.add_argument("--provider", choices=["cached", "anthropic", "claude-code-cli"], default="cached",
                   help="claude-code-cli: `claude -p` on your own login (command from $SAMESTOP_CLAUDE_CMD, default "
                        "claude); an ANTHROPIC_API_KEY in the environment is passed on, and the CLI then uses that key "
                        "and the call bills it")
    p.add_argument("--cached", default=CACHED_DRAFT)
    p.add_argument("--yes-call-api", action="store_true",
                   help="required to send the request (anthropic: costs money with a real key; claude-code-cli: runs the CLI)")
    p.add_argument("--base-url", default=None, help="e.g. a local stub server for offline tests")
    p.add_argument("--envelope", default=None, metavar="FILE",
                   help="claude-code-cli: read a saved `claude -p --output-format json` output instead of calling")
    p.add_argument("--cli-version", default=None,
                   help="claude-code-cli: `claude --version` of the CLI that ran; required with --envelope "
                        "(with --yes-call-api the CLI is asked if it is not given)")
    p.set_defaults(fn=cmd_draft)
    p = sp.add_parser("lint"); p.add_argument("mapping"); p.add_argument("mcap"); p.add_argument("catalog"); p.set_defaults(fn=cmd_lint)
    p = sp.add_parser("approve"); p.add_argument("mapping"); p.add_argument("mcap"); p.add_argument("catalog")
    p.add_argument("--by", required=True); p.add_argument("--out", required=True); p.add_argument("--only")
    p.set_defaults(fn=cmd_approve)
    p = sp.add_parser("convert"); p.add_argument("mcap"); p.add_argument("mapping"); p.add_argument("catalog"); p.add_argument("out")
    p.add_argument("--report"); p.set_defaults(fn=cmd_convert)
    p = sp.add_parser("oracle"); p.add_argument("jsonl"); p.add_argument("--threshold", type=float, default=42.0)
    p.add_argument("--hold-ms", type=int, default=2000); p.add_argument("--out", help="also write the result as JSON")
    p.set_defaults(fn=cmd_oracle)
    p = sp.add_parser("run", help="one replay on a QNX VM: reset, kill-at, playback, collect, verdict")
    p.add_argument("--case", default="SS-0001"); p.add_argument("--rec", required=True, choices=["ramp_sag", "sustained_low"])
    p.add_argument("--rule", required=True, choices=["v1", "v2"])
    p.add_argument("--kill-at", type=int, default=None, help="SIGKILL samestop-stoplogic at this Replay.Seq")
    p.add_argument("--vm", default="t4")
    p.add_argument("--speed", type=float, default=1.0, help="replay speed; evidence runs use 1 (other values need --dev)")
    p.add_argument("--dev", action="store_true", help="development run: allows --speed other than 1 (recorded as dev)")
    p.add_argument("--batch", default="dev", help="evidence/<batch>/runs/<run_id>/")
    p.add_argument("--no-deploy", action="store_true", help="skip tools/deploy.sh (only with --dev)")
    p.set_defaults(fn=cmd_run)
    p = sp.add_parser("rejudge", help="judge run folders again from their collected files, rewrite verdict.json")
    p.add_argument("run_dirs", nargs="+"); p.set_defaults(fn=cmd_rejudge)
    p = sp.add_parser("rekey", help="replace plain hashes of unpublished files in verdict.json by salted commitments")
    p.add_argument("run_dirs", nargs="+"); p.set_defaults(fn=cmd_rekey)
    p = sp.add_parser("report", help="summary.json and summary.md of a batch folder")
    p.add_argument("batch_dir", help="e.g. ../cases/SS-0001-ramp-sag/evidence/b1"); p.set_defaults(fn=cmd_report)
    p = sp.add_parser("batch", help="every class of a case count times on one or more VMs, then its report")
    p.add_argument("batch", help="det-<n> (internal) or b<n> (evidence)"); p.add_argument("--case", default="SS-0001")
    p.add_argument("--classes", default=None, help="all (default) or class ids separated by commas")
    p.add_argument("--count", type=int, default=None, help="runs per class, 1..99 (default 20)")
    p.add_argument("--vms", default=None, help="VMs separated by commas (default t1,t2)")
    p.add_argument("--smaller-approved-by", default=None, metavar="NAME",
                   help="who approved a b<n> batch smaller than every class x 20")
    p.add_argument("--resume", action="store_true", help="go on with the batch folder's batch.json")
    p.set_defaults(fn=lambda a: batchmod.cmd_batch(a))
    p = sp.add_parser("test", help="every class of a case once on one VM (batch rt<n>): a regression test")
    p.add_argument("case_dir", help="e.g. ../cases/SS-0001-ramp-sag"); p.add_argument("--vm", default="t4")
    p.add_argument("--classes", default="all", help="all (default) or class ids separated by commas")
    p.set_defaults(fn=lambda a: batchmod.cmd_test(a))
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    a.fn(a)
