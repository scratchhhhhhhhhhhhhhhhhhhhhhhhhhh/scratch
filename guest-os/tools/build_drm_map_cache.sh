#!/usr/bin/env bash
# Build and test the persistent DRM-mapping shim; no guest binary is vendored.
# The guest library itself is compiled in CI with the Android NDK x86_64 clang.
set -euo pipefail
mkdir -p candidate
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/drm_map_cache.c -o candidate/drm-map-cache-host.so
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/drm_map_cache_minimal.c -o candidate/drm-map-cache-minimal-host.so
gcc -std=c11 -Wall -Wextra -Werror tests/drm_map_cache_test.c -o candidate/drm-map-cache-test -lpthread
fake=$(mktemp -d /tmp/nexus-fake-dri.XXXXXX)
direct=$(mktemp /tmp/nexus-mapcache-direct.XXXXXX)
rm -f "$direct" /tmp/nexus-mapcache-plain.bin
# The direct log override must be set before the shim's constructor runs.
NEXUS_MAPCACHE_FAKE_DRI="$fake" NEXUS_MAPCACHE_DIRECT_LOG="$direct" LD_PRELOAD="$PWD/candidate/drm-map-cache-host.so" candidate/drm-map-cache-test
grep -q 'loaded pid=' "$direct"
grep -q 'keep offset=' "$direct"
rm -rf "$fake" "$direct"
rm -f /tmp/nexus-mapcache-plain.bin
# The minimal discriminator library must prove its constructor under preload.
minlog=$(mktemp /tmp/nexus-minimal.XXXXXX)
rm -f "$minlog"
NEXUS_MINIMAL_LOG_PATH="$minlog" LD_PRELOAD="$PWD/candidate/drm-map-cache-minimal-host.so" /bin/true
grep -q 'NEXUS_MINIMAL CTOR-RAN' "$minlog"
rm -f "$minlog"
echo '::notice::DRM_MAP_CACHE=disposable persistent-mapping experiment, not certification'
