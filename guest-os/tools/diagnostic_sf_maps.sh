#!/system/bin/sh
# Disposable diagnostic only. Reads procfs; no tracing, signals or mutations to
# SurfaceFlinger. Sampling is incomplete and can perturb scheduling.
LOG=/data/nexus-sf-map-history.log
BOOT=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
printf 'NEXUS_MAP_HISTORY boot_id=%s interval_seconds=8 max_samples=200 max_bytes=12000000\n' "$BOOT" > "$LOG" || exit 1
for i in $(seq 1 200); do
    size=$(wc -c < "$LOG" 2>/dev/null)
    [ "${size:-12000000}" -lt 12000000 ] || { echo NEXUS_MAP_LIMIT >> "$LOG"; break; }
    for pid in $(pidof surfaceflinger 2>/dev/null); do
        case "$pid" in *[!0-9]*|'') continue;; esac
        printf 'NEXUS_MAP_SAMPLE index=%s uptime=%s pid=%s\n' "$i" "$(cut -d' ' -f1 /proc/uptime)" "$pid" >> "$LOG"
        # Complete procfs maps per sample, not just selected names. They remain
        # periodic snapshots and do not track events between samples.
        cat "/proc/$pid/maps" >> "$LOG" 2>&1
        echo NEXUS_MAP_SAMPLE_END >> "$LOG"
    done
    sleep 8
done
printf 'NEXUS_MAP_HISTORY_END uptime=%s\n' "$(cut -d' ' -f1 /proc/uptime)" >> "$LOG"
