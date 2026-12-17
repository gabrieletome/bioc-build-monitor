#!/usr/bin/env python3
"""Keep a history of Bioconductor build errors and report what changed.

Reads the JSON report written by bioc_build_status.R or bioc_build_status.py
and
  * appends one row per run to   <history-dir>/runs.csv
  * appends one row per error to  <history-dir>/errors.csv
    (with the date the error was first seen in an uninterrupted series)
  * compares with the previous run and writes a Markdown summary of
    new / fixed / ongoing errors (used as issue comment)
  * writes changed=true|false, n_new, n_fixed, n_ongoing to $GITHUB_OUTPUT

Only the Python standard library is used.

Usage:
  python3 scripts/update_history.py bioc-build-report.json \
      [--history-dir history] [--out changes.md] [--run-url URL]
"""
import argparse
import csv
import datetime as dt
import json
import os
import re

RUN_FIELDS = ["run", "run_time", "n_errors", "n_new", "n_fixed", "run_url"]
ERR_FIELDS = ["run", "run_time", "branch", "bioc_version", "package", "version",
              "host", "stage", "status", "first_seen", "error"]
# lines preferred as one-line error description
ERR_LINE = re.compile(r"^(Error|ERROR:|Quitting from|! )")


def load_problems(path):
    """Return a flat list of problems for both JSON layouts."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        txt = fh.read()
    # tolerate raw control characters (e.g. \r, ANSI colour codes from logs)
    txt = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", txt)
    rep = json.loads(txt, strict=False)
    out = []
    if "versions" in rep:                       # Python script layout
        for branch, e in rep["versions"].items():
            for p in e.get("problems", []):
                out.append(dict(p, branch=branch,
                                bioc_version=e.get("bioc_version") or ""))
    else:                                       # R script layout
        out = list(rep.get("problems", []))
    for p in out:
        lines = [l.strip() for l in (p.get("excerpt") or "").splitlines()
                 if l.strip()]
        hits = [l for l in lines if ERR_LINE.match(l)]
        err = ((hits or lines or [""])[0])[:200]
        p["error"] = re.sub(r"[\x00-\x1f\x7f]", "", err)
        p.setdefault("version", "")
        p["version"] = p["version"] if p["version"] not in (None, "NA") else ""
        p["bioc_version"] = str(p.get("bioc_version") or "")
    return out


def key(p):
    return (p["bioc_version"], p["package"], p["host"], p["stage"])


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def append_csv(path, fields, rows):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore",
                           lineterminator="\n")
        if new:
            w.writeheader()
        w.writerows(rows)


def label(p):
    v = f" {p['version']}" if p.get("version") else ""
    return (f"**{p['package']}**{v} — {p['stage']} {p['status']} on "
            f"`{p['host']}` ({p['branch']}, BioC {p['bioc_version']})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--history-dir", default="history")
    ap.add_argument("--out", default="changes.md")
    ap.add_argument("--run-url", default="")
    a = ap.parse_args()

    os.makedirs(a.history_dir, exist_ok=True)
    runs_csv = os.path.join(a.history_dir, "runs.csv")
    errs_csv = os.path.join(a.history_dir, "errors.csv")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    current = load_problems(a.report)
    runs = read_csv(runs_csv)
    first_run = not runs
    prev = {}
    if runs:
        last = runs[-1]["run"]
        prev = {(r["bioc_version"], r["package"], r["host"], r["stage"]): r
                for r in read_csv(errs_csv) if r["run"] == last}
    run_no = int(runs[-1]["run"]) + 1 if runs else 1

    cur = {}
    for p in current:
        p["first_seen"] = prev[key(p)]["first_seen"] if key(p) in prev \
            else now[:10]
        cur[key(p)] = p
    new = [cur[k] for k in cur if k not in prev]
    fixed = [prev[k] for k in prev if k not in cur]
    ongoing = sorted((cur[k] for k in cur if k in prev),
                     key=lambda p: (p["first_seen"], p["package"]))
    changed = bool(new or fixed)

    append_csv(runs_csv, RUN_FIELDS, [{
        "run": run_no, "run_time": now, "n_errors": len(cur),
        "n_new": len(new),
        "n_fixed": len(fixed), "run_url": a.run_url}])
    append_csv(errs_csv, ERR_FIELDS,
               [dict(p, run=run_no, run_time=now) for p in cur.values()])

    md = [f"### Build status changes ({now} UTC)", ""]
    if first_run:
        md += ["_First run with history tracking: all current errors are "
               "listed as new._", ""]
    if not changed:
        md += ["No changes since the previous run.", ""]
    if new:
        md += [f"#### :red_circle: New ({len(new)})", ""]
        md += [f"- {label(p)}" + (f"<br>`{p['error']}`" if p["error"] else "")
               for p in new] + [""]
    if fixed:
        md += [f"#### :white_check_mark: Fixed ({len(fixed)})", ""]
        md += [f"- {label(p)} (failing since {p['first_seen']})"
               for p in fixed] + [""]
    if ongoing:
        md += [f"<details><summary>:hourglass: Ongoing ({len(ongoing)}), "
               f"oldest since {ongoing[0]['first_seen']}</summary>", ""]
        md += [f"- since {p['first_seen']}: {label(p)}" for p in ongoing]
        md += ["", "</details>", ""]
    md += [f"Total errors: {len(cur)}" +
           (f" · [workflow run]({a.run_url})" if a.run_url else "")]
    with open(a.out, "w") as fh:
        fh.write("\n".join(md) + "\n")

    print(f"history: {len(cur)} error(s), {len(new)} new, {len(fixed)} fixed,"
          f" {len(ongoing)} ongoing")
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n"
                     f"n_new={len(new)}\nn_fixed={len(fixed)}\n"
                     f"n_ongoing={len(ongoing)}\n")


if __name__ == "__main__":
    main()
