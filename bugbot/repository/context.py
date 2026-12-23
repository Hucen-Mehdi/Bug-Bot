"""Bounded, relevant evidence selection for model prompts (Step 5).

Start from the issue text, rank files by keyword overlap with the bug
description, and cap total characters so no call carries a repo dump.
"""

import re

STOP = {"the", "a", "an", "is", "in", "on", "of", "to", "and", "or",
        "when", "with", "for", "it", "this", "that", "not", "are"}


def _keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", text.lower())
            if w not in STOP}


def select_evidence(files: dict[str, str], description: str,
                    budget_chars: int = 48000, per_file_chars: int = 12000,
                    max_files: int = 15) -> dict[str, str]:
    words = _keywords(description)

    def score(item):
        path, content = item
        name_hits = sum(3 for w in words if w in path.lower())
        body_hits = sum(1 for w in words if w in content.lower())
        test_bonus = 2 if "test" in path.lower() else 0
        return (-(name_hits + body_hits + test_bonus), path)

    ranked = sorted(files.items(), key=score)[:max_files]
    evidence, used = {}, 0
    for path, content in ranked:
        if used >= budget_chars:
            break
        piece = content[:min(per_file_chars, budget_chars - used)]
        evidence[path] = piece
        used += len(piece)
    return evidence
