#!/usr/bin/env bash
echo '::notice::GUARD_BUILD_BEGIN'
# Build and test the optional diagnostic interposer; no guest binary is vendored.
set -euo pipefail
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -o candidate/guard-host.so || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line4 rc=$rc"; exit 1; }
gcc -std=c11 -Wall -Wextra -Werror -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake.so || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line5 rc=$rc"; exit 1; }
gcc -std=c11 -Wall -Wextra -Werror tests/kms_trace_test.c -ldl -o candidate/kms-trace-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line6 rc=$rc"; exit 1; }
candidate/kms-trace-test 2> candidate/kms-trace-test.log || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line7 rc=$rc"; exit 1; }
grep -q 'kms addfb2 rc=0 errno=0 id=7 size=800x600 fourcc=0x34325258 pitch0=3200' candidate/kms-trace-test.log
grep -q 'kms property id=11 name=ACTIVE' candidate/kms-trace-test.log
grep -q 'kms prime_import drm_fd=7 dmabuf_fd=-1 .*handle=17 rc=0 errno=0' candidate/kms-trace-test.log
grep -q 'kms gem_close drm_fd=7 handle=17 rc=0 errno=0' candidate/kms-trace-test.log
grep -q 'kms atomic pre-call flags=0x100 objects=1' candidate/kms-trace-test.log
grep -q 'kms atomic rc=-1 errno=22 flags=0x100 objects=1' candidate/kms-trace-test.log
grep -q 'kms atomic object_id=42 property_id=11 value=1' candidate/kms-trace-test.log
grep -q 'kms atomic payload unreadable' candidate/kms-trace-test.log
gcc -std=c11 -Wall -Wextra -Werror tests/gralloc_master_guard_test.c -ldl -o candidate/guard-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line16 rc=$rc"; exit 1; }
NEXUS_GUARD_MODE=windowed LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/guard-test windowed || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line17 rc=$rc"; exit 1; }
LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/guard-test dropopen || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line18 rc=$rc"; exit 1; }
gcc -std=c11 -Wall -Wextra -Werror tests/composer_trace_test.c -ldl -o candidate/composer-trace-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line19 rc=$rc"; exit 1; }
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake.so" candidate/composer-trace-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line20 rc=$rc"; exit 1; }
gcc -std=c11 -Wall -Wextra -Werror -DFAKE_NO_DRM -fPIC -shared tests/gralloc_guard_fake.c -o candidate/guard-fake-no-drm.so || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line21 rc=$rc"; exit 1; }
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-trace-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line22 rc=$rc"; exit 1; }
gcc -std=c11 -Wall -Wextra -Werror tests/composer_fallback_test.c -ldl -o candidate/composer-fallback-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line23 rc=$rc"; exit 1; }
NEXUS_DRM_TRACE_ONLY=1 LD_PRELOAD="$PWD/candidate/guard-host.so:$PWD/candidate/guard-fake-no-drm.so" candidate/composer-fallback-test || { rc=$?; echo "::error::GUARD_BUILD_FAILED_AT=line24 rc=$rc"; exit 1; }
ndk_clang=""
for sdk_root in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}" /usr/local/lib/android/sdk; do
  [ -n "$sdk_root" ] || continue
  [ -d "$sdk_root/ndk" ] || continue
  ndk_clang=$(find "$sdk_root/ndk" \( -type f -o -type l \) \
    -name 'x86_64-linux-android*-clang' \
    -path '*/toolchains/llvm/prebuilt/linux-x86_64/bin/*' 2>/dev/null | sort -V | tail -n 1 || true)
  [ -n "$ndk_clang" ] && break
done
test -x "$ndk_clang" || { echo '::error::Android NDK x86_64 clang not found in ANDROID_HOME, ANDROID_SDK_ROOT or /usr/local/lib/android/sdk'; exit 1; }
echo "::notice::NDK_CLANG=$ndk_clang"
"$ndk_clang" -std=c11 -Wall -Wextra -Werror -fPIC -shared guest-os/tools/gralloc_master_guard.c -ldl -llog -o candidate/guard-android.so
echo '::notice::GRALLOC_MASTER_GUARD=disposable non-certifying experiment'
