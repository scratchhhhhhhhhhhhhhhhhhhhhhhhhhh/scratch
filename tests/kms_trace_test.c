/* Host-only fixtures: tracing must not invoke or change a DRM device. */
#include "../guest-os/tools/gralloc_master_guard.c"
#include <assert.h>
_Static_assert(sizeof(struct trace_atomic) == 56, "atomic UAPI size");
_Static_assert(sizeof(struct trace_fb2) == 104, "framebuffer UAPI size");
_Static_assert(sizeof(struct trace_property) == 64, "property UAPI size");
int main(void) {
    uint32_t objects[] = {42}, counts[] = {2}, props[] = {10, 11};
    uint64_t values[] = {9, 1};
    struct trace_atomic a = {.flags=0x100, .count_objs=1,
        .objs_ptr=(uintptr_t)objects, .count_props_ptr=(uintptr_t)counts,
        .props_ptr=(uintptr_t)props, .prop_values_ptr=(uintptr_t)values};
    struct trace_fb2 f = {.fb_id=7, .width=800, .height=600,
        .format=0x34325258, .handles={4}, .pitches={3200}};
    struct trace_property p = {.prop_id=11, .name="ACTIVE"};
    struct trace_prime prime = {.handle=17, .fd=-1};
    struct trace_gem_close closed = {.handle=17};
    trace_kms(7, 0x2e, (uintptr_t)&prime, 0, 0);
    trace_kms(7, 0x09, (uintptr_t)&closed, 0, 0);
    trace_kms(7, 0xb8, (uintptr_t)&f, 0, 0);
    trace_kms(7, 0xaa, (uintptr_t)&p, 0, 0);
    trace_kms(7, 0xbc, (uintptr_t)&a, INT_MIN, 0);
    trace_kms(7, 0xbc, (uintptr_t)&a, -1, EINVAL);
    trace_kms(7, 0xbc, 1, -1, EFAULT);
    uint32_t copied = 0;
    assert(copy_self(&copied, (uintptr_t)&objects[0], sizeof(copied)) && copied == 42);
    assert(!copy_self(&copied, 1, sizeof(copied)));
    assert(!copy_self(&copied, UINTPTR_MAX, sizeof(copied)));
    for (int i = 0; i < 48; ++i) assert(trace_budget(0xa0));
    assert(!trace_budget(0xa0));
    for (int i = 0; i < 48; ++i) assert(trace_budget(0xbc));
    assert(!trace_budget(0xbc));
    for (int i = 0; i < 48; ++i) assert(trace_budget(0x2e));
    assert(!trace_budget(0x2e));
    assert(trace_budget(0x1e));
    assert(trace_budget(0x1f));
    return 0;
}
