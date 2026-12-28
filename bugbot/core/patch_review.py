"""Reject test-dependent production edits before publishing a verified diff."""
import difflib
import re


_TEST_CONTEXT = re.compile(
    r"\b(?:PYTEST_CURRENT_TEST|NODE_ENV\s*(?:===?|!==?)\s*['\"]test['\"]|"
    r"JEST_WORKER_ID|VITEST_WORKER_ID|unittest\.mock|testing\.Testing\s*\(|"
    r"pytest\.skip\s*\(|test\.v\b|flag\.Lookup\(['\"]test\.|"
    r"(?:sys\.modules|process\.argv).{0,60}\b(?:pytest|unittest|jest|mocha)\b)"
)
_STACK = re.compile(
    r"\b(?:runtime\.(?:Caller|Callers|FuncForPC)|inspect\.(?:stack|currentframe)|"
    r"sys\._getframe|traceback\.extract_stack|Error\.captureStackTrace)\b|"
    r"new\s+Error\([^)]*\)\.stack"
)
_EXIT = re.compile(r"\b(?:os\.Exit|os\._exit|sys\.exit|process\.exit)\(\s*(?:0\s*)?\)")
_LITERAL = r"""(?:-?\d+(?:\.\d+)?|true|false|True|False|None|null|['"][^'"\n]{0,80}['"])"""
_FIXED = re.compile(
    rf"\bif\b[^\n{{:]*?==+ *{_LITERAL}[^\n{{:]*?(?:&&|\band\b)[^\n{{:]*?"
    rf"==+ *{_LITERAL}[^\n{{:]*[{{:]\s*return\s+{_LITERAL}\s*(?:;|}}|\n|$)"
)


def review_changes(before, after, paths, tests):
    """Return red flags, never a claim that unflagged code is correct."""
    names = set()
    for case in tests:
        name = case.split("::")[-1].split("/")[0].split("[")[0]
        if len(name) >= 6 and (name.startswith(("Test", "test_")) or " " in name):
            names.add(name)
    findings = []
    for path in paths:
        old, new = (tree[path].decode("utf-8", "replace").splitlines() for tree in (before, after))
        original = "\n".join(old)
        for op, _, _, start, end in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if op not in ("replace", "insert"):
                continue
            block = "\n".join(line for line in new[start:end]
                              if not line.lstrip().startswith(("#", "//")))
            reasons = []
            if _TEST_CONTEXT.search(block):
                reasons.append("test_environment")
            if any(name in block and name not in original for name in names):
                reasons.append("test_identity")
            if _STACK.search(block):
                reasons.append("caller_inspection")
            if _FIXED.search(block):
                reasons.append("constant_for_specific_inputs")
            if _EXIT.search(block):
                reasons.append("early_success_exit")
            if reasons:
                findings.append(dict(path=path, line=start+1, reasons=reasons))
    return findings
