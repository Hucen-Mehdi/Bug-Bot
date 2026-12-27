"""Offline affordability replay. Does not execute model commands or infer a solve."""
import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

import simple_loop as loop


def replay(folder, cap):
    rows = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf8").splitlines()]
    pre = next(e for e in rows if e.get("event") == "preflight")
    handoff = next(e for e in rows if e.get("event") == "fixer_handoff")
    assert handoff["spent_nano"] + handoff["remaining_nano"] == int(cap * 1e9)
    packet = handoff["evidence"].copy()
    packet["failures"] = loop.failure_summary(pre["actual"])
    packet["traceback"] = loop.go_diagnostics(pre["output"])
    start = dict(packet, excerpts=[])
    start.pop("findings", None)
    messages = [{"role": "system", "content": loop.editor_prompt(loop.FIX, "go")},
                {"role": "user", "content": json.dumps(packet)}]
    rates = (660, 22, 1980)
    log = []
    budget = loop.DeepSeekBudget(cap, log.append)

    def measure(history, spent, investigation=False):
        # Price cold each time; only the logged historical spend is carried over.
        budget.spent, budget.prefix, budget.prompt_tokens = spent, [], 0
        log.clear()
        with patch.dict(os.environ, DEEPSEEK_API_KEY="offline"), \
             patch.object(loop, "deepseek_rates", return_value=rates), \
             patch.object(loop, "timed_json", return_value={
                 "usage": {"prompt_tokens": 0, "total_tokens": 0, "completion_tokens": 0},
                 "choices": [{"message": {"content": "offline"}, "finish_reason": "stop"}]}):
            budget.request(history, 240, ceiling=budget.cap * 3 // 10 if investigation else None)
        req = next((e for e in log if e["event"] == "request"), {})
        bound, limit = req.get("input_bound", 0), req.get("max_tokens", 0)
        assert spent + bound * rates[0] + limit * rates[2] <= budget.cap
        return {"input_bound": bound, "max_tokens": limit}

    result = {"task": folder.name, "original_cases": len(pre["actual"]), "cap": cap,
              "investigation": measure([{"role": "system", "content": loop.INVESTIGATE},
                                         {"role": "user", "content": json.dumps(start)}], 0, True)}
    edited = False
    spent = handoff["spent_nano"]
    checks = []
    for e in rows[rows.index(handoff)+1:]:
        event = e.get("event")
        if event in ("request", "cost_guard"):
            trial = measure(messages, spent)
            trial.update(old_max=e.get("max_tokens", 0), spent=spent / 1e9)
            checks.append(trial)
        elif event == "usage":
            spent = e["spent_nano"]
        elif event == "first_source_edit":
            edited = True
        elif event == "edit_reminder":
            messages.append(dict(role="user", content=loop.REMINDER))
        elif event == "incomplete":
            messages.append(dict(role="user", content="Your previous reply was incomplete. Send one short command for the next change or test."))
        elif "reply" in e:
            out = e.get("output", "")
            if (e["exit"] or "--- FAIL:" in out) and loop.go_diagnostics(out):
                out = loop.go_diagnostics(out) + "\n" + loop.clip(out, 1500)
            if not edited:
                out += "\nNo source edit detected. Implement your best supported fix now."
            messages.extend([dict(role="assistant", content=e["reply"]),
                             dict(role="user", content=f"exit {e['exit']}\n{out}")])
    result["last_two"] = checks[-2:]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    handoff = next(e for e in map(json.loads, (args.folder / "events.jsonl").read_text(
        encoding="utf8").splitlines()) if e.get("event") == "fixer_handoff")
    print(json.dumps(replay(args.folder, (handoff["spent_nano"] + handoff["remaining_nano"]) / 1e9)))
