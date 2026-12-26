"""Executed as a script *inside* the networkless test sandbox, never on the host."""

import json
import sys
from collections import Counter

import pytest


class Probe:
    def __init__(self, targets):
        self.targets = set(targets)
        self.sample = set()
        self.runs = {}

    def pytest_collection_finish(self, session):
        ids = [item.nodeid for item in session.items]
        for i, name in enumerate(ids):
            if name in self.targets:
                self.sample.update(ids[max(0, i - 2) : i + 3])

    def trace(self, frame, event, arg):
        code = frame.f_code
        name = code.co_filename
        if not name.startswith("/workspace/") or not name.endswith(".py"):
            return None
        if event in ("line", "exception", "return"):
            self.clock += 1
            if self.clock > 200000:
                self.capped = True
                return None
            key = (name[11:], frame.f_lineno, code.co_firstlineno)
            if key not in self.events and len(self.events) >= 4000:
                self.capped = True
                return None
            entry = self.events.setdefault(key, [0, "", False])
            entry[0] = self.clock
            if event == "exception":
                entry[1] = arg[0].__name__[:60]
            if event == "return":
                entry[2] = True
        return self.trace

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        if item.nodeid not in self.sample or len(self.runs) >= 20:
            yield
            return
        self.clock = 0
        self.capped = False
        self.events = {}
        previous = sys.gettrace()
        sys.settrace(self.trace)
        try:
            yield
        finally:
            sys.settrace(previous)
            self.runs[item.nodeid] = (self.events, self.capped, False)

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.nodeid in self.runs:
            events, capped, _ = self.runs[report.nodeid]
            self.runs[report.nodeid] = (events, capped, report.passed)

    def summary(self):
        failed, passed, details = Counter(), Counter(), {}
        controls = 0
        capped = False
        observed = []
        for name, (events, cut, ok) in self.runs.items():
            capped |= cut
            if name not in self.targets:
                if ok:
                    passed.update(events.keys())
                    controls += 1
                continue
            observed.append(name)
            failed.update(events.keys())
            for key, data in events.items():
                details[key] = data
        rows = [[*key, failed[key], passed[key], *details[key]] for key in failed]
        rows.sort(key=lambda r: -r[5])
        return {
            "rows": rows[:2000],
            "controls": controls,
            "observed": observed,
            "capped": capped or len(rows) > 2000,
        }


if __name__ == "__main__":
    probe = Probe(json.loads(sys.argv[1]))
    status = pytest.main(sys.argv[2:], plugins=[probe])
    print("\nBUGBOT_TRACE=" + json.dumps(probe.summary(), separators=(",", ":")), file=sys.stderr)
    sys.exit(int(status))
