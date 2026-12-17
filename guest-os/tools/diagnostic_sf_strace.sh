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
# Capture stack and fd paths only when this exact guest strace advertises the
# options. Stack unwinding is intrusive and may alter the failure's timing.
help=$(/system/bin/strace --help 2>&1)
printf 'NEXUS_SF_STRACE_HELP_BEGIN\n%s\nNEXUS_SF_STRACE_HELP_END\n' "$help" >> "$LOG"
set --
if echo "$help" | grep -Eq -- '(^|[[:space:],])-k([[:space:],]|$)'; then set -- "$@" -k; echo NEXUS_SF_STRACE_STACK_ENABLED >> "$LOG"; else echo NEXUS_SF_STRACE_STACK_UNAVAILABLE >> "$LOG"; fi
if echo "$help" | grep -Eq -- '(^|[[:space:],])-yy([[:space:],]|$)'; then set -- "$@" -yy; echo NEXUS_SF_STRACE_FD_PATH_ENABLED >> "$LOG";
elif echo "$help" | grep -Eq -- '(^|[[:space:],])-y([[:space:],]|$)'; then set -- "$@" -y; echo NEXUS_SF_STRACE_FD_PATH_BASIC >> "$LOG";
else echo NEXUS_SF_STRACE_FD_PATH_UNAVAILABLE >> "$LOG"; fi
# Independent read-only fd snapshots, to help identify trace descriptors if
# -y is unavailable. Sampling cannot establish fd identity between samples.
(
  fdlog=/data/nexus-sf-fd-history.log
  printf 'NEXUS_SF_FD_HISTORY boot_id=%s pid=%s\n' "$boot" "$pid" > "$fdlog"
  for sample in $(seq 1 100); do
    [ -d "/proc/$pid/fd" ] || break
    size=$(wc -c < "$fdlog" 2>/dev/null)
    [ "${size:-2000000}" -lt 2000000 ] || { echo NEXUS_SF_FD_LIMIT >> "$fdlog"; break; }
    printf 'NEXUS_SF_FD_SAMPLE index=%s uptime=%s\n' "$sample" "$(cut -d' ' -f1 /proc/uptime)" >> "$fdlog"
    ls -l "/proc/$pid/fd" >> "$fdlog" 2>&1
    sleep 4
  done
  echo NEXUS_SF_FD_END >> "$fdlog"
) &
timeout 1400 /system/bin/strace -f -ttt "$@" -e trace=mmap,munmap,mremap -p "$pid" 2>&1 | head -c 4000000 >> "$LOG"
printf '\nNEXUS_SF_STRACE_PIPE_END uptime=%s\n' "$(cut -d' ' -f1 /proc/uptime)" >> "$LOG"
