"""Conservative per-request reservations and run-level accounting."""
import json
import math
import time

from openmo_stream import RequestRejected
from .context import FIX, INVESTIGATE, compact_fixer
from .transport import InvalidReply, deepseek, timed_json, validate_reply

def output_allowance(cap_nano, spent_nano, prompt_tokens, input_rate, output_rate,
                     maximum, minimum, log, margin=0):
    """Integer nanodollars. Reserve uncached input before allocating output."""
    reserved = prompt_tokens * input_rate
    available = max(0, cap_nano - margin - spent_nano - reserved)
    limit = min(maximum, available // output_rate)
    if limit < minimum:
        log(dict(event="cost_guard", cap_nano=cap_nano, spent_nano=spent_nano,
                 input_reserved_nano=reserved, margin_nano=margin,
                 affordable_output=limit, minimum=minimum, maximum=maximum))
        return 0
    return limit


def deepseek_rates(now):
    # Reserve peak rates if the next 240-second request could touch a peak window.
    for instant in (now, now + 240):
        utc = time.gmtime(instant)
        if utc.tm_wday < 5 and utc.tm_hour in (1, 2, 3, 6, 7, 8, 9):
            return 1320, 44, 3960
    return 660, 22, 1980


def allocate_cap(available, tasks_left, hard_cap=0.20, *, prior=()):
    """Recompute from uncommitted dollars before each sequential run."""
    if tasks_left < 1 or not 0 <= available < float("inf") or not hard_cap > 0:
        raise ValueError("Invalid remaining budget or task count")
    # Leave an equal share for later tasks. Unused money rolls forward.
    remaining = int(available * 1e9)
    for record in prior:
        spent = record.get("estimated_cost_usd", record.get("usd"))
        held = record.get("held_usd", record.get("reserved", 0))
        if spent is None or not (0 <= spent <= .20 and 0 <= held <= .20):
            raise ValueError("Missing or invalid prior charges")
        # An unpriced provider failure cannot be assumed free.
        if (record.get("stop") == "api_error" or record.get("provider_errors")) and not held:
            raise ValueError("Unresolved provider charge; supply a reconciled balance")
        remaining -= math.ceil(spent * 1e9) + math.ceil(held * 1e9)
    return min(.20, hard_cap, max(0, remaining) // tasks_left / 1e9)


class DeepSeekBudget:
    """Per-run nanodollar ledger. Reasoning is part of completion_tokens."""
    rates = staticmethod(deepseek_rates)
    send_json = staticmethod(timed_json)

    def __init__(self, cap, log, transport=None, *, metered=False):
        self.metered = metered
        self.settle = None
        self.inflight = 0
        self.transport = transport
        self.cap = int(min(cap, 0.20) * 1e9)
        self.spent = 0
        self.prefix = []
        self.prompt_tokens = 0
        self.log = log
        self.timeouts = 0
        self.held = 0
        self.truncated = 0

    def input_bound(self, messages):
        # Only reuse a measured prefix if no older output was shortened.
        same = messages[:len(self.prefix)] == self.prefix
        suffix = messages[len(self.prefix):] if same else messages
        prompt = self.prompt_tokens if same else 0
        prompt += len(json.dumps(suffix, ensure_ascii=False).encode()) + 32 * len(suffix) + 512
        return prompt

    def request(self, messages, left, *, ceiling=None, json_object=False):
        started = time.monotonic()
        try:
            return self._request(messages, left, ceiling, json_object)
        except RequestRejected as error:
            # Only the Fixer has a shell reply contract. Never re-send a bad
            # payload verbatim or change the contract of other callers.
            remaining = left - (time.monotonic() - started)
            if (not error.upstream or json_object or remaining <= 20 or not messages
                    or not messages[0].get("content", "").startswith(FIX.splitlines()[0])):
                raise
            wrapped = [m.copy() for m in messages]
            wrapped[0]["content"] += (
                ' For transport, wrap the entire required response in one JSON object '
                'with a single string field "reply". Keep the fenced command or DONE inside that string.')
            self.log(dict(event="structured_recovery", http_status=400))
            result = self._request(wrapped, remaining, ceiling, True)
            if result is None:
                return None
            text, tokens, incomplete = result
            try:
                obj = json.loads(text)
                if (not incomplete and isinstance(obj, dict) and set(obj) == {"reply"}
                        and isinstance(obj["reply"], str) and obj["reply"].strip()):
                    return obj["reply"], tokens, False
            except ValueError:
                pass
            return "", tokens, True

    def _request(self, messages, left, ceiling, json_object):
        uncached, cached, output = self.rates(time.time())
        cap = self.cap if ceiling is None else min(self.cap, ceiling)
        available = max(0, cap - self.spent)
        if not available:
            return None
        prompt = self.input_bound(messages)
        minimum = 2048 if ceiling is None else 1024
        # Shorten only when history is large or a useful reply is at risk.
        # A rewritten prompt must pay the cold-input bound again.
        if ceiling is None and (self.truncated or prompt > 16000 or
                                prompt * uncached + 6000 * output + 1000000 > available):
            original = messages
            before = prompt
            for size in (2400, 1200, 600):
                candidate = compact_fixer(original, size)
                bound = self.input_bound(candidate)
                if bound < prompt:
                    messages, prompt = candidate, bound
                if prompt <= 16000 and prompt * uncached + 6000 * output + 1000000 <= available:
                    break
            if prompt < before:
                self.log(dict(event="context_compacted", before=before, after=prompt))
        window = 6000 if ceiling is not None else max(6000, 12000 * available // self.cap)
        # Reallocate surplus on the single allowed recovery, within the original cap.
        recovering = ceiling is None and self.truncated > 0
        if recovering:
            window = max(window, min(16000, self.truncated * 5 // 4))
        # Reserve only surplus beyond a useful reasoning turn. On actual timeout
        # the full possible charge is still debited before any recovery.
        if not self.metered and not self.timeouts and ceiling is None and not recovering:
            surplus = available - prompt * uncached - 6000 * output - 1000000
            retry = uncached * (prompt + 512) + output * minimum + 1000000
            cap -= min(max(0, surplus), retry)
        limit = output_allowance(cap, self.spent, prompt, uncached, output,
                                 min(window, 1000000 - prompt), minimum,
                                 self.log, 1000000)
        if not limit:
            return None
        payload = dict(model="deepseek-v4-pro", messages=messages, max_tokens=limit,
                       thinking={"type": "enabled"}, reasoning_effort="high", stream=False)
        if json_object or (messages and messages[0].get("content") == INVESTIGATE):
            payload["response_format"] = {"type": "json_object"}
        self.inflight = prompt * uncached + limit * output
        self.log(dict(event="request", max_tokens=limit, input_bound=prompt, inflight_nano=self.inflight))
        try:
            if self.transport:
                data = self.transport(payload, min(240, left))
            else:
                data = deepseek(payload, min(240, left), self.send_json)
            validate_reply(data)
        except RequestRejected as error:
            # Keep a conservative reservation until provider billing is reconciled.
            charge = prompt * uncached + limit * output
            self.held += charge
            self.spent += charge
            self.log(dict(event="request_rejected", http_status=400, upstream=error.upstream,
                          held_nano=charge, remaining_nano=self.cap - self.spent))
            raise
        except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
            # A late response cannot execute a command. It may still be billed.
            charge = uncached * prompt + output * limit
            self.held += charge
            self.spent += charge
            self.timeouts += 1
            self.log(dict(event="timeout_reserve", held_nano=charge,
                          remaining_nano=self.cap-self.spent))
            if not isinstance(error, TimeoutError):
                raise InvalidReply("Unreadable response") from error
            raise
        finally:
            self.inflight = 0
        usage = data["usage"]
        self.prompt_tokens = usage["prompt_tokens"]
        details = usage.get("prompt_tokens_details") or {}
        hits = usage.get("prompt_cache_hit_tokens", details.get("cached_tokens", 0) if isinstance(details, dict) else 0)
        if type(hits) is not int or not 0 <= hits <= self.prompt_tokens:
            hits = 0
        actual = self.settle(usage) if self.settle else None
        charge = (self.prompt_tokens - hits) * uncached + hits * cached + usage["completion_tokens"] * output
        self.spent += actual if actual is not None else charge
        self.prefix = [m.copy() for m in messages]
        choice = data["choices"][0]
        self.log(dict(event="usage", usage=usage, spent_nano=self.spent-self.held, finish=choice["finish_reason"],
                      billed_nano=actual, cached_tokens=hits, token_cost_nano=charge))
        self.truncated = (limit if ceiling is None and choice["finish_reason"] == "length"
                          and usage["completion_tokens"] >= limit else 0)
        text = choice["message"].get("content") or ""
        return text, usage["total_tokens"], choice["finish_reason"] == "length" or not text.strip()
