#!/usr/bin/env bash
# Build and test the optional diagnostic interposer; no guest binary is vendored.
set -euo pipefail
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -o candidate/guard-host.so
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake.so
gcc -std=c11 -Wall -Wextra -Werror tests/gralloc_master_guard_test.c -ldl -o candidate/guard-test
LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/guard-test
gcc -std=c11 -Wall -Wextra -Werror tests/composer_trace_test.c -ldl -o candidate/composer-trace-test
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/composer-trace-test
gcc -std=c11 -Wall -Wextra -Werror -DFAKE_NO_DRM -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake-no-drm.so
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-trace-test
gcc -std=c11 -Wall -Wextra -Werror tests/composer_fallback_test.c -ldl -o candidate/composer-fallback-test
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-fallback-test
ndk_clang=$(find "${ANDROID_HOME:?}/ndk" -type f -path '*/toolchains/llvm/prebuilt/linux-x86_64/bin/x86_64-linux-android30-clang' | sort -V | tail -n 1)
test -x "$ndk_clang" || { echo '::error::Android NDK x86_64 clang not found'; exit 1; }
"$ndk_clang" -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -llog -o candidate/guard-android.so
echo '::notice::GRALLOC_MASTER_GUARD=disposable non-certifying experiment'
