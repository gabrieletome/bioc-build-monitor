#!/usr/bin/env Rscript
## Summarize the Bioconductor build status of a set of packages.
##
## Build status (INSTALL / BUILD / CHECK / BUILD BIN per build machine) comes
## from BiocBuildReporter. For each ERROR or TIMEOUT, the raw log is read from
## bioconductor.org/checkResults to extract the relevant error message.
## If BiocBuildReporter cannot be used (e.g. arrow without S3 support), the
## script falls back to the BUILD_STATUS_DB.txt files of the build reports.
##
## Usage:
##   Rscript scripts/bioc_build_status.R [packages.txt] [out.md] [out.json]
## Environment variables:
##   BIOC_LOG_LINES    number of log lines in excerpts (default 40)
##   BIOC_STALE_DAYS   ignore builders whose last result is this many days
##                     older than the newest result of the branch (default 7)

suppressPackageStartupMessages({
    library(BiocBuildReporter)
    library(dplyr)
})

message("bioc_build_status.R, script version 2026-12-17.5")
## BiocBuildReporter prints "Using cached table ..." for every call; silence it
## whether it is emitted via message() or cat()
quiet <- function(expr) {
    res <- NULL
    invisible(capture.output(res <- suppressMessages(expr)))
    res
}

args <- commandArgs(trailingOnly = TRUE)
pkg_file <- if (length(args) >= 1) args[1] else "packages.txt"
out_md <- if (length(args) >= 2) args[2] else "bioc-build-report.md"
out_json <- if (length(args) >= 3) args[3] else "bioc-build-report.json"
log_lines <- as.integer(Sys.getenv("BIOC_LOG_LINES", "40"))
stale_days <- as.numeric(Sys.getenv("BIOC_STALE_DAYS", "7"))
base_url <- "https://bioconductor.org/checkResults"

STAGES <- c(install = "INSTALL", buildsrc = "BUILD",
            checksrc = "CHECK", buildbin = "BUILD BIN")
PROBLEM <- c("ERROR", "TIMEOUT")
ICON <- c(OK = "OK", WARNINGS = "\u26a0\ufe0f WARNINGS",
          ERROR = "\u274c ERROR", TIMEOUT = "\u23f1\ufe0f TIMEOUT",
          skipped = "skipped", "NA" = "NA")

pkgs <- trimws(sub("#.*", "", readLines(pkg_file, warn = FALSE)))
pkgs <- pkgs[nzchar(pkgs)]

read_url <- function(url) {
    res <- tryCatch(suppressWarnings(readLines(url, warn = FALSE)),
                    error = function(e) NULL)
    if (length(res)) res else NULL
}

## ---- branches ---------------------------------------------------------------
## c("devel", "RELEASE_X_Y"); path on checkResults: "devel" / "release"
branches <- tryCatch(quiet(get_latest_branches()), error = function(e) {
    message("get_latest_branches() failed: ", conditionMessage(e))
    NULL
})
branch_path <- function(b) if (b == "devel") "devel" else "release"
bioc_version <- function(b) {
    if (b == "devel") {
        rel <- grep("^RELEASE_[0-9]+_[0-9]+$", branches, value = TRUE)
        if (!length(rel)) return(NA_character_)
        v <- as.integer(strsplit(sub("RELEASE_", "", rel), "_")[[1]])
        return(paste(v[1], v[2] + 1, sep = "."))
    }
    if (!grepl("^RELEASE_[0-9]+_[0-9]+$", b)) return(NA_character_)
    gsub("_", ".", sub("RELEASE_", "", b))
}

