#!/system/bin/sh
# Disposable exploration only: Android shell injection is not hardware input.
# Dedicated recovered log; command results are not proof of drawing.
LOG=/data/nexus-settings-probe.log
boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
i=0
while [ "$i" -lt 300 ] && [ "$(getprop sys.boot_completed)" != 1 ]; do
    sleep 5
    i=$((i + 1))
done
if [ "$(getprop sys.boot_completed)" != 1 ]; then
    echo "NEXUS_SETTINGS_PROBE_NO_BOOT boot_id=$boot_id" >> "$LOG"
    exit 0
fi
sleep 10
{
    echo "NEXUS_SETTINGS_PROBE_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime)"
    echo 'NEXUS_SETTINGS_BEFORE'
    timeout 15 dumpsys activity activities 2>&1 | grep -iE 'resumed|topResumed|launcher|settings|mCurrentFocus' | head -40
    timeout 15 dumpsys window windows 2>&1 | grep -iE 'mCurrentFocus|mFocusedApp|mDreamingLockscreen|mShowingLockscreen' | head -20
    echo 'NEXUS_SETTINGS_START_REQUEST'
    timeout 20 am start --user 0 -a android.settings.SETTINGS 2>&1
    echo "NEXUS_SETTINGS_START_RC=$?"
    sleep 12
    echo 'NEXUS_SETTINGS_AFTER_START'
    timeout 15 dumpsys activity activities 2>&1 | grep -iE 'resumed|topResumed|launcher|settings' | head -40
    timeout 15 dumpsys window windows 2>&1 | grep -iE 'mCurrentFocus|mFocusedApp|mDreamingLockscreen|mShowingLockscreen' | head -20
    echo 'NEXUS_SETTINGS_SHELL_TAP_REQUEST x=512 y=384 not_physical_input'
    timeout 15 input tap 512 384 2>&1
    echo "NEXUS_SETTINGS_SHELL_TAP_RC=$?"
    sleep 8
    echo 'NEXUS_SETTINGS_AFTER_SHELL_TAP'
    timeout 15 dumpsys activity activities 2>&1 | grep -iE 'resumed|topResumed|launcher|settings' | head -40
    timeout 15 dumpsys window windows 2>&1 | grep -iE 'mCurrentFocus|mFocusedApp|mDreamingLockscreen|mShowingLockscreen' | head -20
    timeout 15 logcat -b crash -d -t 200 2>&1 | grep -iE 'launcher|settings|FATAL EXCEPTION|Fatal signal|surfaceflinger' | tail -40
    echo "NEXUS_SETTINGS_PROBE_END uptime=$(cut -d' ' -f1 /proc/uptime)"
} >> "$LOG" 2>&1
