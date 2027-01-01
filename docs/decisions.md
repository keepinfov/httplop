# Design decisions

## D-001 — scan a stream once, and leave the following bytes with the caller

Status: approved · 2027-01-01

Add the pure `httplop:read` module, separate from the finite-buffer codec and
from future waiting transport. `request(&Limits)` and
`response(&Method, &Limits)` create a checked `Reader`. `feed(reader, input,
start, end)` accepts a checked half-open range without substring copies and
returns a `Step` with a relative consumed count and `Event:Need`, `Message` or
`Closed`. One step stops at one message boundary; remaining pipeline or tunnel
bytes stay in the caller's unchanged input. A response reader keeps an explicit
request method; informational responses remain individual messages. A caller
changes readers when the method context changes.

Retain bounded metadata/body storage and persistent line, framing and position
cursors. Scan each input byte once; invoke the existing grammar once per
completed head, chunk-size line or trailer section, never once per fragment.
Partial lines fail at their configured bounds without waiting for a newline.
Decoded body and individual chunk limits are independent of wire metadata.
Validate local ranges and nonnegative overflow-safe limits before reading or
growing storage. Ordinary complete-section snapshots and final data clones
remain linear costs, not a zero-copy claim. Preserve all existing finite-buffer
entry points, method/status framing rules and binary body representations.

Explicit `eof` distinguishes clean close from a truncated head, fixed body or
chunked body. Only EOF completes a close-delimited response. `Error` separates
invalid local input, malformed syntax, configured limits and truncation.
Local argument errors leave a healthy reader usable; stream errors latch and
cannot be resumed or resynchronized. Feed after clean EOF consumes nothing and
reports `Closed`. Neither a `Need` result nor successful parsing grants a new
I/O deadline: transport retains its own original cancellation and deadline.
This module owns no descriptor and performs no network or other I/O.
