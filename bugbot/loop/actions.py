"""One model-facing action format for production sessions."""
import re


def command(reply):
    match = re.fullmatch(r"\x60{3}bash\n(.+?)\n\x60{3}", reply.strip(), re.S)
    if not match or not match[1].strip() or "\x60\x60\x60" in match[1] or "\0" in match[1]:
        raise ValueError("Send exactly one fenced bash block with no surrounding text.")
    if len(reply.encode()) > 24000:
        raise ValueError("Command too long. Split it into smaller steps.")
    return match[1]
