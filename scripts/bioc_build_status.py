#!/usr/bin/env python3
"""Summarize Bioconductor build/check status for a set of packages.

Reads the machine-readable BUILD_STATUS_DB.txt of the Bioconductor software
build report (release and devel), keeps the packages listed in a packages file,
and for every ERROR/TIMEOUT fetches the raw build log to extract the relevant
error message. Writes a Markdown report and a JSON file.

Only the Python standard library is used.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://bioconductor.org/checkResults"
STAGES = [("install", "INSTALL"), ("buildsrc", "BUILD"),
          ("checksrc", "CHECK"), ("buildbin", "BUILD BIN")]
PROBLEM = {"ERROR", "TIMEOUT"}
ICON = {"OK": "OK", "WARNINGS": "⚠️ WARNINGS", "ERROR": "❌ ERROR",
        "TIMEOUT": "⏱️ TIMEOUT", "skipped": "skipped", "NA": "NA"}
STATUS_RE = re.compile(r"^([^#\s]+)#([^#\s]+)#([^:\s]+):\s*(\S+)")


def fetch(url, retries=3, timeout=60):
    """Return the text at url, or None if it does not exist / is unreachable."""
    req = urllib.request.Request(url, headers={"User-Agent": "bioc-build-monitor/1.0"})
    err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if url.startswith("file:"):
                return None  # missing local file (offline testing)
            err = e
        time.sleep(2 * (attempt + 1))
    print(f"WARNING: could not fetch {url}: {err}", file=sys.stderr)
    return None


def parse_status_db(text, packages):
    """Return {pkg: {host: {stage: status}}} for the requested packages."""
    wanted = set(packages)
    res = {}
    for line in text.splitlines():
        m = STATUS_RE.match(line.strip())
        if not m:
            continue
        pkg, host, stage, status = m.groups()
        if pkg in wanted:
            res.setdefault(pkg, {}).setdefault(host, {})[stage] = status
    return res


def report_meta(base, version):
    """Best-effort BioC version number and generation date of a report."""
    html = fetch(f"{base}/{version}/bioc-LATEST/index.html") or ""
    biocv = re.search(r"report for BioC (\d+\.\d+)", html)
    gen = re.search(r"This page was generated on ([^<]+)", html)
    date = re.sub(r"\s+", " ", gen.group(1)).strip().rstrip(".") if gen else None
    return (biocv.group(1) if biocv else None, date)


def strip_html(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|pre|h\d)>", "\n", html)
    text = re.sub(r"<[^>]+>", "", html)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"),
                 ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")):
        text = text.replace(a, b)
    return text


def excerpt(log, stage, n):
    """Pick the informative part of a build log."""
    lines = [l.rstrip() for l in log.splitlines()]
    if stage == "checksrc":
        # First failing check step. R CMD check writes either
        # "* checking examples ... ERROR" or, for tests, "* checking tests ..."
        # followed by "Running ..." lines and a lone " ERROR" line.
        idx = next((i for i, l in enumerate(lines)
                    if re.search(r"\.\.\.\s*ERROR\s*$", l) or re.fullmatch(r"\s*ERROR\s*", l)),
                   None)
        if idx is not None:
            start = next((j for j in range(idx, -1, -1)
                          if lines[j].lstrip().startswith("* checking")), idx)
            block = lines[start:idx + n]
            status = [l for l in lines if l.startswith("Status:")]
            if status and status[-1] not in block:
                block += ["...", status[-1]]
            return "\n".join(block)
    # install / build / fallback: lines around the first error plus context
    idx = next((i for i, l in enumerate(lines)
                if re.search(r"(^|\s)(ERROR|Error)\b", l)), None)
    if idx is not None:
        return "\n".join(lines[max(0, idx - 5):idx + n])
    return "\n".join(lines[-n:])


def error_details(base, version, pkg, host, stage, n):
    root = f"{base}/{version}/bioc-LATEST/{pkg}"
    html_url = f"{root}/{host}-{stage}.html"
    log = fetch(f"{root}/raw-results/{host}/{stage}-out.txt")
    if log is None:
        page = fetch(html_url)
        log = strip_html(page) if page else None
    text = excerpt(log, stage, n) if log else "(log could not be retrieved)"
    return {"url": html_url, "excerpt": text}


def collect(base, versions, packages, n):
    out = {"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "versions": {}}
    for v in versions:
        db = fetch(f"{base}/{v}/bioc-LATEST/BUILD_STATUS_DB.txt")
        biocv, gen = report_meta(base, v)
        entry = {"bioc_version": biocv, "report_date": gen,
                 "available": db is not None, "packages": {}, "problems": []}
        status = parse_status_db(db, packages) if db else {}
        for pkg in packages:
            entry["packages"][pkg] = status.get(pkg)
            for host, stages in sorted((status.get(pkg) or {}).items()):
                for stage, label in STAGES:
                    st = stages.get(stage)
                    if st in PROBLEM:
                        d = error_details(base, v, pkg, host, stage, n)
                        entry["problems"].append(
                            {"package": pkg, "host": host, "stage": label,
                             "status": st, **d})
        out["versions"][v] = entry
    return out


def overview_cell(entry, pkg):
    st = entry["packages"].get(pkg)
    if not entry["available"]:
        return "report unavailable"
    if not st:
        return "not in report"
    probs = [p for p in entry["problems"] if p["package"] == pkg]
    if probs:
        return "❌ " + ", ".join(sorted({f"{p['stage']} {p['status']}" for p in probs}))
    if any(s == "WARNINGS" for h in st.values() for s in h.values()):
        return "⚠️ warnings"
    return "✅ OK"


def to_markdown(res, packages):
    vers = res["versions"]
    md = ["# Bioconductor build status of our packages",
          f"_Generated {res['generated']}_", "", "## Overview", "",
          "| Package | " + " | ".join(f"{v} (BioC {e['bioc_version'] or '?'})"
                                    for v, e in vers.items()) + " |",
          "|---|" + "---|" * len(vers)]
    for pkg in packages:
        md.append(f"| {pkg} | " + " | ".join(overview_cell(e, pkg) for e in vers.values()) + " |")
    md.append("")
    for v, e in vers.items():
        md += [f"## {v} — BioC {e['bioc_version'] or '?'}",
               f"Report generated: {e['report_date'] or 'unknown'}", ""]
        if not e["available"]:
            md += ["BUILD_STATUS_DB.txt could not be retrieved.", ""]
            continue
        md += ["| Package | Host | " + " | ".join(l for _, l in STAGES) + " |",
               "|---|---|" + "---|" * len(STAGES)]
        for pkg in packages:
            st = e["packages"].get(pkg)
            if not st:
                md.append(f"| {pkg} | – | " + " | ".join("–" for _ in STAGES) + " |")
                continue
            for host, stages in sorted(st.items()):
                cells = [ICON.get(stages.get(s), stages.get(s) or "") for s, _ in STAGES]
                md.append(f"| {pkg} | {host} | " + " | ".join(cells) + " |")
        md.append("")
        if e["problems"]:
            md += [f"### Errors in {v}", ""]
            for p in e["problems"]:
                md += [f"#### {p['package']} — {p['stage']} {p['status']} on {p['host']}",
                       f"[Full log]({p['url']})", "", "```", p["excerpt"], "```", ""]
        else:
            md += [f"No INSTALL/BUILD/CHECK errors in {v}.", ""]
    return "\n".join(md)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--packages", default="packages.txt")
    ap.add_argument("--versions", nargs="+", default=["release", "devel"])
    ap.add_argument("--base-url", default=os.environ.get("BIOC_CHECKRESULTS", DEFAULT_BASE))
    ap.add_argument("--out-md", default="bioc-build-report.md")
    ap.add_argument("--out-json", default="bioc-build-report.json")
    ap.add_argument("--log-lines", type=int, default=40)
    a = ap.parse_args()

    with open(a.packages) as fh:
        packages = [l.split("#")[0].strip() for l in fh if l.split("#")[0].strip()]
    res = collect(a.base_url.rstrip("/"), a.versions, packages, a.log_lines)
    with open(a.out_md, "w") as fh:
        fh.write(to_markdown(res, packages))
    with open(a.out_json, "w") as fh:
        json.dump(res, fh, indent=2)

    n_err = sum(len(e["problems"]) for e in res["versions"].values())
    print(f"{n_err} error(s) found; report written to {a.out_md}")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as fh:
            fh.write(f"has_errors={'true' if n_err else 'false'}\nn_errors={n_err}\n")
    if not any(e["available"] for e in res["versions"].values()):
        sys.exit("ERROR: no build report could be retrieved")


if __name__ == "__main__":
    main()
