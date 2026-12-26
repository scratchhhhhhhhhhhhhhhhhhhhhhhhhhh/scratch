# Phase 3 staging comparison with 601fb8f

Comparison: commit `601fb8f7915dcb81873758c80afec60acf2c5350` to the working tree before the lean-alignment change. Scope: `.github/workflows/android11-drm-vm-disk.yml`, its guest staging tools and the input evidence parser. This is an offline comparison, not a boot result.

## Changes found

- System staging added three DEBUG log properties (InputDispatcher, ViewRootImpl and EventHub) and made three graphics hints unconditional (disable background blur, disable blurs and reduce Skia task splitting). Vendor staging added the same three graphics hints and two log tags, and changed InputDispatcher from VERBOSE to DEBUG. Vendor staging also added the main-keys property already present in system staging.
- The post-boot HOME request was made asynchronous and unconditional, an eight-attempt read-only user-unlock observer was added, and input-log filtering expanded from 150 to 1,000 lines. Earlier blocking unlock and MENU requests, shell wake/HOME injection, and a SIGQUIT-on-timeout path were removed.
- `stage_zygote64.py` was unchanged. `patch_services_jar.py` added an input-hook absence audit, not a bytecode adjustment. The workflow added read-only NetworkStack, APEX-content and extract-property audits. The tombstone inspector added input-event correlation; it does not prove an app consumed an event. The bounded `getevent -lt` capture already existed in the baseline.

## Alignment and intentional differences

The default and optional property dictionaries now match all **87/87** baseline entries (65 default, 13 keyguard and 9 optional lightweight HWUI); the workflow's staging property arguments also match the baseline. Post-baseline DEBUG tags, unconditional blur/Skia flags, the extra vendor main-keys property and eight-attempt observer were removed. Existing successful user-state sampling is reused once for the boot-scoped `RUNNING_UNLOCKED` marker; if that one sample misses the state, the unlock gate remains unverified.

The earlier explicit direction not to issue blocking `am unlock-user`, MENU or shell wake/HOME key events remains in force. Those baseline interventions and the SIGQUIT path were not restored. The asynchronous HOME intent request remains, as previously directed; its return is not evidence of rendering or input delivery. The passive bounded `getevent -lt` capture and correlation parser remain. Read-only offline audits, hook-absence checks and all boot, rendering and delivery gates remain in place. Consequently, this is **not a byte-for-byte restoration** of every baseline init script.

The historical run `49247325894` failed overall: it reported a 125,877-pixel, 7.789% live frame at 625.516 seconds after the capture request, but the launcher/input gate did not complete. That frame is not evidence of a usable Home or a 90–120 second boot.