## ---- status: BiocBuildReporter --------------------------------------------
status_bbr <- function(branch) {
    res <- lapply(pkgs, function(p) {
        r <- quiet(get_package_build_results(p, branch = branch))
        if (is.null(r) || !nrow(r)) return(NULL)
        as.data.frame(r)[, c("package", "node", "stage", "version",
                             "status", "endedat")]
    })
    res <- do.call(rbind, res)
    if (is.null(res) || !nrow(res)) return(res)
    n_raw <- nrow(res)
    ## keep only the most recent result per package / builder / stage
    res <- res[order(res$endedat, decreasing = TRUE), ]
    res <- res[!duplicated(res[, c("package", "node", "stage")]), ]
    n_dedup <- nrow(res)
    ## drop builders that are no longer part of the build (old results)
    newest <- max(res$endedat, na.rm = TRUE)
    last_per_node <- tapply(as.numeric(res$endedat), res$node, max, na.rm = TRUE)
    age <- (as.numeric(newest) - last_per_node) / 86400
    active <- names(age)[age <= stale_days]
    message(sprintf(paste0("[%s] %d rows from BiocBuildReporter, %d after ",
                           "de-duplication; newest result %s"),
                    branch, n_raw, n_dedup, format(newest)))
    message(paste(sprintf("[%s] builder %-12s last result %6.1f days before newest -> %s",
                          branch, names(age), age,
                          ifelse(age <= stale_days, "kept", "DROPPED (stale)")),
                  collapse = "\n"))
    res[res$node %in% active, ]
}

## ---- status: fallback BUILD_STATUS_DB.txt -----------------------------------
status_db <- function(path) {
    l <- read_url(sprintf("%s/%s/bioc-LATEST/BUILD_STATUS_DB.txt", base_url, path))
    if (is.null(l)) return(NULL)
    m <- regmatches(l, regexec("^([^#[:space:]]+)#([^#[:space:]]+)#([^:[:space:]]+):[[:space:]]*([^[:space:]]+)", l))
    m <- do.call(rbind, m[lengths(m) == 5])
    if (is.null(m)) return(NULL)
    res <- data.frame(package = m[, 2], node = m[, 3], stage = m[, 4],
                      version = NA_character_, status = m[, 5],
                      endedat = as.POSIXct(NA))
    res[res$package %in% pkgs, ]
}

## ---- error log excerpts -----------------------------------------------------
excerpt <- function(log, stage, n) {
    log <- sub("[[:space:]]+$", "", log)
    if (stage == "checksrc") {
        idx <- grep("\\.\\.\\.[[:space:]]*ERROR$|^[[:space:]]*ERROR$", log)[1]
        if (!is.na(idx)) {
            starts <- grep("^[[:space:]]*\\* checking", log[seq_len(idx)])
            start <- if (length(starts)) max(starts) else idx
            block <- log[start:min(length(log), idx + n - 1)]
            st <- tail(grep("^Status:", log, value = TRUE), 1)
            if (length(st) && !st %in% block) block <- c(block, "...", st)
            return(paste(block, collapse = "\n"))
        }
    }
    ## install/build: prefer the actual error (vignette chunk, missing
    ## dependency) over the "* creating vignettes ... ERROR" line, which is
    ## often followed by hundreds of progress lines (e.g. quarto)
    idx <- grep("^Quitting from|^Error|^ERROR:|^\\s*! ", log, perl = TRUE)[1]
    if (is.na(idx))
        idx <- grep("(^|\\s)(ERROR|Error)\\b", log, perl = TRUE)[1]
    if (!is.na(idx))
        return(paste(log[max(1, idx - 5):min(length(log), idx + n - 1)],
                     collapse = "\n"))
    paste(tail(log, n), collapse = "\n")
}

strip_html <- function(x) {
    x <- paste(x, collapse = "\n")
    x <- gsub("(?i)<br\\s*/?>|</(p|div|tr|pre|h[0-9])>", "\n", x, perl = TRUE)
    x <- gsub("<[^>]+>", "", x)
    x <- gsub("&lt;", "<", gsub("&gt;", ">", gsub("&quot;", "\"", x)))
    x <- gsub("&nbsp;", " ", gsub("&amp;", "&", x))
    strsplit(x, "\n", fixed = TRUE)[[1]]
}

