"""Parse complete model replies. Only read-only actions may share a turn."""
import json
import re

from bugbot.core.errors import PatchError


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


_DECODER = json.JSONDecoder(object_pairs_hook=_unique)
_TAG = re.compile(r"<arg_key>(\w+)</arg_key>\s*<arg_value>(.*?)</arg_value>", re.S)


def _tagged(text):
    body, end, tail = text[len("<tool_call>"):].partition("</tool_call>")
    if not end or "<tool_call>" in body:
        raise ValueError("incomplete tag")
    name = body.partition("<arg_key>")[0]
    call = {"tool": name.strip()}
    rest = body[len(name):]
    while rest:
        match = _TAG.match(rest)
        if not match or match[1] in call:
            raise ValueError("invalid argument")
        key, value = match.groups()
        if key in ("start", "end", "test", "edits"):
            value = _DECODER.decode(value)
        call[key] = value
        rest = rest[match.end():].lstrip()
    return call, tail


def decode_calls(raw, *, edit_only=False):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 40000:
        raise PatchError("Return one small JSON tool call.")
    text = raw.strip()
    first = re.search(r'\{|\[|<tool_call>|```', text)
    if not first:
        raise PatchError("Missing tool call. Return JSON only.")
    text = text[first.start():]
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text[:-3], flags=re.I).strip()
    calls = []
    try:
        while text:
            if text.startswith("<tool_call>"):
                call, text = _tagged(text)
            else:
                try:
                    call, end = _DECODER.raw_decode(text)
                    # A trailing test=true flag outside a complete edit object
                    # has one safe interpretation in the edit-only phase.
                    if (edit_only and isinstance(call, dict) and call.get("tool") == "edit"
                            and set(call) == {"tool", "reason", "edits"}
                            and re.fullmatch(r'\s*,\s*"test"\s*:\s*true\s*}', text[end:])):
                        call["test"] = True
                        end = len(text)
                except json.JSONDecodeError as exc:
                    # A stray closing quote after a numeric read bound.
                    if (not re.search(r'"(?:start|end)"\s*:\s*\d+$', text[:exc.pos])
                            or text[exc.pos:exc.pos+1] != '"'):
                        raise
                    text = text[:exc.pos] + text[exc.pos+1:]
                    call, end = _DECODER.raw_decode(text)
                    if not isinstance(call, dict) or call.get("tool") != "read":
                        raise
                text = text[end:]
            # The repair phase has exactly one permitted action. Some providers
            # emit only its arguments. Never infer a write during investigation.
            if edit_only and isinstance(call, dict) and call.get("edits") == []:
                raise PatchError("Empty edits. Supply a replacement using the numbered source already provided.")
            if (edit_only and isinstance(call, dict) and set(call) == {"edits", "reason", "test"}
                    and call["test"] is True and isinstance(call["reason"], str)
                    and call["reason"].strip() and isinstance(call["edits"], list) and call["edits"]):
                call["tool"] = "edit"
            if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
                raise ValueError("invalid object")
            json.dumps(call, ensure_ascii=False, allow_nan=False).encode("utf8")
            calls.append(call)
            if len(calls) > 4:
                raise PatchError("Use at most four read/search calls per reply.")
            text = text.lstrip()
    except (ValueError, RecursionError) as exc:
        raise PatchError("Invalid JSON. Escape newlines in text and send one tool call.") from exc
    if not calls or (len(calls) > 1 and any(c["tool"] not in ("read", "search") for c in calls)):
        raise PatchError("Send edit or test alone. Only read/search can be grouped.")
    return calls


def decode(raw):
    calls = decode_calls(raw)
    if len(calls) != 1:
        raise PatchError("Expected one tool call.")
    return calls[0]
