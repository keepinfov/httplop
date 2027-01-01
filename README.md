# httplop

HTTP/1.1 message parsing and serialization for
[Slopium](https://github.com/keepinfov/slopium). The finite-buffer codec originated
on 0.15.0; the new incremental reader requires the development toolchain pinned
by this repository's CI, including bounded `core:bytes` and current-owner field
reborrows. It is not supported on the old 0.15.0 compiler.

The message syntax is RFC 9112's and the semantics are RFC 9110's. There is no
network in this package and there will not be one: it reads bytes and writes
bytes, and a caller that has a socket supplies the socket. That is what makes
it testable, and it is what makes it the right shape for a `std:net` to use
later without this package changing.

## What it provides

- Request lines, status lines, the field section, and the four request-target
  forms of RFC 9112 §3.2, with the raw target kept verbatim.
- Field lines with `tchar` name validation, OWS trimming, `obs-text` values,
  and obs-fold either replaced by a space (RFC 9112 §5.2) or refused.
- Message framing per RFC 9112 §6: `Content-Length`, `Transfer-Encoding`,
  the chunked transfer coding, the trailer section, and close-delimited
  responses. Response framing also applies RFC 9112 §6.3's status and method
  rules: `1xx`, `204`, `304`, any response to `HEAD`, and a `2xx` response to
  `CONNECT` always end at the head with `BodyPlan:NoBody` whatever the framing
  fields say, and the bytes after the head stay unconsumed.
- The rules that stop request smuggling: `Transfer-Encoding` and
  `Content-Length` in one message is an error; a `Content-Length` that is not
  1*DIGIT, or that disagrees with itself, is an error.
- Byte offsets plus 1-based line and column positions in `ParseError`, and an
  `Incomplete` kind that means "read more" rather than "malformed".
- `Limits`: a ceiling on the start line, a field line, the field count, the
  head, the body and a single chunk. Every one of them is the caller's to
  lower, and a parser with no ceiling is a denial of service waiting for a
  caller. `max-body-bytes` is enforced on fixed-length, chunked and
  close-delimited (`UntilClose`) bodies alike, and `max-head-bytes` is measured
  against the complete head or the trailer section it bounds — never
  against an absolute offset in the buffer, so a large chunked body does not
  count against its trailer section.
- A serializer with an unchecked and a checked entry point, and a builder that
  refuses a field name or value that could split a header in two.
- Linear output construction through Slopium's `std:builder`.
- `httplop:read`: a bounded incremental reader with checked half-open input
  ranges, persistent framing cursors and explicit EOF. It stops at one message
  boundary without copying a following pipeline or tunnel into an internal queue.

## Source and release status

The canonical repository is
[keepinfov/httplop](https://github.com/keepinfov/httplop). The manifest version
`0.1.0` is not evidence that a corresponding Git tag has been published. This
working tree, including method-aware response parsing and the limit fixes,
is unreleased; no installable source revision or release tag is advertised yet.

Once reviewed source is published, depend on a full commit containing the
required API and let `Slopium.lock` retain its identity and package checksum.
Until then, the examples below describe the checked-out source, not a released
package. Do not substitute a machine-local path or an unverified tag in a
reproducible consumer or published installation recipe.

## Parse a request

```lisp
(take httplop:lib Request parse-request Limits limits-default
  request-line-of request-line-method request-line-target method-name target-raw
  request-fields fields-first)
(take std:prelude Result Option)
(take std:io println)

(fn main () -> i32
  (let raw "GET /index.html HTTP/1.1\r\nHost: example.com\r\n\r\n")
  (match (parse-request &raw &(limits-default))
    ((Result:Err _) 1)
    ((Result:Ok request)
      (let line (request-line-of &request))
      (println &(method-name &(request-line-method &line)))
      (let target (request-line-target &line))
      (println &(target-raw &target))
      (let fields (request-fields &request))
      (match (fields-first &fields &"host")
        ((Option:Some host) (println &host))
        ((Option:None) ()))
      0)))
```

## Incremental input

Use `httplop:read` for fragments supplied by a socket or another byte source.
It is pure: it owns neither the socket nor a timer and performs no I/O.

```lisp
(take httplop:read Reader Event Step Error request response feed eof)
(take httplop:lib Method limits-default)

;; request(&Limits) / response(&Method, &Limits) -> Result Reader Error
;; feed(&mut Reader, &String, start, end)        -> Result Step Error
;; eof(&mut Reader)                            -> Result Step Error
```

`start..end` is checked and half-open. `Step.consumed` is relative to that range,
not an absolute offset in the supplied string. Advance `start` by that count;
there is no need to make a substring. `Event:Need` means every byte of the range
was consumed but more input is required. `Event:Message` contains one complete
`Message`; any following bytes remain untouched in the caller's string. The
reader resets for another message with the same request/response context.

The runnable [two-fragment example](examples/main.slp) supplies a request ending
in `he`, followed by `lloGET /next HTTP/1.1\r\n\r\n`. Its second call returns
`hello` with `consumed = 3`, and the third call starts at 3 in that same string
and reads the following request. Expected output is in
[`examples/read.stdout`](examples/read.stdout); the native and cross gates run
and compare it, not just type-check it.

A response reader takes the request method explicitly. A `HEAD` response and a
successful `CONNECT` stop at the head; tunnel bytes belong to the caller.
Informational responses are separate messages, not silently discarded. Create
another response reader when the request-method context changes.

Call `eof` when the byte source really closes, not when a nonblocking read would
block. Only EOF completes `Body:CloseDelimited`; EOF in a partial head, fixed
body or chunked body returns `Error:Truncated`. EOF between messages returns
`Event:Closed`. After closure, valid `feed` calls consume zero bytes and return
`Closed` again. Both `feed` and `eof` can return `Error:Malformed` or `Error:Limit`
with the existing message-relative byte offset and 1-based line/column cause.
Stream errors latch: valid later calls retain that failure rather than trying to
resynchronize. `Error:InvalidInput` distinguishes local bad ranges/limits and does
not poison a healthy reader.

Start-line, field-line and metadata-section bounds apply while input is still
partial, before a newline arrives. Fixed-body and chunk declarations are checked
before their payload; decoded chunk totals and close-delimited bytes obey the
body limit. Storage retains only bounded in-progress sections and bodies, never
an unread pipeline queue. Ordinary final snapshots and clones still cost linear
space and work; this is not a zero-copy API. The scanner visits each wire byte
once and invokes the shared grammar once per completed metadata section, not per
fragment. This does not claim that every pre-existing finite-codec grammar path,
such as folded-field concatenation, has become globally linear.

Transport must keep its original cancellation and absolute deadline across all
`Need` results. A parsing step does not renew an I/O budget.

### Finite buffers and separate head/body parsing

`parse-request` / `parse-response-for` remain convenient for a complete message.
`parse-request-head` / `parse-response-head-for` and `parse-body` still expose
`Parsed.consumed` and `BodyPlan` when the head and body are deliberately separate.
Their `ParseErrorKind:Incomplete` means the supplied finite buffer ended before
that section did. Do not repeatedly parse a growing prefix in a streaming loop;
use the incremental reader above to retain progress instead.

## Parse a response

A response's framing depends on its status code and on the method of the
request it answers (RFC 9112 §6.3), so the method-aware entry points take the
`&Method`:

```lisp
(take httplop:lib Method parse-response-head-for parse-response-for
  parse-response-head parse-response response-body-plan-for response-body-plan)
(take std:prelude Result Option)

;; The full rule, with the request method in hand:
;;   - 1xx (100-199), 204 and 304 responses have no body, whatever their
;;     Content-Length or Transfer-Encoding headers say;
;;   - a response to HEAD has no body, whatever its framing headers say;
;;   - a 2xx response to CONNECT has no HTTP message body; the bytes after the
;;     head are tunnel bytes and are left unconsumed for the caller;
;;   - every other response is framed from its fields alone.
;;
;; parse-response-head-for returns Parsed Head with the BodyPlan;
;; parse-response-for returns the whole Response (Body:None for the cases
;; above). Both leave the buffer's following bytes untouched.
;;
;; parse-response-head and parse-response stay backwards-compatible and have no
;; method context: they still enforce the status rules (1xx, 204, 304), but
;; cannot apply the HEAD or CONNECT rule without a method.
;;
;; response-body-plan-for (status, &Method, fields, limits) computes the same
;; plan on its own; response-body-plan (status, fields, limits) is the
;; status-only rule.
```

For a `2xx` response to `CONNECT`, `BodyPlan:NoBody` means there is no HTTP
body — the connection has become a tunnel at the head's `consumed` offset, and
the tunnel bytes that follow belong to the caller. Non-2xx responses to
`CONNECT` are framed normally, so their error body still parses.

## Build and serialize

```lisp
(take httplop:lib Response response-new Body status-line-new version-new
  default-reason fields-new field-set-content-length write-response-checked)
(take std:prelude Result)

(fn ok ((text String)) -> Response
  (let mut fields (fields-new))
  (let sized (field-set-content-length &mut fields (len &text)))
  (response-new
    (status-line-new (version-new 1 1) 200 (default-reason 200))
    fields
    (Body:Bytes text)))
```

`write-response` and `write-request` always produce the bytes they are given.
`write-response-checked` and `write-request-checked` first prove that every line
is one a parser could read back: a field name that is not a token, a value
carrying a CR, a status that is not three digits and a target with a space in it
are each refused by name. The pair mirrors `jsonlop`'s `stringify` and
`stringify-checked`, and for the same reason: refusing is the caller's decision
to make.

## Bytes in, bytes out

```lisp
(take httplop:lib Request Response serve-request echo-request Limits limits-default)

(fn answer ((socket-bytes &String)) -> String
  (serve-request socket-bytes &(limits-default) echo-request))
```

`serve-request` parses, calls the handler and writes the response. A request
that cannot be read at all becomes a `400` carrying the parser's reason, because
a server that drops the connection leaves the client guessing. The handler is an
ordinary function value, so a real server passes its router and a test passes
a stub.

## Public model

```text
Version        major, minor
Method         Get Head Post Put Delete Connect Options Trace Patch | Other(name)
RequestTarget  form (Origin | Absolute | Authority | Asterisk), raw
RequestLine    method, target, version
StatusLine     version, status, reason
Field          name, value
FieldList      fields, in arrival order, duplicates kept
Request        line, fields, body
Response       line, fields, body
Body           None | Bytes(String) | Chunked(ChunkedBody) | CloseDelimited(String)
ChunkedBody    chunks, trailers
BodyPlan       NoBody | Fixed(length) | Chunked | UntilClose
Head           RequestHead(line, fields, plan) | ResponseHead(line, fields, plan)
Message        RequestMessage(Request) | ResponseMessage(Response)
Parsed(T)      value, consumed
ParseError     kind, message, offset, line, column
Limits         the six ceilings, strict-crlf, reject-obs-fold
```

Accessors clone their result, because a reference cannot leave the Slopium
function that created it. Matching directly on the types remains available when
a caller wants to keep a borrow inside one scope.

Field names are compared case-insensitively (`field-name-equals`); field values
are not. `fields-first` returns the first value of a name, `fields-all` every one
of them in order, and `fields-equal` compares two sections as sequences, because
RFC 9110 §5.3 is why a comparison that reordered them would call two different
messages equal.

## Strictness

A parser's leniency is a security property, so it is written down:

- the request line is `method SP target SP version` with exactly one SP between
  the parts. RFC 9112 §3 permits splitting on any whitespace; this parser does
  not, because two parsers that disagree about where a request line ends is what
  request smuggling is made of;
- a status line may omit the space after the code when the reason phrase is
  empty (`HTTP/1.1 200`), which RFC 9112 §4's word-boundary leniency covers and
  which clients in the wild send;
- a bare CR or LF is refused unless `Limits.strict-crlf` is off;
- obs-fold is replaced by a space, or refused when `Limits.reject-obs-fold` is
  on, which are the two things RFC 9112 §5.2 allows a recipient to do;
- only the `chunked` transfer coding is implemented. Any other final coding on a
  request is refused, and on a response it makes the body close-delimited, which
  is what RFC 9112 §6.3 would have it do;
- a response whose status or request method forbids a body is terminated by the
  head before its framing fields are read: `1xx`, `204` and `304` responses, any
  response to `HEAD`, and a `2xx` response to `CONNECT` never read body bytes,
  even when `Content-Length` or `Transfer-Encoding` is present;
- `max-body-bytes` bounds a close-delimited response body as well as fixed and
  chunked ones, and `max-head-bytes` bounds the complete head (start line, fields
  and terminating empty line) and each trailer section (including its empty
  terminator) by that section's own size rather than its place in the buffer.

## CLI

```sh
slopium run -- --help
slopium run -- --demo
slopium run -- --file /path/to/message.http
slopium run -- --request /path/to/request.http
slopium run -- --response /path/to/response.http
slopium run -- --bench
```

The benchmark uses `std:time:monotonic`, not a platform-specific `extern`.

## Verify

```sh
slopium fmt --check
slopium check --frozen
slopium test --frozen
slopium test --release --frozen
```

## Reader verification

CI checks all 113 package tests and the compiled reader ledger on x86-64 and
AArch64/QEMU in dev and release. Native checks include ASan/UBSan with leak
detection and strict Valgrind; cross execution is not called native ARM testing.
No external network or timing threshold is used by these reader tests.

With the pinned toolchain checked out and built, run one cell locally:

```sh
export SLOPIUM_ROOT=/path/to/slopium
export SLOPIC="$SLOPIUM_ROOT/target/debug/slopic"
python3 scripts/read-check.py --profile dev --strict
```

`--target aarch64-unknown-linux-gnu` requires QEMU and the GNU cross compiler.
Missing cross tools are an error, not a successful skip. Without `--strict`,
missing native Valgrind is explicitly reported as not run. The gate retains
logs and numerical ledgers under `target/read-check/<target>/<profile>/`.

The C accounting harness calls the real compiled public reader and wraps runtime
allocation/free, string-byte reads and packed-string snapshots. Growing heads,
fixed/close bodies, chunk counts and a large unconsumed pipeline are each fed
whole, seven bytes at a time and one byte at a time. Snapshot counts/bytes are
exact, including builder work inside the shared framing grammar; read counts
must not depend on fragmentation. Construction, temporary results, final clones
and cleanup are included in allocation and peak-memory ceilings; only the
caller's unchanged input is outside them. Compiled copies that reparse a growing
prefix or reset the start cursor must fail for their expected assertion/panic,
not a compile failure or an unrelated crash. Generated assembly loads are not
instrumented by C-only ASan, which is why exact observations and Valgrind remain
separate requirements.
