# OpenMo HTTP 400 investigation

Step 1 only. No repository repair, model change, or PR. The live endpoint was
OpenMo /v1/chat/completions, model deepseek-v4-pro. The original production
request was reconstructed from the saved Colorama issue 372, source at
841634ed2a0da5d5ac2d867db533da8131266cb2, and the production prompt at
1137fea. The input bound matched the saved 7,116. The original bytes were not
logged, so exact historical identity is unproven.

## Paired probes

Each curl condition ran twice. Start with a single user message,
'Hello. Return JSON {"ok":true}.', max_tokens 128 and stream false.
The first six rows are cumulative. The next rows vary the final control
independently unless indicated. HTTP 200 here measures acceptance only.

| Condition | HTTP result |
| --- | --- |
| Plain | 2/2 accepted |
| Add JSON object response format | 2/2 accepted |
| Enable thinking | 2/2 accepted |
| Add high reasoning effort | 2/2 accepted |
| Enable stream | 2/2 accepted |
| Include stream usage | 2/2 accepted |
| Repeat last control after failures | 2/2 accepted |
| Change user text to a short arithmetic question | 2/2 accepted |
| Single-line helpful-assistant prefix in user message | 2/2 accepted |
| Replace first space with a newline | 2/2 rejected |
| Add a system message containing only Hi | 2/2 rejected |
| Append 250 repetitions of a and a space | 2/2 rejected |
| Production system plus hello | 2/2 rejected |
| Production messages | 2/2 rejected |
| Production messages with half the user text | 2/2 rejected |
| Production messages without response_format | 2/2 rejected |
| Production messages without streaming or stream options | 2/2 rejected |
| Production messages at original max_tokens 6000 | 2/2 rejected |

Additional controls also failed twice each: production rules alone or probe
instructions alone as system, generic assistant system, production system
with a bare greeting, issue text with and without a JSON reminder,
production system with greeting without JSON mode, flattened production
instructions with greeting, and generic system with greeting on plain settings.

54 curl requests: 18 HTTP 200, 36 HTTP 400. All 400 bodies were identical:
{"error":{"message":"Upstream rejected this request","type":"invalid_request_error"}}.
A separate urllib control got HTTP 403 (1010) and was stopped. It cannot
confirm or disprove transport parity. A local HTTP receiver independently
confirmed byte-identical curl JSON for five representative payloads, including
the production messages at 128 output tokens.

The failure is reproducible at the gateway before generation. Message shape
and content affect acceptance even on tiny inputs. Neither JSON mode nor
streaming is necessary for rejection. The response does not identify the
internal validation rule, routing policy, or which upstream component rejected
it. Do not remove system instructions or flatten untrusted data as a workaround.
Next evidence needed is the provider's trace for a paired success and failure.

## Accounting and diagnostics

OpenMo cumulative actual_cost went from $0.477906198 to $0.478534056,
a $0.000627858 delta under the $0.05 cap. The usage counter increased by
18 requests and 1,386 tokens. The displayed balance was stale. Budget checks
reserved input and maximum output before paired calls and reconciled rejected
requests against provider usage. No benchmark results were generated.

Production now saves the JSON payload, HTTP status and error body in the
ignored run folder per call. Authorization is kept separate and configured
credential values are redacted. Local diagnostic files are not published.
