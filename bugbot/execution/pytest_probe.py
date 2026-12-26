"""Executed as a script *inside* the networkless test sandbox, never on the host."""

import json
import sys
from collections import Counter

import pytest


def shape(value):
    """No repr, attribute lookup, equality, iteration, or user-defined operations."""
    kind = type(value)
    if value is None:
        return "none"
    if kind is bool:
        return "boolean"
    if kind is int or kind is float:
        return "number"
    if kind is str or kind is bytes:
        return "text"
    if kind is list or kind is tuple or kind is dict or kind is set or kind is frozenset:
        return "container" if len(value) else "empty"
    return "opaque"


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
        if self.clock >= 200000:
            self.capped = True
            return None
        if event == "call":
            caller = frame.f_back
            if caller and caller.f_code.co_filename.startswith("/workspace/"):
                self.note(
                    (
                        "call",
                        caller.f_code.co_filename[11:],
                        caller.f_lineno,
                        name[11:],
                        code.co_firstlineno,
                    )
                )
            return self.trace
        if event in ("line", "exception", "return"):
            self.clock += 1
            key = (name[11:], frame.f_lineno, code.co_firstlineno)
            if key not in self.events and len(self.events) >= 4000:
                self.capped = True
                return None
            entry = self.events.setdefault(key, [0, "", False])
            entry[0] = self.clock
            # Frame identity separates recursion and nested callbacks. Do not retain frames.
            identity = id(frame)
            if event == "line":
                previous = self.last.get(identity)
                if previous is not None and previous != frame.f_lineno:
                    self.note(("arc", name[11:], previous, "", frame.f_lineno))
                if len(self.last) < 1000:
                    self.last[identity] = frame.f_lineno
            elif event == "exception":
                entry[1] = type.__getattribute__(arg[0], "__name__")[:60]
                self.last.pop(identity, None)
            elif event == "return":
                entry[2] = True
                # Exception unwinding also emits return(None). Skip it.
                if self.last.pop(identity, None) is not None and not code.co_flags & 0x220:
                    self.note(
                        ("return", name[11:], frame.f_lineno, shape(arg), code.co_firstlineno)
                    )
        return self.trace

    def note(self, item):
        if len(self.links) < 4000:
            self.links.setdefault(item, None)
        else:
            self.capped = True

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        if item.nodeid not in self.sample or len(self.runs) >= 20:
            yield
            return
        self.clock = 0
        self.capped = False
        self.events = {}
        self.last = {}
        self.links = {}
        previous = sys.gettrace()
        sys.settrace(self.trace)
        try:
            yield
        finally:
            sys.settrace(previous)
            self.runs[item.nodeid] = (self.events, self.capped, False, self.links)

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.nodeid in self.runs:
            events, capped, _, links = self.runs[report.nodeid]
            self.runs[report.nodeid] = (events, capped, report.passed, links)

    def summary(self):
        failed, passed, details = Counter(), Counter(), {}
        controls = 0
        capped = False
        observed = []
        positive, negative = Counter(), Counter()
        for name, (events, cut, ok, links) in self.runs.items():
            capped |= cut
            if name not in self.targets:
                if ok:
                    passed.update(events.keys())
                    negative.update(links.keys())
                    controls += 1
                continue
            observed.append(name)
            failed.update(events.keys())
            positive.update(links.keys())
            for key, data in events.items():
                details[key] = data
        rows = [[*key, failed[key], passed[key], *details[key]] for key in failed]
        rows.sort(key=lambda r: -r[5])
        # Retain calls, return shapes, and only arcs with multiple observed destinations.
        origins = Counter(k[1:3] for k in positive.keys() | negative.keys() if k[0] == "arc")
        links = [
            [*k, positive[k], negative[k]]
            for k in dict.fromkeys((*positive, *negative))
            if k[0] != "arc" or origins[k[1:3]] > 1
        ]
        return {
            "links": links[:1200],
            "rows": rows[:2000],
            "controls": controls,
            "observed": observed,
            "capped": capped or len(rows) > 2000 or len(links) > 1200,
        }


if __name__ == "__main__":
    probe = Probe(json.loads(sys.argv[1]))
    status = pytest.main(sys.argv[2:], plugins=[probe])
    print("\nBUGBOT_TRACE=" + json.dumps(probe.summary(), separators=(",", ":")), file=sys.stderr)
    sys.exit(int(status))
