#!/system/bin/sh
# Disposable diagnostic only. Reads procfs; no tracing, signals or mutations to
# SurfaceFlinger. Sampling is incomplete and can perturb scheduling.
LOG=/data/nexus-sf-map-history.log
BOOT=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
printf 'NEXUS_MAP_HISTORY boot_id=%s interval_seconds=4 max_samples=400 max_bytes=3000000\n' "$BOOT" > "$LOG" || exit 1
for i in $(seq 1 400); do
    size=$(wc -c < "$LOG" 2>/dev/null)
    [ "${size:-3000000}" -lt 3000000 ] || { echo NEXUS_MAP_LIMIT >> "$LOG"; break; }
    for pid in $(pidof surfaceflinger 2>/dev/null); do
        case "$pid" in *[!0-9]*|'') continue;; esac
        printf 'NEXUS_MAP_SAMPLE index=%s uptime=%s pid=%s\n' "$i" "$(cut -d' ' -f1 /proc/uptime)" "$pid" >> "$LOG"
        # Retain all named DRM and libc allocation maps plus executable anon
        # mappings. Other mappings and changes between samples remain unknown.
        grep -E '/dev/dri/|\[anon:libc_malloc\]|^[0-9a-f]+-[0-9a-f]+ [r-][w-]x' "/proc/$pid/maps" >> "$LOG" 2>&1
        echo NEXUS_MAP_SAMPLE_END >> "$LOG"
    done
    sleep 4
done
printf 'NEXUS_MAP_HISTORY_END uptime=%s\n' "$(cut -d' ' -f1 /proc/uptime)" >> "$LOG"
