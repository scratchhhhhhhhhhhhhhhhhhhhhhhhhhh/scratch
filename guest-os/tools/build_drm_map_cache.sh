#!/usr/bin/env bash
# Build and test the persistent DRM-mapping shim; no guest binary is vendored.
# The guest library itself is compiled in CI with the Android NDK x86_64 clang.
set -euo pipefail
mkdir -p candidate
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/drm_map_cache.c -o candidate/drm-map-cache-host.so
gcc -std=c11 -Wall -Wextra -Werror tests/drm_map_cache_test.c -o candidate/drm-map-cache-test -lpthread
fake=$(mktemp -d /tmp/nexus-fake-dri.XXXXXX)
NEXUS_MAPCACHE_FAKE_DRI="$fake" LD_PRELOAD="$PWD/candidate/drm-map-cache-host.so" candidate/drm-map-cache-test
rm -rf "$fake"
rm -f /tmp/nexus-mapcache-plain.bin
echo '::notice::DRM_MAP_CACHE=disposable persistent-mapping experiment, not certification'
