#define _POSIX_C_SOURCE 199309L
/* Regression check for the deferred-free guard: a full queue must evict and
 * keep making progress. The guard once self-deadlocked on this path, and once
 * spent 7x the time in eviction; run it under LD_PRELOAD with a timeout. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* Mimics preloading: many large allocations freed faster than the guard's
 * 30 s hold, so the deferred queue stays full. */
int main(void) {
    enum { N = 60000, Q = 2048 };
    void **ring = calloc(Q, sizeof(void *));
    struct timespec a, b;
    if (!ring) return 1;
    clock_gettime(CLOCK_MONOTONIC, &a);
    for (long i = 0; i < N; i++) {
        size_t sz = 8192 + (size_t)((i * 37) % 65536);
        void *p = malloc(sz);
        if (!p) return 1;
        memset(p, 1, 64);
        size_t slot = (size_t)(i % Q);
        if (ring[slot]) free(ring[slot]);
        ring[slot] = p;
    }
    clock_gettime(CLOCK_MONOTONIC, &b);
    printf("%.3f s\n", (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) / 1e9);
    return 0;
}
