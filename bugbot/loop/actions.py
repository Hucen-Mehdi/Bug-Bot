"""One model-facing action format for production sessions."""
import re


def command(reply):
    match = re.fullmatch(r"\x60{3}bash\n(.+?)\n\x60{3}", reply.strip(), re.S)
    if not match or not match[1].strip() or "\x60\x60\x60" in match[1] or "\0" in match[1]:
        raise ValueError("Send exactly one fenced bash block with no surrounding text.")
    if len(reply.encode()) > 24000:
        raise ValueError("Command too long. Split it into smaller steps.")
    return match[1]


def action_content(reply):
    """Discard a single provider reasoning envelope only before a valid action."""
    text = reply.strip()
    if not text.startswith("<thinking>") or len(text.encode()) > 24000:
        return reply
    prefix, end, candidate = text.partition("</thinking>")
    if (not end or prefix.count("<thinking>") != 1 or "\x60\x60\x60" in prefix
            or "\0" in text or "</thinking>" in candidate or "<thinking>" in candidate):
        return reply
    try:
        command(candidate)
    except ValueError:
        return reply
    return candidate.strip()
