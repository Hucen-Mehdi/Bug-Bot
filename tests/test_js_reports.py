import json

import simple_loop as loop


def test_jest_summary():
    report = dict(numRuntimeErrorTestSuites=0, numTotalTests=2, numFailedTests=1,
                  numPassedTests=0, success=False, testResults=[dict(assertionResults=[
                      dict(fullName="x", status="failed"), dict(fullName="y", status="pending")])])
    task = {"test": "npx jest a"}
    assert loop.javascript_cases(task, 1, "FAIL a\n" + json.dumps(report)) == (["x"], [])
    report["numRuntimeErrorTestSuites"] = 1
    assert loop.javascript_cases(task, 1, json.dumps(report)) == ([], [])


def test_qunit_summary():
    task = {"test": "node test/test.js"}
    out = 'QUNIT ["m","x",2]\nQUNIT ["m","y",0]\nPASS: 1  FAIL: 2  TOTAL: 3'
    assert loop.javascript_cases(task, 1, out) == (["m / x"], ["m / y"])
    assert loop.javascript_cases(task, 1, out.splitlines()[0]) == ([], [])


def test_tap_nested_plan():
    task = {"test": "npx tap test.js"}
    out = """TAP version 13
# Subtest: suite
    1..2
    ok 1 - x
    not ok 2 - y
not ok 1 - suite # time=4ms
1..1"""
    assert loop.javascript_cases(task, 1, out) == (["suite / y"], ["suite / x"])
    for bad in [out[:-4], out.replace("1..2", "1..3"), out.replace("not ok 1", "ok 1")]:
        assert loop.javascript_cases(task, 1, bad) == ([], [])
