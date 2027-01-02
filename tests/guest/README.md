# Native input exact-event reader (work in progress)

`native_input_exact.c` is a 64-bit Linux evdev reader for the planned live
player checkpoint. Compile with a Linux C compiler, for example
`cc -std=c11 -D_GNU_SOURCE -static -O2 -Wall -Wextra -Werror native_input_exact.c -o native-input-exact`.
It verifies the supplied evdev node's name and bus/vendor/product/version IDs
before announcing the open, then prints each actual type/code/value record and
checks the exact order, including SYN_REPORTs, key and button releases, and a
short period with no additional guest events. It intentionally fails on a wrong
device, unexpected records, short reads or EOF. The test driver must send the
sequence only after the open marker and trigger a real focus loss with A and left
mouse held; the reader expects their releases in that order.

`python3 tests/test_native_input_exact_reader.py` compiles the reader and tests
its comparator with a local pipe. **Those are host-only tests**: they do not
start a guest, player or virtio device. The test-only stream bypass is compiled
only with `NEXUS_INPUT_STREAM_TEST`, which must never be used in a guest build.
The separate `native_input_init.c` wrapper mounts devtmpfs, finds the matching
device, and invokes the reader as PID 1. Build it statically with the same
compiler flags and use `tests/native_live_input_initramfs.py` to package it;
`tests/test_native_live_input_initramfs.py` checks the archive on the host.
Neither fixture is connected to CI or has been booted in a guest yet, and
neither tests touch, production wakeup, or host idle polling rate. It cannot establish the Phase 1 milestone. A future harness
must mount devtmpfs, select the right input node, drive actual window messages,
verify focus loss and touch, preserve serial and event diagnostics on failure,
and measure host idle activity. It must retain existing checkpoints and pass
three consecutive native CI runs on the same commit.
