#!/usr/bin/env bash
echo '::notice::GUARD_BUILD_BEGIN' # dropped when the step's 10-notice cap is already used
# Build and test the optional diagnostic interposer; no guest binary is vendored.
set -euo pipefail
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -o candidate/guard-host.so  || exit $((200+1))
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake.so  || exit $((200+2))
gcc -std=c11 -Wall -Wextra -Werror tests/kms_trace_test.c -ldl -o candidate/kms-trace-test  || exit $((200+3))
candidate/kms-trace-test 2> candidate/kms-trace-test.log  || exit $((200+4))
grep -q 'kms addfb2 rc=0 errno=0 id=7 size=800x600 fourcc=0x34325258 pitch0=3200' candidate/kms-trace-test.log
grep -q 'kms property id=11 name=ACTIVE' candidate/kms-trace-test.log
grep -q 'kms prime_import drm_fd=7 dmabuf_fd=-1 .*handle=17 rc=0 errno=0' candidate/kms-trace-test.log
grep -q 'kms gem_close drm_fd=7 handle=17 rc=0 errno=0' candidate/kms-trace-test.log
grep -q 'kms atomic pre-call flags=0x100 objects=1' candidate/kms-trace-test.log
grep -q 'kms atomic rc=-1 errno=22 flags=0x100 objects=1' candidate/kms-trace-test.log
grep -q 'kms atomic object_id=42 property_id=11 value=1' candidate/kms-trace-test.log
grep -q 'kms atomic payload unreadable' candidate/kms-trace-test.log
gcc -std=c11 -Wall -Wextra -Werror tests/gralloc_master_guard_test.c -ldl -o candidate/guard-test  || exit $((200+5))
# Full deferred-free queue: the guard must evict and finish (a deadlock here
# would hang every preloaded process), bounded by a timeout.
gcc -O2 -std=c11 -Wall -Wextra -Werror tests/gralloc_free_stress_test.c -o candidate/free-stress-test || exit 224
gcc -O2 -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -o candidate/guard-stress.so || exit 224
LD_PRELOAD="$PWD/candidate/guard-stress.so" timeout 120 candidate/free-stress-test 2>/dev/null || exit 225
NEXUS_GUARD_MODE=windowed LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/guard-test windowed  || exit $((200+6))
LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/guard-test dropopen  || exit $((200+7))
gcc -std=c11 -Wall -Wextra -Werror tests/composer_trace_test.c -ldl -o candidate/composer-trace-test  || exit $((200+8))
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/composer-trace-test  || exit $((200+9))
gcc -std=c11 -Wall -Wextra -Werror -DFAKE_NO_DRM -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake-no-drm.so  || exit $((200+10))
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-trace-test  || exit $((200+11))
gcc -std=c11 -Wall -Wextra -Werror tests/composer_fallback_test.c -ldl -o candidate/composer-fallback-test  || exit $((200+12))
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-fallback-test  || exit $((200+13))
ndk_clang=""
for sdk_root in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}" /usr/local/lib/android/sdk; do
  [ -n "$sdk_root" ] || continue
  [ -d "$sdk_root/ndk" ] || continue
  ndk_clang=$(find "$sdk_root/ndk" \( -type f -o -type l \) \
    -name 'x86_64-linux-android*-clang' \
    -path '*/toolchains/llvm/prebuilt/linux-x86_64/bin/*' 2>/dev/null | sort -V | tail -n 1 || true)
  [ -n "$ndk_clang" ] && break
done
test -x "$ndk_clang" || exit 221
echo "::notice::NDK_CLANG=$ndk_clang"
mkdir -p evidence
# Host test for the JIT-keep interposer: executable pages survive munmap and
# madvise, plain pages do not.
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/nexus_jit_keep.c -o candidate/jit-keep-host.so || exit $((200+14))
gcc -std=c11 -Wall -Wextra -Werror tests/nexus_jit_keep_test.c -o candidate/jit-keep-test || exit $((200+15))
LD_PRELOAD="$PWD/candidate/jit-keep-host.so" candidate/jit-keep-test || exit $((200+16))
"$ndk_clang" -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -llog -o candidate/guard-android.so 2> evidence/ndk-clang-error.log || exit 222 || exit 222
"$ndk_clang" -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/nexus_jit_keep.c -llog -o candidate/jit-keep-android.so 2>> evidence/ndk-clang-error.log || exit 223 || exit 223
echo '::notice::GRALLOC_MASTER_GUARD=disposable non-certifying experiment'
