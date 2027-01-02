#!/usr/bin/env bash
# Disposable platform-signed launcher experiment; never release-certifying.
set -euo pipefail
image=$1
launcher_dir=$2
launcher_apk=$3
dexdump=$4
apksigner=$5
keydir="$RUNNER_TEMP/nexus-public-platform-test-key"
mkdir -p "$keydir"
gh api 'repos/LineageOS/android_build/contents/target/product/security/platform.pk8?ref=4fdba55d8946e7ede6d54422770b9bce45590924' --jq .content | base64 -d > "$keydir/platform.pk8"
gh api 'repos/LineageOS/android_build/contents/target/product/security/platform.x509.pem?ref=4fdba55d8946e7ede6d54422770b9bce45590924' --jq .content | base64 -d > "$keydir/platform.x509.pem"
echo "1ad8ef556870edb70f69a9d3c112544c07de5162ba440d84d33f8bb0c5962875  $keydir/platform.pk8" | sha256sum -c -
echo "9837de028f460c35cc8d3fa45f14eecce30f6fbfe4b93d399aef1acb80c20d14  $keydir/platform.x509.pem" | sha256sum -c -
zipalign=$(find "${ANDROID_HOME:?}/build-tools" -type f -name zipalign | sort -V | tail -n 1)
test -x "$zipalign"
python3 -m unittest discover -s tests -p test_launcher_software_bitmap_patch.py
python3 guest-os/tools/patch_launcher_software_bitmap.py --apk candidate/launcher.apk --output candidate/launcher-diagnostic.apk \
  --zipalign "$zipalign" --apksigner "$apksigner" --key "$keydir/platform.pk8" --cert "$keydir/platform.x509.pem" \
  --dexdump "$dexdump" --manifest evidence/launcher-software-diagnostic.json
python3 guest-os/tools/install_diagnostic_launcher.py --image "$image" \
  --apk candidate/launcher-diagnostic.apk --guest "$launcher_dir/$launcher_apk"
echo '::notice::LAUNCHER_SOFTWARE_BITMAP_DIAGNOSTIC=platform-signed disposable experiment; not certifiable'