error_details <- function(path, pkg, node, stage) {
    root <- sprintf("%s/%s/bioc-LATEST/%s", base_url, path, pkg)
    html_url <- sprintf("%s/%s-%s.html", root, node, stage)
    log <- read_url(sprintf("%s/raw-results/%s/%s-out.txt", root, node, stage))
    if (is.null(log)) {
        page <- read_url(html_url)
        if (!is.null(page)) log <- strip_html(page)
    }
    list(url = html_url,
         excerpt = if (is.null(log)) "(log could not be retrieved)"
                   else excerpt(log, stage, log_lines))
}

## ---- collect ----------------------------------------------------------------
if (is.null(branches)) branches <- c("RELEASE", "devel")
branches <- c(grep("^RELEASE", branches, value = TRUE), "devel")
## refresh the locally cached parquet files once per run
bbr_ok <- tryCatch({
    quiet({
        get_bbs_table("build_summary", updateLocal = TRUE)
        get_bbs_table("info", updateLocal = TRUE)
    })
    TRUE
}, error = function(e) {
    message("Could not load BiocBuildReporter tables: ", conditionMessage(e))
    FALSE
})
result <- list()
for (b in branches) {
    path <- branch_path(b)
    st <- if (!bbr_ok) NULL else tryCatch(status_bbr(b), error = function(e) {
        message("BiocBuildReporter failed for ", b, ": ", conditionMessage(e),
                "\nFalling back to BUILD_STATUS_DB.txt")
        NULL
    })
    source <- "BiocBuildReporter"
    if (is.null(st) || !nrow(st)) {
        st <- status_db(path)
        source <- "BUILD_STATUS_DB.txt"
    }
    problems <- list()
    if (!is.null(st) && nrow(st)) {
        message(sprintf("[%s] source %s: %d status rows, %d ERROR/TIMEOUT", b,
                        source, nrow(st), sum(st$status %in% PROBLEM)))
        print(table(st$package, st$status))
        bad <- st[st$status %in% PROBLEM, ]
        for (i in seq_len(nrow(bad))) {
            d <- error_details(path, bad$package[i], bad$node[i], bad$stage[i])
            problems[[length(problems) + 1]] <- c(
                list(package = bad$package[i], host = bad$node[i],
                     stage = unname(STAGES[bad$stage[i]]),
                     status = bad$status[i],
                     version = if ("version" %in% names(bad) &&
                                   !is.na(bad$version[i]))
                                   as.character(bad$version[i]) else ""), d)
        }
    }
    result[[path]] <- list(branch = b, bioc_version = bioc_version(b),
                           source = if (is.null(st)) NA else source,
                           status = st, problems = problems)
}

## ---- markdown ---------------------------------------------------------------
cell <- function(e, p) {
    if (is.null(e$status)) return("report unavailable")
    s <- e$status[e$status$package == p, ]
    if (!nrow(s)) return("not in report")
    pr <- Filter(function(x) x$package == p, e$problems)
    if (length(pr))
        return(paste("\u274c", paste(unique(vapply(pr, function(x)
            paste(x$stage, x$status), "")), collapse = ", ")))
    if (any(s$status == "WARNINGS")) return("\u26a0\ufe0f warnings")
    "\u2705 OK"
}
fmt_status <- function(x) {
    if (!length(x) || is.na(x)) return("")
    if (x %in% names(ICON)) ICON[[x]] else x
}

md <- c("# Bioconductor build status of our packages",
        sprintf("_Generated %s_", format(Sys.time(), "%Y-%m-%d %H:%M %Z")),
        "", "## Overview", "",
        paste0("| Package | ", paste(vapply(names(result), function(n)
            sprintf("%s (BioC %s)", n, result[[n]]$bioc_version), ""),
            collapse = " | "), " |"),
        paste0("|---|", strrep("---|", length(result))))
for (p in pkgs)
    md <- c(md, paste0("| ", p, " | ", paste(vapply(result, cell, "", p = p),
                                             collapse = " | "), " |"))
md <- c(md, "")

