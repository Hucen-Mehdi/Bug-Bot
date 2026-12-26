"""Falsifiable investigation leads derived from per-test observations only."""

import re
from collections import defaultdict
from pathlib import Path

from bugbot.patches.edit import _is_test_path

QUESTIONS = {
    "arc": "Does the predicate route this input to the wrong branch?",
    "return": "Does the caller expect a different result category?",
    "call": "Is this call site dispatching to the wrong implementation?",
}


def investigate(files, runtime):
    """Test the prediction that a specific outcome occurs only on failing paths."""
    if not runtime or runtime.get("status") != "ok" or not runtime.get("controls"):
        return []
    if runtime.get("capped"):
        return []
    groups = defaultdict(list)
    lines = {}
    for kind, path, line, extra, end, failed, passed in runtime.get("links", []):
        if path not in files or _is_test_path(Path(path)):
            continue
        if path not in lines:
            lines[path] = files[path].splitlines()
        if not 1 <= line <= len(lines[path]):
            continue
        if kind == "arc":
            if not re.match(r"\s*(if|elif|for|while)\b", lines[path][line - 1]):
                continue
            outcome = f"line {end}"
        elif kind == "call":
            if extra not in files or _is_test_path(Path(extra)):
                continue
            outcome = f"{extra}:{end}"
        else:
            outcome = extra
        site = end if kind == "return" else line
        groups[kind, path, site].append((outcome, line, failed, passed))

    candidates = []
    for (kind, path, site), observations in groups.items():
        controls = {value for value, _, _, good in observations if good}
        if not controls:
            continue
        for value, line, bad, good in observations:
            if not bad or good or value in controls:
                continue
            # A control must reach the same decision, function or call site.
            support = max(g for _, _, _, g in observations)
            score = (
                bad / runtime["failures"],
                support / runtime["controls"],
                kind == "arc",
                kind == "call",
            )
            lead = {
                "kind": kind,
                "path": path,
                "line": line,
                "site": site,
                "question": QUESTIONS[kind],
                "prediction": value,
                "failing": bad,
                "total": runtime["failures"],
                "alternatives": sorted(controls)[:3],
                "control_support": support,
            }
            candidates.append((score, lead))
    ranked = []
    for _, lead in sorted(candidates, key=lambda pair: pair[0], reverse=True):
        if any(h["path"] == lead["path"] and abs(h["line"] - lead["line"]) < 6 for h in ranked):
            continue
        ranked.append(lead)
        if len(ranked) == 4:
            break
    return ranked


def describe(lead):
    return (
        f"{lead['path']}:{lead['line']} {lead['question']} "
        f"{lead['prediction']} seen in {lead['failing']}/{lead['total']} failures, "
        f"absent in sampled passes at this site. Passing alternatives: {lead['alternatives']}."
    )


def follow_up(tools, leads, paths, attempted):
    """After a failed patch, inspect a fresh site without assuming its cause is proven."""
    for lead in sorted(leads, key=lambda h: h["path"] in paths):
        path, line = lead["path"], lead["line"]
        if (path, line) in tools.seen:
            continue
        snippet = tools.read({"path": path, "start": max(1, line - 5), "end": line + 12})
        tools.history.append(
            f"Previous patch did not verify: {attempted[:300]}. Check this competing "
            f"explanation against the test evidence before editing: {describe(lead)}\n{snippet}"
        )
        return lead
    return None
