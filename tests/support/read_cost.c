#ifdef NDEBUG
#error "reader cost oracle requires assertions"
#endif
#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { uint64_t len, cap; char *ptr; } SlString;
extern int64_t run(const SlString *, int64_t, int64_t, int64_t)
    __asm__("sl_fn_6d61696e3a72756e");
extern SlString *sl_rt_string_new(const char *, uint64_t);
extern void sl_rt_string_drop(SlString *);
extern void *__real_sl_rt_alloc(uint64_t);
extern void __real_sl_rt_free(void *);
extern int64_t __real_sl_rt_string_byte(const char *, int64_t, int64_t);
extern SlString *__real_sl_rt_string_from_words(const uint64_t *, int64_t, uint64_t, int64_t);

static struct { void *p; uint64_t size; } allocations[4096];
static uint64_t live, blocks, calls, requested, peak, reads, snapshots, packed;
static int active;

void *__wrap_sl_rt_alloc(uint64_t size) {
    void *p = __real_sl_rt_alloc(size);
    assert(p);
    size_t i = 0;
    while (i < 4096 && allocations[i].p) ++i;
    assert(i < 4096);
    allocations[i].p = p;
    allocations[i].size = size;
    live += size;
    ++blocks;
    if (active) {
        ++calls;
        requested += size;
        if (live > peak) peak = live;
    }
    return p;
}
void __wrap_sl_rt_free(void *p) {
    if (!p) return;
    size_t i = 0;
    while (i < 4096 && allocations[i].p != p) ++i;
    assert(i < 4096 && live >= allocations[i].size && blocks);
    live -= allocations[i].size;
    --blocks;
    allocations[i].p = NULL;
    allocations[i].size = 0;
    __real_sl_rt_free(p);
}
int64_t __wrap_sl_rt_string_byte(const char *p, int64_t n, int64_t at) {
    if (active) ++reads;
    return __real_sl_rt_string_byte(p, n, at);
}
SlString *__wrap_sl_rt_string_from_words(const uint64_t *words, int64_t count,
                                       uint64_t tail, int64_t used) {
    assert(used >= 0);
    if (active) { ++snapshots; packed += (uint64_t)used; }
    return __real_sl_rt_string_from_words(words, count, tail, used);
}

static void check(const char *name, const char *wire, size_t consumed, size_t input,
                  size_t body, int mode, size_t start, uint64_t expected_snapshots,
                  uint64_t expected_packed) {
    const int64_t strides[] = {INT64_C(10485760), 7, 1};
    uint64_t whole_reads = 0;
    for (size_t s = 0; s < 3; ++s) {
        assert(!live && !blocks && !active);
        SlString *raw = sl_rt_string_new(wire, input);
        uint64_t baseline = live, baseline_blocks = blocks;
        calls = requested = reads = snapshots = packed = 0;
        peak = live;
        active = 1;
        int64_t result = run(raw, strides[s], mode, (int64_t)start);
        active = 0;
        uint64_t extra = peak - baseline;
        printf("%s,%zu,%" PRId64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64
               ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
               name, consumed, strides[s], reads, snapshots, packed, calls, requested, extra);
        fflush(stdout);
        assert((uint64_t)result == ((uint64_t)consumed << 32) + body);
        assert(live == baseline && blocks == baseline_blocks);
        assert(snapshots == expected_snapshots && packed == expected_packed);
        if (!s) whole_reads = reads;
        else assert(reads == whole_reads);
        /* Include construction, transient results, helpers, final clones and drop.
         * Exclude only the caller's unchanged input, allocated before activation.
         * The exact snapshot/read ledger above is stronger than these ceilings. */
        assert(reads <= 32 * consumed + 256);
        assert(calls <= 64 * consumed + 256);
        assert(requested <= 1024 * consumed + 16384);
        assert(extra <= 32 * consumed + 8192);
        sl_rt_string_drop(raw);
        assert(!live && !blocks);
    }
}

int main(void) {
    char wire[32768];
    puts("case,wire,stride,byte_reads,snapshots,snapshot_bytes,allocations,requested_bytes,peak_bytes");
    const size_t sizes[] = {64, 512, 4096};
    for (size_t i = 0; i < 3; ++i) {
        size_t n = sizes[i];
        size_t head = (size_t)sprintf(wire, "GET / HTTP/1.1\r\nX-Pad: ");
        memset(wire + head, 'x', n);
        memcpy(wire + head + n, "\r\n\r\n", 4);
        size_t total = head + n + 4;
        check("head", wire, total, total, 0, 0, 0, 1, total);

        head = (size_t)sprintf(wire, "POST / HTTP/1.1\r\nContent-Length: %zu\r\n\r\n", n);
        for (size_t j = 0; j < n; ++j) wire[head + j] = (char)(j % 256);
        /* Framing joins Content-Length through core:builder, which shares
         * the packed-string ABI with core:bytes snapshots. Count it too. */
        char digits[32];
        size_t decimal = (size_t)sprintf(digits, "%zu", n);
        check("fixed", wire, head + n, head + n, n, 0, 0, 3, head + n + decimal);

        head = (size_t)sprintf(wire, "HTTP/1.1 200 OK\r\n\r\n");
        for (size_t j = 0; j < n; ++j) wire[head + j] = (char)(j % 256);
        check("close", wire, head + n, head + n, n, 1, 0, 2, head + n);
    }
    const size_t chunks[] = {1, 16, 128};
    for (size_t i = 0; i < 3; ++i) {
        size_t n = chunks[i];
        size_t used = (size_t)sprintf(wire, "POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n");
        for (size_t j = 0; j < n; ++j) {
            memcpy(wire + used, "10\r\n", 4); used += 4;
            for (size_t k = 0; k < 16; ++k) wire[used++] = (char)(k * 17);
            memcpy(wire + used, "\r\n", 2); used += 2;
        }
        const char end[] = "0\r\nX-End: yes\r\n\r\n";
        memcpy(wire + used, end, sizeof(end) - 1); used += sizeof(end) - 1;
        /* The shared framing grammar also joins the seven-byte "chunked". */
        check("chunks", wire, used, used, 16 * n, 0, 0, 2 * n + 4, used - 2 * n + 7);
    }
    /* Neither the irrelevant prefix nor a large following pipeline is copied. */
    const char message[] = "GET / HTTP/1.1\r\n\r\n";
    const size_t start = 16, suffix = 1048576, n = sizeof(message) - 1;
    char *pipeline = malloc(start + n + suffix);
    assert(pipeline);
    memset(pipeline, '!', start + n + suffix);
    memcpy(pipeline + start, message, n);
    check("pipeline", pipeline, n, start + n + suffix, 0, 0, start, 1, n);
    free(pipeline);
    return 0;
}