for (n in names(result)) {
    e <- result[[n]]
    md <- c(md, sprintf("## %s \u2014 BioC %s (%s)", n, e$bioc_version, e$branch),
            sprintf("Data source: %s", e$source), "")
    if (is.null(e$status)) {
        md <- c(md, "Build status could not be retrieved.", "")
        next
    }
    md <- c(md, paste0("| Package | Version | Host | ",
                       paste(STAGES, collapse = " | "), " | Last result |"),
            paste0("|---|---|---|", strrep("---|", length(STAGES) + 1)))
    for (p in pkgs) {
        s <- e$status[e$status$package == p, ]
        if (!nrow(s)) {
            md <- c(md, paste0("| ", p, " | \u2013 | \u2013 |",
                               strrep(" \u2013 |", length(STAGES) + 1)))
            next
        }
        for (h in sort(unique(s$node))) {
            sh <- s[s$node == h, ]
            stv <- vapply(names(STAGES), function(stg)
                fmt_status(sh$status[sh$stage == stg][1]), "")
            last <- suppressWarnings(max(sh$endedat, na.rm = TRUE))
            ver <- if (is.na(sh$version[1])) "" else sh$version[1]
            md <- c(md, paste0("| ", p, " | ", ver, " | ", h,
                               " | ", paste(stv, collapse = " | "), " | ",
                               if (is.finite(last)) format(last, "%Y-%m-%d") else "",
                               " |"))
        }
    }
    md <- c(md, "")
    if (length(e$problems)) {
        md <- c(md, sprintf("### Errors in %s", n), "")
        for (pr in e$problems)
            md <- c(md, sprintf("#### %s \u2014 %s %s on %s",
                                pr$package, pr$stage, pr$status, pr$host),
                    sprintf("[Full log](%s)", pr$url), "", "```",
                    pr$excerpt, "```", "")
    } else md <- c(md, sprintf("No INSTALL/BUILD/CHECK errors in %s.", n), "")
}
md <- gsub("\\| NA \\|", "|  |", md)
writeLines(md, out_md)

## ---- json + GitHub outputs --------------------------------------------------
json_escape <- function(x) {
    x <- paste(as.character(x), collapse = "\n")
    x <- iconv(x, "", "UTF-8", sub = "?")
    x <- gsub("\033\\[[0-9;]*[A-Za-z]", "", x, useBytes = TRUE) # ANSI colours
    x <- gsub("\r\n?", "\n", x, useBytes = TRUE)
    x <- gsub("\\\\", "\\\\\\\\", x, useBytes = TRUE)
    x <- gsub("\"", "\\\\\"", x, useBytes = TRUE)
    x <- gsub("\n", "\\\\n", x, useBytes = TRUE)
    x <- gsub("\t", "\\\\t", x, useBytes = TRUE)
    ## drop any remaining control characters (invalid in JSON strings)
    gsub("[\001-\037\177]", "", x, useBytes = TRUE)
}
probs <- unlist(lapply(result, function(e) lapply(e$problems, function(p)
    sprintf(paste0("{\"branch\":\"%s\",\"bioc_version\":\"%s\",\"package\":\"%s\",",
                   "\"host\":\"%s\",\"stage\":\"%s\",\"status\":\"%s\",\"url\":\"%s\",",
                   "\"version\":\"%s\",\"excerpt\":\"%s\"}"),
            e$branch, e$bioc_version, p$package, p$host, p$stage, p$status,
            p$url, json_escape(p$version), json_escape(p$excerpt)))))
writeLines(paste0("{\"problems\":[", paste(probs, collapse = ","), "]}"), out_json)

n_err <- length(probs)
message(n_err, " error(s) found; report written to ", out_md)
gh <- Sys.getenv("GITHUB_OUTPUT")
if (nzchar(gh))
    cat(sprintf("has_errors=%s\nn_errors=%d\n",
                if (n_err) "true" else "false", n_err),
        file = gh, append = TRUE)
if (all(vapply(result, function(e) is.null(e$status), TRUE)))
    stop("no build status could be retrieved")
