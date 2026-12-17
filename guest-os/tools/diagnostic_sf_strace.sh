#!/system/bin/sh
# Disposable only: ptrace changes scheduling and can interfere with debuggerd.
# This traces mapping syscalls of the first SurfaceFlinger process; it is not
# a fix, not certification, and misses allocations before attachment.
LOG=/data/nexus-sf-strace.log
boot=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
printf 'NEXUS_SF_STRACE_BEGIN boot_id=%s max_bytes=4000000 max_seconds=1400\n' "$boot" > "$LOG" || exit 1
if [ ! -x /system/bin/strace ]; then echo NEXUS_SF_STRACE_UNAVAILABLE >> "$LOG"; exit 0; fi
pid=''
for i in $(seq 1 180); do
    pid=$(pidof surfaceflinger 2>/dev/null | cut -d' ' -f1)
    case "$pid" in *[!0-9]*|'') pid='';; *) break;; esac
    sleep 2
done
if [ -z "$pid" ]; then echo NEXUS_SF_STRACE_NO_PID >> "$LOG"; exit 0; fi
printf 'NEXUS_SF_STRACE_ATTACH pid=%s uptime=%s\n' "$pid" "$(cut -d' ' -f1 /proc/uptime)" >> "$LOG"
# The output pipe caps storage; if the cap is reached, SIGPIPE ends strace and
# it detaches. timeout is a second independent bound. The observed pid may die.
timeout 1400 /system/bin/strace -f -ttt -e trace=mmap,munmap,mremap -p "$pid" 2>&1 | head -c 4000000 >> "$LOG"
printf '\nNEXUS_SF_STRACE_PIPE_END uptime=%s\n' "$(cut -d' ' -f1 /proc/uptime)" >> "$LOG"
