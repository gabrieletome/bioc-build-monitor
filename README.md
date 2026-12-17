# Bioconductor build monitor

Daily check of the Bioconductor build reports (current **release** and
**devel**) for the packages listed in `packages.txt`. Reports
INSTALL / BUILD / CHECK / BUILD BIN status for every build machine and, for
each ERROR or TIMEOUT, includes an excerpt of the failing log (for example the
failing test) with a link to the full log.

## How it works

1. `scripts/bioc_build_status.py` (Python standard library only) downloads
   `https://bioconductor.org/checkResults/{release,devel}/bioc-LATEST/BUILD_STATUS_DB.txt`,
   keeps the monitored packages and, for every failure, reads
   `<pkg>/raw-results/<host>/<stage>-out.txt`. If that file is missing it
   falls back to the HTML log page `<pkg>/<host>-<stage>.html`.
2. It writes `bioc-build-report.md` and `bioc-build-report.json`.
3. The GitHub Action (`.github/workflows/bioc-build-status.yml`) runs every day
   at 06:00 UTC and can also be started manually. It:
   - shows the report on the workflow run page (job summary) and stores it
     as an artifact;
   - records the run in the **error history** (`history/`, see below) and
     commits it to the repository;
   - **opens one issue** labelled `bioc-build-errors` when there are errors.
     Its description is updated on every run. A **comment is added only when
     errors appear or are fixed**, listing what is new, fixed and still
     failing. The issue **closes automatically** once everything is fixed;
   - optionally sends an **e-mail** and/or posts to **Microsoft Teams**.

## Error history

`scripts/update_history.py` (Python standard library only, used by both
workflows) maintains two CSV files that are committed by the workflow:

| File | One row per | Columns |
|------|-------------|---------|
| `history/runs.csv` | workflow run | `run`, `run_time`, `n_errors`, `n_new`, `n_fixed`, `run_url` |
| `history/errors.csv` | error per run | `run`, `run_time`, `branch`, `bioc_version`, `package`, `version`, `host`, `stage`, `status`, `first_seen`, `error` |

An error is identified by BioC version, package, builder and stage, and is
compared with the previous run: errors that were missing before are *new*,
errors that disappeared are *fixed*. `first_seen` is the date on which an
error started its current uninterrupted run of failures. `error` holds the
first error line from the log. Example analysis in R:

```r
runs <- read.csv("history/runs.csv")
err  <- read.csv("history/errors.csv")
## how many days each package/builder/stage has been failing
aggregate(run_time ~ package + host + stage + first_seen, err,
          function(x) length(unique(substr(x, 1, 10))))
```

The first run has no previous run to compare with, so it lists all current
errors as new.

## Setup

1. Create a GitHub repository (it can be private) and copy these files into it,
   keeping the folder structure (`.github/workflows/...`, `scripts/...`,
   `packages.txt`).
2. Under *Settings → Actions → General → Workflow permissions*, select
   **Read and write permissions** so the workflow can create issues and
   commit the history files. If the default branch is protected, allow
   `github-actions[bot]` to push to it.
3. Click *Watch* on the repository, or use *Custom → Issues*, to receive the
   issue notifications.
4. Run it once: *Actions → Bioconductor build status → Run workflow*.

### Optional e-mail

Add these repository secrets (*Settings → Secrets and variables → Actions*):

| Secret | Example |
|---|---|
| `SMTP_SERVER` | `smtp.office365.com` |
| `SMTP_PORT` | `587` |
| `SMTP_USERNAME` | sending account |
| `SMTP_PASSWORD` | password or app password |
| `MAIL_TO` | `Johannes.Rainer@eurac.edu` (comma-separated for several) |

Some organizations block SMTP sign-in with a username and password. If that
is the case at your institute, use the Teams option or GitHub issue
notifications instead.

### Optional Microsoft Teams

In Teams, create a *Workflows* webhook for a channel ("Post to a channel when
a webhook request is received"). Store the URL as the secret
`TEAMS_WEBHOOK_URL`.

## Run locally

```bash
python3 scripts/bioc_build_status.py --packages packages.txt
# or only devel, longer log excerpts:
python3 scripts/bioc_build_status.py --versions devel --log-lines 80
```

Options: `--base-url` (for example a Bioconductor mirror's `checkResults`
URL), `--out-md`, `--out-json`.

## R variant (BiocBuildReporter)

`scripts/bioc_build_status.R` and `.github/workflows/bioc-build-status-r.yml`
produce the same report, issue and notifications in R:

- Branches come from `get_latest_branches()`, and the status of each package
  comes from `get_package_build_results(pkg, branch)`. The parquet tables are
  refreshed once per run with `updateLocal = TRUE`.
- Builders whose last result is more than `BIOC_STALE_DAYS` (default 7) days
  older than the newest result are dropped. Without this, machines that no
  longer build the branch would still appear with old results.
- BiocBuildReporter has no log text, so error excerpts are still read from
  `checkResults/.../raw-results/<host>/<stage>-out.txt`.
- BiocBuildReporter reads parquet files from S3 through **arrow**, and that
  needs arrow built with S3 support. Without it (one Bioconductor builder hit
  this), the script **falls back to `BUILD_STATUS_DB.txt`**, so the report is
  still produced. The source used is shown in the report.

Run locally:

```r
BiocManager::install("BiocBuildReporter")
```
```bash
Rscript scripts/bioc_build_status.R packages.txt report.md report.json
```

**Keep only one workflow file**, either `bioc-build-status.yml` (Python) or
`bioc-build-status-r.yml` (R). Otherwise both run every day.

## Notes

- Bioconductor publishes the software build report daily except Sundays, so
  the Sunday and Monday runs repeat Saturday's report. The date of each report
  is shown in the output.
- "not in report" means the package does not appear in that version's report,
  for example because it was only just added or has been removed.
- WARNINGS are shown in the tables but do not open an issue. Only ERROR and
  TIMEOUT do.
- Edit `packages.txt` to add or remove packages.
