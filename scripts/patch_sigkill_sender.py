"""Name the sender of every SIGKILL in the v6.6 guest kernel.

Zygote died with signal 9 in boot runs where system_server never started, so
init's log names no killer. Every SIGKILL passes through
__send_signal_locked(); this patch prints one line per SIGKILL with the target
and the sender (comm and pid) and what kind of send it was: the kernel-private
SEND_SIG_PRIV path (OOM killer and similar), an unqueued kernel send, or a
userspace kill(2)/tgkill with si_code. A stack trace follows any SIGKILL aimed
at a zygote-named task, so the caller chain is visible on the serial line.

Printing only; signal delivery is unchanged. Printk level KERN_EMERG so the
line reaches the serial console regardless of loglevel.
"""
import sys

path = 'kernel/signal.c'
src = open(path).read()

ANCHOR = (
    "\tlockdep_assert_held(&t->sighand->siglock);\n"
    "\n"
    "\tresult = TRACE_SIGNAL_IGNORED;\n"
)

PATCH = (
    "\tlockdep_assert_held(&t->sighand->siglock);\n"
    "\n"
    "\tif (sig == SIGKILL) {\n"
    "\t\t/* NEXUS_SIGKILL_SENDER: who sent this SIGKILL, and how. */\n"
    "\t\tconst char *kind = (unsigned long)info <= (unsigned long)SEND_SIG_PRIV\n"
    "\t\t\t? (info == SEND_SIG_PRIV ? \"kernel-priv\" : \"noinfo\")\n"
    "\t\t\t: \"siginfo\";\n"
    "\t\tint si_code = ((unsigned long)info > (unsigned long)SEND_SIG_PRIV) ? info->si_code : 0;\n"
    "\t\tprintk(KERN_EMERG \"NEXUS_SIGKILL_SENDER target=%s/%d sender=%s/%d kind=%s si_code=%d type=%d\\n\",\n"
    "\t\t       t->comm, task_pid_nr(t), current->comm, task_pid_nr(current), kind, si_code, (int)type);\n"
    "\t\tif (!strncmp(t->group_leader->comm, \"zygote\", 6) ||\n"
    "\t\t    !strcmp(t->group_leader->comm, \"main\"))\n"
    "\t\t\tdump_stack();\n"
    "\t}\n"
    "\n"
    "\tresult = TRACE_SIGNAL_IGNORED;\n"
)

if src.count(ANCHOR) != 1:
    print('NEXUS_SIGKILL_PATCH: anchor count %d, expected 1' % src.count(ANCHOR), file=sys.stderr)
    sys.exit(1)
if 'NEXUS_SIGKILL_SENDER' in src:
    print('NEXUS_SIGKILL_PATCH: already applied', file=sys.stderr)
    sys.exit(1)

src = src.replace(ANCHOR, PATCH, 1)
open(path, 'w').write(src)
print('NEXUS_SIGKILL_PATCH: applied to ' + path)
