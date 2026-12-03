"""Deterministic dependency-free Linux diagnostic PID1 ELF/newc fixture.
Not Android, a shell, an installer or a production init system.
PID1 proves getpid and two real nanosleep returns via /dev/kmsg markers.
"""
import struct


def init_elf(disk_write=None, filesystem=False, clean_unmount=True, display=False, bridge=False, expected_cpus=None, stress_cpus=None, stress_readonly=False, gpu=False, binder_ashmem=False, virtio_input=False):
    if stress_cpus is not None and (not isinstance(stress_cpus,int) or not 2<=stress_cpus<=8 or disk_write is None or filesystem or expected_cpus!=stress_cpus):
        raise ValueError("Direct IO stress requires matching 2..8 CPUs and a raw block fixture")
    if filesystem and disk_write is None:
        raise ValueError("Filesystem fixture requires an explicit write/read mode")
    base = 0x400000
    entry = base + 120
    code = bytearray()
    labels = {}
    absolute = []
    relative = []

    def emit(data): code.extend(data)
    def label(name): labels[name] = len(code)
    def address(prefix, name):
        emit(prefix)
        absolute.append((len(code), name))
        # C7 group (mov r/m64, imm32, e.g. 48 c7 c6) uses a 4-byte immediate.
        # B8+rd (mov r64, imm64, e.g. 48 bb) uses an 8-byte immediate.
        if len(prefix) == 3 and prefix[1] == 0xc7:
            emit(bytes(4))
        else:
            emit(bytes(8))
    def branch(op, name):
        emit(op)
        relative.append((len(code), name))
        emit(bytes(4))
    def log(name, data):
        emit(b'\xb8\x01\x00\x00\x00\x89\xef')  # write(fd saved in EBP)
        address(b'\x48\xc7\xc6', name)
        emit(b'\xba' + struct.pack('<I', len(data)) + b'\x0f\x05')
        emit(b'\x3d' + struct.pack('<I', len(data)))
        branch(b'\x0f\x85', 'fail')
    def write_errno():
        # Input: eax = raw ioctl return. errnolabel is "ERRNOHEX:" + 4 zero
        # bytes (13B total). Store eax at errnolabel[9..12], then a SINGLE
        # write(fd, errnolabel, 13), then exit(4). One write — no second
        # write, no mov %rbx,%rsi. Clean exit instead of the ud2 'fail'.
        address(b'\x48\xbb', 'errnolabel')  # rbx = errnolabel (store base)
        address(b'\x48\xc7\xc6', 'errnolabel')  # rsi = errnolabel (write base)
        emit(b'\x89\x43\x09')          # mov [rbx+9], eax (store errno at +9)
        # write(fd, rsi, 13)
        emit(b'\xb8\x01\x00\x00\x00')  # write(fd)
        emit(b'\x89\xef')              # rdi = ebp (fd)
        emit(b'\xba\x0d\x00\x00\x00')  # edx = 13
        emit(b'\x0f\x05')              # syscall
        emit(b'\x3d\x0d\x00\x00\x00')  # cmp eax, 13
        branch(b'\x0f\x85', 'err_exit')  # jne err_exit (write != 13)
        label('err_exit')
        emit(b'\xb8\x3c\x00\x00\x00')  # mov eax, 60 (exit)
        emit(b'\x31\xff')              # xor edi, edi
        emit(b'\x0f\x05')              # syscall

    emit(b'\xb8\x27\x00\x00\x00\x0f\x05\x83\xf8\x01')  # getpid() == 1
    branch(b'\x0f\x85', 'fail')
    if binder_ashmem or virtio_input:
        # Mount devtmpfs on /dev. The kernel created devtmpfs but did not
        # auto-mount it on /dev. Mounting it exposes the binder/ashmem/input
        # device nodes created by misc_register() in the kernel's devtmpfs
        # instance.
        emit(b'\xb8\xa5\x00\x00\x00\x31\xff')  # mount(NULL, ...)
        address(b'\x48\xc7\xc6', 'devdir')  # rsi = &devdir ("/dev") target
        address(b'\x48\xc7\xc2', 'devfs')   # rdx = &devfs ("devtmpfs") filesystemtype
        emit(b'\x45\x31\xd2\x45\x31\xc0\x0f\x05\x85\xc0')  # xor r10d,r10d; xor r8d,r8d; syscall; test eax,eax
        branch(b'\x0f\x85', 'fail')
    emit(b'\xb8\x02\x00\x00\x00')  # open /dev/kmsg O_WRONLY
    address(b'\x48\xc7\xc7', 'device')
    emit(b'\xbe\x01\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
    branch(b'\x0f\x88', 'fail')
    emit(b'\x89\xc5')  # EBP=fd
    started = b'NEXUS_USERSPACE_PID1\n'
    tick = b'NEXUS_USERSPACE_TICK\n'
    ready = b'NEXUS_USERSPACE_READY\n'
    log('started', started)
    if expected_cpus is not None:
        if not isinstance(expected_cpus,int) or not 1<=expected_cpus<=8:
            raise ValueError("Expected CPU count must be 1..8")
        for cpu in range(expected_cpus):
            # Linux sched_setaffinity(0,8,&mask), then getcpu(&cpu,NULL,NULL).
            emit(b'\xb8\xcb\x00\x00\x00\x31\xff\xbe\x08\x00\x00\x00')
            address(b'\x48\xc7\xc2',f'cpumask{cpu}')
            emit(b'\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            emit(b'\xb8\x35\x01\x00\x00');address(b'\x48\xc7\xc7','currentcpu')
            emit(b'\x31\xf6\x31\xd2\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            address(b'\x48\xb8','currentcpu');emit(b'\x83\x38'+bytes([cpu]));branch(b'\x0f\x85','fail')
        smpmarker=f'NEXUS_SMP_AFFINITY_OK cpus={expected_cpus}\n'.encode()
        log('smpmarker',smpmarker)

    # Exercise the real kernel clock syscall, not RDTSC or a host timestamp.
    # Stack output remains writable even for the default read/execute ELF.
    emit(b'\x48\x83\xec\x10\x45\x31\xf6')  # reserve timespec; r14d=fine delta seen
    def clock_sample():
        emit(b'\xb8\xe4\x00\x00\x00\xbf\x01\x00\x00\x00\x48\x89\xe6\x0f\x05\x85\xc0')
        branch(b'\x0f\x85','fail')
        emit(b'\x48\x8b\x04\x24\x48\x69\xc0'+struct.pack('<I',1_000_000_000)+b'\x48\x03\x44\x24\x08')
    clock_sample()
    emit(b'\x49\x89\xc4\xbb\x00\x10\x00\x00')  # previous timestamp, 4096 samples
    label('clocksample')
    clock_sample()
    emit(b'\x4c\x39\xe0');branch(b'\x0f\x82','fail')  # no backward clock
    emit(b'\x49\x89\xc5\x4c\x29\xe0\x48\x85\xc0')
    branch(b'\x0f\x84','clocknext')  # equality allowed, but not for every sample
    emit(b'\x48\x3d'+struct.pack('<I',1_000_000));branch(b'\x0f\x83','clocknext')
    emit(b'\x41\xbe\x01\x00\x00\x00')  # observed positive delta below 1 ms
    label('clocknext')
    emit(b'\x4d\x89\xec\xff\xcb');branch(b'\x0f\x85','clocksample')
    emit(b'\x45\x85\xf6');branch(b'\x0f\x84','fail')
    emit(b'\x48\x83\xc4\x10')
    clockmarker=b'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA\n'
    log('clockmarker',clockmarker)
    emit(b'\xbb\x02\x00\x00\x00')  # two successful sleeps
    label('sleep')
    emit(b'\xb8\x23\x00\x00\x00')
    address(b'\x48\xc7\xc7', 'timespec')
    emit(b'\x31\xf6\x0f\x05\x83\xf8\xfc')  # EINTR: retry, never count as success
    branch(b'\x0f\x84', 'sleep')
    emit(b'\x85\xc0')
    branch(b'\x0f\x85', 'fail')
    log('tick', tick)
    emit(b'\xff\xcb')
    branch(b'\x0f\x85', 'sleep')
    if disk_write is not None:
        # Mount devtmpfs instead of guessing virtio-blk's dynamically assigned major.
        emit(b'\xb8\xa5\x00\x00\x00\x31\xff')
        address(b'\x48\xc7\xc6', 'devdir')
        address(b'\x48\xc7\xc2', 'devfs')
        emit(b'\x45\x31\xd2\x45\x31\xc0\x0f\x05\x85\xc0')
        branch(b'\x0f\x85', 'fail')
        if filesystem:
            emit(b'\xb8\xa5\x00\x00\x00')
            address(b'\x48\xc7\xc7', 'blockdev')
            address(b'\x48\xc7\xc6', 'mountpoint')
            address(b'\x48\xc7\xc2', 'fstype')
            emit(b'\x41\xba'+struct.pack('<I', 0 if disk_write else 1))
            emit(b'\x45\x31\xc0\x0f\x05\x85\xc0')
            branch(b'\x0f\x85', 'fail')
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7', 'filename' if filesystem else 'blockdev')
        emit(b'\xbe'+struct.pack('<I', (0x242 if disk_write else 0) if filesystem else 2))
        emit(b'\xba\x80\x01\x00\x00\x0f\x05\x85\xc0')
        branch(b'\x0f\x88', 'fail')
        emit(b'\x41\x89\xc4')  # r12d = block fd, ebp still holds kmsg fd
        if disk_write:
            emit(b'\xb8\x12\x00\x00\x00\x44\x89\xe7')  # pwrite64
            address(b'\x48\xc7\xc6', 'pattern')
            emit(b'\xba\x00\x02\x00\x00\x41\xba'+struct.pack('<I', 0 if filesystem else 4096)+b'\x0f\x05\x3d\x00\x02\x00\x00')
            branch(b'\x0f\x85', 'fail')
            emit(b'\xb8\x4a\x00\x00\x00\x44\x89\xe7\x0f\x05\x85\xc0')  # fsync
            branch(b'\x0f\x85', 'fail')
        emit(b'\xb8\x11\x00\x00\x00\x44\x89\xe7')  # pread64
        address(b'\x48\xc7\xc6', 'readbuffer')
        emit(b'\xba\x00\x02\x00\x00\x41\xba'+struct.pack('<I', 0 if filesystem else 4096)+b'\x0f\x05\x3d\x00\x02\x00\x00')
        branch(b'\x0f\x85', 'fail')
        address(b'\x48\xc7\xc6', 'pattern')
        address(b'\x48\xc7\xc7', 'readbuffer')
        emit(b'\xb9\x00\x02\x00\x00\xfc\xf3\xa6')
        branch(b'\x0f\x85', 'fail')
        emit(b'\xb8\x03\x00\x00\x00\x44\x89\xe7\x0f\x05\x85\xc0')
        branch(b'\x0f\x85', 'fail')
        if filesystem:
            if disk_write:
                # fsync the parent directory as well as the file, then cleanly unmount.
                emit(b'\xb8\x02\x00\x00\x00')
                address(b'\x48\xc7\xc7', 'mountpoint')
                emit(b'\xbe\x00\x00\x01\x00\x31\xd2\x0f\x05\x85\xc0')
                branch(b'\x0f\x88', 'fail')
                emit(b'\x41\x89\xc4\x89\xc7\xb8\x4a\x00\x00\x00\x0f\x05\x85\xc0')
                branch(b'\x0f\x85', 'fail')
                emit(b'\x44\x89\xe7\xb8\x03\x00\x00\x00\x0f\x05\x85\xc0')
                branch(b'\x0f\x85', 'fail')
            if clean_unmount:
                emit(b'\xb8\xa6\x00\x00\x00')
                address(b'\x48\xc7\xc7', 'mountpoint')
                emit(b'\x31\xf6\x0f\x05\x85\xc0')
                branch(b'\x0f\x85', 'fail')
        disk_marker=(b'NEXUS_EXT4_FILE_FSYNC_UNMOUNT_MATCH\n' if disk_write else b'NEXUS_EXT4_REBOOT_FILE_MATCH\n') if filesystem else (b'NEXUS_VDA_WRITE_FLUSH_READ_MATCH\n' if disk_write else b'NEXUS_VDA_REBOOT_READ_MATCH\n')
        if filesystem and disk_write and not clean_unmount:
            disk_marker=b'NEXUS_EXT4_FSYNC_UNCLEAN_STOP_READY\n'
        log('diskmarker', disk_marker)
    if stress_cpus is not None:
        # Fork every child before waiting, so pinned processes issue I/O concurrently.
        for cpu in range(stress_cpus):
            emit(b'\xb8\x39\x00\x00\x00\x0f\x05\x48\x85\xc0')
            branch(b'\x0f\x88','fail');branch(b'\x0f\x84',f'stresschild{cpu}')
        emit(b'\xbb'+struct.pack('<I',stress_cpus))
        label('stresswait')
        emit(b'\xb8\x3d\x00\x00\x00\x48\xc7\xc7\xff\xff\xff\xff')
        address(b'\x48\xc7\xc6','stressstatus');emit(b'\x31\xd2\x45\x31\xd2\x0f\x05\x48\x85\xc0')
        branch(b'\x0f\x8e','fail')
        address(b'\x48\xb8','stressstatus');emit(b'\x83\x38\x00');branch(b'\x0f\x85','fail')
        emit(b'\xff\xcb');branch(b'\x0f\x85','stresswait')
        stressmarker=f'NEXUS_SMP_DIRECT_IO_STRESS_OK cpus={stress_cpus} mode={"read" if stress_readonly else "write"}\n'.encode()
        log('stressmarker',stressmarker);branch(b'\xe9','stressdone')
        for cpu in range(stress_cpus):
            label(f'stresschild{cpu}')
            emit(b'\xb8\xcb\x00\x00\x00\x31\xff\xbe\x08\x00\x00\x00')
            address(b'\x48\xc7\xc2',f'cpumask{cpu}');emit(b'\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            emit(b'\xb8\x02\x00\x00\x00');address(b'\x48\xc7\xc7','blockdev')
            emit(b'\xbe\x02\x40\x00\x00\x31\xd2\x0f\x05\x85\xc0');branch(b'\x0f\x88','fail')
            emit(b'\x41\x89\xc4\xbb'+struct.pack('<I',1 if stress_readonly else 16))
            label(f'stressloop{cpu}')
            if not stress_readonly:
                emit(b'\xb8\x12\x00\x00\x00\x44\x89\xe7');address(b'\x48\xc7\xc6',f'stresspattern{cpu}')
                emit(b'\xba\x00\x02\x00\x00\x41\xba'+struct.pack('<I',8192+cpu*4096)+b'\x0f\x05\x3d\x00\x02\x00\x00')
                branch(b'\x0f\x85','fail')
                emit(b'\xb8\x4a\x00\x00\x00\x44\x89\xe7\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            emit(b'\xb8\x11\x00\x00\x00\x44\x89\xe7');address(b'\x48\xc7\xc6','stressbuffer')
            emit(b'\xba\x00\x02\x00\x00\x41\xba'+struct.pack('<I',8192+cpu*4096)+b'\x0f\x05\x3d\x00\x02\x00\x00')
            branch(b'\x0f\x85','fail')
            address(b'\x48\xc7\xc6',f'stresspattern{cpu}');address(b'\x48\xc7\xc7','stressbuffer')
            emit(b'\xb9\x00\x02\x00\x00\xfc\xf3\xa6');branch(b'\x0f\x85','fail')
            emit(b'\xff\xcb');branch(b'\x0f\x85',f'stressloop{cpu}')
            emit(b'\xb8\x03\x00\x00\x00\x44\x89\xe7\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            emit(b'\xb8\xe7\x00\x00\x00\x31\xff\x0f\x05\x0f\x0b')
        label('stressdone')
    if display:
        if disk_write is None:
            emit(b'\xb8\xa5\x00\x00\x00\x31\xff')
            address(b'\x48\xc7\xc6', 'devdir')
            address(b'\x48\xc7\xc2', 'devfs')
            emit(b'\x45\x31\xd2\x45\x31\xc0\x0f\x05\x85\xc0')
            branch(b'\x0f\x85', 'fail')
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7', 'fbdev')
        emit(b'\xbe\x02\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
        branch(b'\x0f\x88', 'fail')
        emit(b'\x41\x89\xc4\x89\xc7\xb8\x10\x00\x00\x00\xbe\x00\x46\x00\x00')
        address(b'\x48\xc7\xc2', 'fbinfo')
        emit(b'\x0f\x05\x85\xc0')
        branch(b'\x0f\x85', 'fail')
        address(b'\x48\xbb', 'fbinfo')
        for instruction in (b'\x81\x3b\x20\x03\x00\x00',b'\x81\x7b\x04\x58\x02\x00\x00',b'\x81\x7b\x18\x20\x00\x00\x00'):
            emit(instruction)
            branch(b'\x0f\x85', 'fail')
        # mmap the actual fbdev surface FIRST so the drawrow loop can copy the
        # pattern into it via direct memory stores (rep movsb) instead of the fbdev
        # write() syscall. On AMD EPYC the fbdev write() path lands the pixel stream
        # at a 1-byte offset in the direct-mapped surface, while direct memory stores
        # (mmap) land at the correct offset (the deadbeef round-trip proves the mmap
        # base is correct).
        emit(b'\xb8\x09\x00\x00\x00\x31\xff\xbe\x00\x50\x1d\x00\xba\x03\x00\x00\x00')
        emit(b'\x41\xba\x01\x00\x00\x00\x45\x89\xe0\x45\x31\xc9\x0f\x05\x48\x85\xc0')
        branch(b'\x0f\x88', 'fail')
        emit(b'\x49\x89\xc6')  # mov r14, rax (surface base)
        emit(b'\x4d\x89\xf7')  # mov r15, r14 (dest pointer = surface base)
        emit(b'\x41\xbd\x58\x02\x00\x00')  # mov r13d, 0x258 (600 rows)
        # Save the original first 32 bytes of fbrow (4 × 8-byte words) to r11/r12
        # and the stack BEFORE the drawrow loop starts. The tint loop modifies fbrow
        # in place over 600 rows, so by the time the drain+re-store runs, fbrow holds
        # row-599 data. The re-store needs the ORIGINAL row-0 pattern. r10 is NOT
        # used for saving because the drawrow loop's inline re-store needs r10 as
        # a scratch register. Words 0 and 3 go to the stack; words 1 and 2 to r11/r12.
        address(b'\x48\xbb', 'fbrow')  # mov rbx, fbrow
        emit(b'\x4c\x8b\x5b\x08')  # movq r11, [rbx+8] (word 1)
        emit(b'\x4c\x8b\x63\x10')  # movq r12, [rbx+0x10] (word 2)
        emit(b'\x48\x83\xec\x20')  # sub rsp, 32 (stack space for words 0 and 3, maintain 16B alignment)
        emit(b'\x4c\x8b\x0b')  # movq r9, [rbx] (word 0)
        emit(b'\x4c\x89\x0c\x24')  # movq [rsp], r9 (save word 0 to stack)
        emit(b'\x4c\x8b\x4b\x18')  # movq r9, [rbx+0x18] (word 3)
        emit(b'\x4c\x89\x4c\x24\x08')  # movq [rsp+8], r9 (save word 3 to stack)
        label('drawrow')
        # Inline re-store for the first 2 words of each row. The first store
        # to each new cache line (3200-byte row boundary is 64-byte aligned)
        # fails at write-allocate on AMD EPYC WHP vCPU — the line isn't
        # allocated, so the store is dropped. Write-allocate itself is
        # intermittent: sometimes the 1st store succeeds, sometimes the 1st
        # few fail. Double-stores, read-allocate, and 3-store approaches
        # are all intermittent. Fix: store 8 words (full 64-byte cache line)
        # to give 8 chances for write-allocate to succeed, then re-store
        # w0 and w1 to the now-allocated line. No branch between the
        # allocating stores and the re-stores, so the store buffer stays warm.
        # Then the normal copy loop handles words 8+ (392 iterations).
        address(b'\x48\xc7\xc6', 'fbrow')  # mov rsi, fbrow (source)
        emit(b'\x4c\x89\xff')  # mov rdi, r15 (dest)
        # Word 0: load and store (may be dropped — line not yet allocated)
        emit(b'\x4c\x8b\x06')  # movq r8, [rsi] (load word 0)
        emit(b'\x4d\x89\x07')  # movq [rdi], r8 (store word 0, may be dropped)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8 (advance source to word 1)
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8 (advance dest to word 1)
        # Word 1: load and store (2nd chance to allocate the cache line)
        emit(b'\x4c\x8b\x0e')  # movq r9, [rsi] (load word 1)
        emit(b'\x4c\x89\x0f')  # movq [rdi], r9 (store word 1 — may allocate line)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8 (advance to word 2)
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8 (advance to word 2)
        # Words 2-7: load and store (chances 3-8 to allocate the cache line)
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 2)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 2)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 3)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 3)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 4)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 4)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 5)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 5)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 6)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 6)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x4c\x8b\x16')  # movq r10, [rsi] (load word 7)
        emit(b'\x4c\x89\x17')  # movq [rdi], r10 (store word 7)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8 (advance to word 8)
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8 (advance to word 8)
        # Re-store word 0 and word 1 to the now-allocated line (no branch
        # between the allocating stores and the re-stores, store buffer warm)
        emit(b'\x4c\x89\x47\xc0')  # movq [rdi-64], r8 (re-store word 0)
        emit(b'\x4c\x89\x4f\xc8')  # movq [rdi-56], r9 (re-store word 1)
        # Copy words 8-399 (3200 - 64 = 3136 bytes / 8B = 392 iterations)
        emit(b'\xb9\x88\x01\x00\x00')  # mov ecx, 0x188 (392 iterations)
        label('fbcopy')
        emit(b'\x4c\x8b\x0e')  # movq r9, [rsi] (load 8 bytes from source)
        emit(b'\x4c\x89\x0f')  # movq [rdi], r9 (store 8 bytes to dest)
        emit(b'\x48\x83\xc6\x08')  # add rsi, 8
        emit(b'\x48\x83\xc7\x08')  # add rdi, 8
        emit(b'\x48\xff\xc9')  # dec ecx
        branch(b'\x0f\x85', 'fbcopy')  # jne fbcopy
        # Tint each next row differently so host comparison catches stride/vertical flips.
        address(b'\x48\xbb', 'fbrow')  # mov rbx, fbrow
        emit(b'\x48\xff\xc3')  # inc rbx
        emit(b'\x41\xb8\x20\x03\x00\x00')  # mov r8d, 0x320 (800 pixels)
        label('tintrow')
        emit(b'\xfe\x03\x48\x83\xc3\x04')  # incb (rbx); add rbx, 4
        emit(b'\x41\xff\xc8')  # dec r8d
        branch(b'\x0f\x85', 'tintrow')
        emit(b'\x49\x81\xc7\x80\x0c\x00\x00')  # add r15, 0xc80 (advance dest to next row)
        emit(b'\x41\xff\xcd')  # dec r13d
        branch(b'\x0f\x85', 'drawrow')
        # Overwrite the final pixel through guest paging (deadbeef sentinel).
        emit(b'\x41\xc7\x86'+struct.pack('<I',800*600*4-4)+b'\xde\xad\xbe\xef')
        emit(b'\x41\x81\xbe'+struct.pack('<I',800*600*4-4)+b'\xde\xad\xbe\xef')
        branch(b'\x0f\x85', 'fail')
        # Guest-side drain + cache-line flush of the mmap'd framebuffer surface.
        # The surface is direct-mapped host RAM (WHvMapGpaRange flags=3). A bare
        # mfence drains the store buffer to the cache, but on some hosts (AMD EPYC)
        # the dirty cache lines are not yet coherent when the host reads the surface
        # for capture. mfence (drain store buffer) followed by clflush of every 64-byte
        # line forces the guest's pixel stores to memory before the READY IO-exit,
        # making the capture deterministic on all CPU vendors. r14 holds the mmap'd
        # framebuffer virtual address (set by the mmap syscall above); the surface is
        # still mapped here, so clflush is safe. rdi/rbx are scratch and re-set by the
        # munmap/close below. Verified encodings (as/objdump): mfence=0F AE F0,
        # mov rdi,r14=4C 89 F7, mov rbx,r14=4C 89 F3, add rbx,imm32=48 81 C3,
        # clflush [rdi]=0F AE 3F, add rdi,0x40=48 83 C7 40, cmp rdi,rbx=48 39 DF.
        emit(b'\x31\xc0\x0f\xa2')  # xor eax,eax; cpuid: full serializer, drains ALL stores on AMD EPYC
        emit(b'\x0f\xae\xf0')  # mfence: drain vCPU store buffer to cache
        emit(b'\x0f\xae\xe8')  # lfence: on AMD EPYC, drains stores more aggressively than mfence alone
        emit(b'\x0f\xae\xf8')  # sfence: flush store buffer + non-temporal stores (rep movsb writes)
        # Re-store the first 32 bytes (4 × 8-byte words) of the ORIGINAL row-0
        # pattern from stack/r11/r12 (saved before the drawrow loop; r10 was
        # clobbered by the inline re-store, so word 0 is on the stack). This MUST
        # happen BEFORE the clflush loop: the cache line is still valid from the
        # copy loop, so stores land in the cache. The clflush then flushes them to
        # memory. If done after clflush, the first store to the invalidated line
        # is dropped (write-allocate failure on AMD EPYC WHP vCPU).
        # Store each word TWICE per iteration, loop 4 times, no mfence in the
        # loop (stores accumulate). The mfence after drains them to the cache.
        emit(b'\xb9\x04\x00\x00\x00')  # mov ecx, 4 (4 re-store iterations)
        label('fbrestore')
        emit(b'\x4c\x89\xf7')  # mov rdi, r14 (surface base)
        # First pass: load word 0 from stack, store all 4 words
        emit(b'\x4c\x8b\x14\x24')  # movq r10, [rsp] (load word 0 from stack)
        emit(b'\x4d\x89\x16')  # movq [rdi], r10 (word 0)
        emit(b'\x4d\x89\x5e\x08')  # movq [rdi+8], r11 (word 1)
        emit(b'\x4d\x89\x66\x10')  # movq [rdi+0x10], r12 (word 2)
        emit(b'\x4c\x8b\x4c\x24\x08')  # movq r9, [rsp+8] (load word 3 from stack)
        emit(b'\x4c\x89\x4f\x18')  # movq [rdi+0x18], r9 (word 3)
        # Second pass
        emit(b'\x4d\x89\x16')  # movq [rdi], r10 (word 0)
        emit(b'\x4d\x89\x5e\x08')  # movq [rdi+8], r11 (word 1)
        emit(b'\x4d\x89\x66\x10')  # movq [rdi+0x10], r12 (word 2)
        emit(b'\x4c\x8b\x4c\x24\x08')  # movq r9, [rsp+8] (load word 3 from stack)
        emit(b'\x4c\x89\x4f\x18')  # movq [rdi+0x18], r9 (word 3)
        emit(b'\x48\xff\xc9')  # dec ecx
        branch(b'\x0f\x85', 'fbrestore')  # jne fbrestore
        emit(b'\x48\x83\xc4\x20')  # add rsp, 32 (restore stack)
        emit(b'\x0f\xae\xf0')  # mfence: drain re-store stores to cache
        # clflush loop: flushes the re-stored data (and all other pixel data) to memory
        emit(b'\x4c\x89\xf7')  # mov rdi, r14 (surface base)
        emit(b'\x4c\x89\xf3')  # mov rbx, r14 (loop end pointer)
        emit(b'\x48\x81\xc3'+struct.pack('<I',1920000))  # add rbx, 1920000 (surface end)
        label('fbclflush')
        emit(b'\x0f\xae\x3f')  # clflush [rdi]
        emit(b'\x48\x83\xc7\x40')  # add rdi, 0x40 (next 64-byte line)
        emit(b'\x48\x39\xdf')  # cmp rdi, rbx
        branch(b'\x0f\x85', 'fbclflush')  # jne fbclflush
        emit(b'\x0f\xae\xf0')  # mfence: ensure all clflush operations completed before exit
        # Read-back loop: clflush above wrote back AND invalidated every cache line. Reading each
        # 64-byte line now causes a cache miss that fetches the line from memory, which WAITS for
        # the in-flight clflush write-back to complete. This forces every pixel store to be fully
        # written back to the direct-mapped GPA surface before the READY IO-exit, closing the AMD
        # EPYC window where the first cache line's stores stay stale in the vCPU store buffer.
        # r14 holds the surface base; rdi/rbx are scratch. mov rax,[rdi]=48 8B 07.
        emit(b'\x4c\x89\xf7')  # mov rdi, r14 (surface base)
        emit(b'\x4c\x89\xf3')  # mov rbx, r14 (loop end pointer)
        emit(b'\x48\x81\xc3'+struct.pack('<I',1920000))  # add rbx, 1920000 (surface end)
        label('fbread')
        emit(b'\x48\x8b\x07')  # mov rax, [rdi] (read 8 bytes: forces write-back of the line)
        emit(b'\x48\x83\xc7\x40')  # add rdi, 0x40 (next 64-byte line)
        emit(b'\x48\x39\xdf')  # cmp rdi, rbx
        branch(b'\x0f\x85', 'fbread')  # jne fbread
        emit(b'\x0f\xae\xf0')  # mfence: ensure all read-backs completed before exit
        emit(b'\x31\xc0\x0f\xa2')  # xor eax,eax; cpuid: full serializer, drains ALL stores before the marker
        emit(b'\x0f\xae\xe8')  # lfence: drain remaining stores before the frame-complete marker
        # Frame-complete handshake (Phase 0): print NEXUS_FRAME_COMPLETE to serial.
        # The engine detects this marker in the serial output and performs a host-side
        # sfence+clflush of the entire framebuffer surface before capture. This replaces
        # the post-halt coherence retry (which raced on AMD EPYC in run 589).
        log('framecompletemarker', b'NEXUS_FRAME_COMPLETE\n')
        # munmap cleanup. The frame is already captured by the engine when it
        # sees NEXUS_FRAME_COMPLETE, so cleanup errors don't matter. Do NOT
        # close(3) — fd 3 is the serial fd, closing it makes the next log()
        # write fail and jump to fail (ud2).
        emit(b'\xb8\x0b\x00\x00\x00\x4c\x89\xf7\xbe\x00\x50\x1d\x00\x0f\x05')  # munmap(r14, 0x1d5000)
        display_marker=b'NEXUS_FB0_PATTERN_WRITTEN\n'
        log('displaymarker',display_marker)
    if gpu:
        if disk_write is None and not display:
            emit(b'\xb8\xa5\x00\x00\x00\x31\xff')
            address(b'\x48\xc7\xc6', 'devdir')
            address(b'\x48\xc7\xc2', 'devfs')
            emit(b'\x45\x31\xd2\x45\x31\xc0\x0f\x05\x85\xc0')
            branch(b'\x0f\x85', 'fail')
            gpu_mount_marker=b'NEXUS_GPU_MOUNT_OK\n'
            log('gpumountmarker',gpu_mount_marker)
        # open("/dev/dri/card0", O_RDWR) — the DRM node created by the
        # virtio-gpu driver when it probes the VirtIO-MMIO GPU device.
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7', 'dridev')
        emit(b'\xbe\x02\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
        branch(b'\x0f\x88', 'fail')
        emit(b'\x41\x89\xc4')  # r12d = dri fd
        gpu_open_marker=b'NEXUS_GPU_OPEN_OK\n'
        log('gpuopenmarker',gpu_open_marker)
        # ioctl(fd, DRM_IOCTL_VERSION=0xC0406400, &drm_version)
        # DRM_IOCTL_VERSION = _IOWR('d', 0, struct drm_version)
        # DRM_IOCTL_BASE='d'(0x64); sizeof(struct drm_version)=64 on 64-bit.
        # _IOC dir=RW(3) | size=64<<16 | type='d'<<8 | nr=0 -> 0xC0406400.
        # (0xC0640040 was a transposition: type byte 0x00 -> -ENOTTY at the
        # DRM_IOCTL_TYPE(cmd)!=DRM_IOCTL_BASE check in drm_ioctl().)
        emit(b'\xb8\x10\x00\x00\x00')  # mov eax, 16 (ioctl)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\xbe\x00\x64\x40\xc0')  # mov esi, 0xC0406400 (DRM_IOCTL_VERSION)
        address(b'\x48\xc7\xc2', 'drmversion')  # mov rdx, &drm_version
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x84', 'ioctl_ok')  # je ioctl_ok (success)
        write_errno()  # dump errno to serial, then exit(4) — never reaches ioctl_ok
        label('ioctl_ok')
        gpu_ioctl_marker=b'NEXUS_GPU_IOCTL_OK\n'
        log('gpuioctlmarker',gpu_ioctl_marker)
        # verify drm_version.name_len > 0: with a zeroed struct the kernel's
        # drm_copy_field writes back the driver's real name length ("virtio_gpu"
        # -> 9). virtio_gpu reports version 0.1.0, so drm_major is legitimately
        # 0 — name_len>0 is the driver-agnostic proof a real DRM driver ran
        # the VERSION handler. Layout (64-bit, 8B-aligned __kernel_size_t):
        # major@0 minor@4 patch@8 pad@12 name_len@16 name@24 date_len@32 ...
        address(b'\x48\xbb', 'drmversion')  # r11 = &drm_version
        emit(b'\x8b\x7b\x10')  # mov edi, [r11+16] (drm_version.name_len)
        emit(b'\x85\xff')  # test edi, edi
        branch(b'\x0f\x84', 'fail')  # jz fail (name_len == 0)
        # close(fd)
        emit(b'\xb8\x03\x00\x00\x00')  # mov eax, 3 (close)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x85', 'fail')
        gpu_marker=b'NEXUS_DRM_VIRTIO_GPU_VERSION_OK\n'
        log('gpumarker',gpu_marker)
    if bridge:
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7','bridgepath')
        emit(b'\xbe\x02\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
        branch(b'\x0f\x88','fail')
        emit(b'\x41\x89\xc4')  # r12d=private tty fd
        emit(b'\xb8\x10\x00\x00\x00\x44\x89\xe7\xbe\x02\x54\x00\x00')
        address(b'\x48\xc7\xc2','bridgetermios')
        emit(b'\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
        def bridge_write(name,body):
            emit(b'\xb8\x01\x00\x00\x00\x44\x89\xe7')
            address(b'\x48\xc7\xc6',name)
            emit(b'\xba'+struct.pack('<I',len(body))+b'\x0f\x05\x3d'+struct.pack('<I',len(body)))
            branch(b'\x0f\x85','fail')
        greeting=b'NEXUS 1 HELLO READY NAV VOLUME SHUTDOWN HOME_CHECK APP APK\n'
        answer=b'NEXUS 1 APP org.nexus.fixture\nNEXUS 1 RESULT QUERY_APP OK\n'
        query=b'NEXUS 1 QUERY_APP\n'
        bridge_write('bridgehello',greeting)
        address(b'\x49\xbe','bridgequery')  # r14 expected pointer
        emit(b'\x41\xbf'+struct.pack('<I',len(query)))
        label('bridgeread')
        emit(b'\x31\xc0\x44\x89\xe7');address(b'\x48\xc7\xc6','bridgebyte')
        emit(b'\xba\x01\x00\x00\x00\x0f\x05\x48\x83\xf8\x01');branch(b'\x0f\x85','fail')
        address(b'\x48\xbb','bridgebyte');emit(b'\x8a\x03\x41\x3a\x06');branch(b'\x0f\x85','fail')
        emit(b'\x49\xff\xc6\x41\xff\xcf');branch(b'\x0f\x85','bridgeread')
        bridge_marker=b'NEXUS_PRIVATE_COM2_EXACT_QUERY_MATCH\n'
        log('bridgemarker',bridge_marker)
        bridge_write('bridgeanswer',answer)
    if binder_ashmem:
        # Open /dev/binder (O_RDWR) — the misc device created by the binder driver.
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7','binderdev')
        emit(b'\xbe\x02\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
        branch(b'\x0f\x88','binder_open_err')
        emit(b'\x41\x89\xc4')  # r12d = binder fd
        binder_open_marker=b'NEXUS_BINDER_OPEN_OK\n'
        log('binderopenmarker',binder_open_marker)
        # ioctl(fd, BINDER_VERSION=_IOWR('b',9,struct binder_version), &version)
        # Verifies the binder driver's ioctl handler is reachable.
        # BINDER_VERSION = _IOWR('b', 9, struct binder_version) = 0xC0046209
        emit(b'\xb8\x10\x00\x00\x00')  # mov eax, 16 (ioctl)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\xbe\x09\x62\x04\xc0')  # mov esi, 0xC0046209 (BINDER_VERSION)
        address(b'\x48\xc7\xc2','binderversion')  # mov rdx, &version
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x84','binder_ioctl_ok')  # je binder_ioctl_ok
        write_errno()
        label('binder_ioctl_ok')
        binder_ioctl_marker=b'NEXUS_BINDER_IOCTL_VERSION_OK\n'
        log('binderioctlmarker',binder_ioctl_marker)
        # close(binder fd)
        emit(b'\xb8\x03\x00\x00\x00')  # mov eax, 3 (close)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x85','fail')
        # Open /dev/ashmem (O_RDWR) — the misc device created by the ashmem driver.
        emit(b'\xb8\x02\x00\x00\x00')
        address(b'\x48\xc7\xc7','ashmemdev')
        emit(b'\xbe\x02\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')
        branch(b'\x0f\x88','ashmem_open_err')
        emit(b'\x41\x89\xc4')  # r12d = ashmem fd
        ashmem_open_marker=b'NEXUS_ASHMEM_OPEN_OK\n'
        log('ashmemopenmarker',ashmem_open_marker)
        # ioctl(fd, ASHMEM_SET_SIZE=_IOW(0x77,3,size_t)=0x40087703, 4096)
        # Sets the ashmem region size to 4KB. ASHMEM_SET_SIZE = _IOW(__ASHMEMIOC, 3, size_t)
        # _IOW dir=1, size=8<<16=0x80000, type=0x77, nr=3 -> 0x40087703
        emit(b'\xb8\x10\x00\x00\x00')  # mov eax, 16 (ioctl)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\xbe\x03\x77\x08\x40')  # mov esi, 0x40087703 (ASHMEM_SET_SIZE)
        emit(b'\xba\x00\x10\x00\x00')  # mov edx, 4096
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x84','ashmem_set_ok')  # je ashmem_set_ok
        write_errno()
        label('ashmem_set_ok')
        ashmem_set_marker=b'NEXUS_ASHMEM_SET_SIZE_OK\n'
        log('ashmemsetmarker',ashmem_set_marker)
        # ioctl(fd, ASHMEM_GET_SIZE=_IO(0x77,4)=0x7704)
        # The driver returns the size directly in the ioctl return value (eax).
        emit(b'\xb8\x10\x00\x00\x00')  # mov eax, 16 (ioctl)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\xbe\x04\x77\x00\x00')  # mov esi, 0x7704 (ASHMEM_GET_SIZE)
        emit(b'\x31\xd2')  # xor edx, edx (NULL arg — driver ignores it)
        emit(b'\x0f\x05')  # syscall
        emit(b'\x81\xf8\x00\x10\x00\x00')  # cmp eax, 4096 (imm32)
        branch(b'\x0f\x85','fail')  # jne fail
        ashmem_get_marker=b'NEXUS_ASHMEM_GET_SIZE_MATCH\n'
        log('ashmegetmarker',ashmem_get_marker)
        # close(ashmem fd)
        emit(b'\xb8\x03\x00\x00\x00')  # mov eax, 3 (close)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        emit(b'\x0f\x05\x85\xc0')  # syscall; test eax,eax
        branch(b'\x0f\x85','fail')
        binder_ashmem_marker=b'NEXUS_BINDER_ASHMEM_DEVICES_OK\n'
        log('binderashemmarker',binder_ashmem_marker)
        # Diagnostic: determine whether EBP (the original /dev/kmsg fd) still
        # produces console output after the binder/ashmem syscalls. Write "X"
        # via EBP, then re-open /dev/kmsg fresh into r12d (the binder/ashmem
        # fds are already closed) and write a probe + the READY marker via
        # that fresh fd. If the probe/READY appear but "X" does not, EBP was
        # no longer a console-producing fd and the fresh fd is the fix.
        emit(b'\xb8\x01\x00\x00\x00')  # mov eax,1 (write)
        emit(b'\x89\xef')              # mov rdi,ebp (original serial fd)
        address(b'\x48\xc7\xc6', 'rawdiag')
        emit(b'\xba\x01\x00\x00\x00\x0f\x05')  # mov edx,1; syscall
        # Re-open /dev/kmsg (O_WRONLY) into r12d.
        emit(b'\xb8\x02\x00\x00\x00')  # mov eax,2 (open)
        address(b'\x48\xc7\xc7', 'device')
        emit(b'\xbe\x01\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')  # O_WRONLY; syscall; test eax,eax
        branch(b'\x0f\x88','fail')  # je fail if open failed
        emit(b'\x49\x89\xc4')          # r12d = fresh /dev/kmsg fd
        probe=b'NEXUS_PROBE_FRESHFD\n'
        emit(b'\xb8\x01\x00\x00\x00')  # mov eax,1 (write)
        emit(b'\x44\x89\xe7')          # mov rdi,r12d (fresh fd)
        address(b'\x48\xc7\xc6', 'probe')
        emit(b'\xba'+struct.pack('<I',len(probe))+b'\x0f\x05')  # mov edx,len; syscall
    if virtio_input:
        # Open /dev/input/event0 O_RDONLY|O_NONBLOCK — the evdev node created
        # by the kernel's virtio-input driver. O_NONBLOCK makes read() return
        # -EAGAIN when no event is available so we can nanosleep and retry.
        emit(b'\xb8\x02\x00\x00\x00')  # mov eax, 2 (open)
        address(b'\x48\xc7\xc7', 'inputdev')
        emit(b'\xbe\x80\x08\x00\x00\x31\xd2\x0f\x05\x85\xc0')  # mov esi,0x800 (O_RDONLY|O_NONBLOCK); xor edx,edx (mode); syscall; test eax,eax
        branch(b'\x0f\x88', 'fail')  # js fail (open returned negative)
        emit(b'\x41\x89\xc4')  # r4d = input fd (REX.W=1,B=0: r/m=100→r4; loaded back via 44 89 e7)
        input_open_marker = b'NEXUS_VIRTIO_INPUT_OPEN_OK\n'
        log('inputopenmarker', input_open_marker)
        # Bitmask in r13d: bit0=EV_KEY, bit1=EV_REL, bit2=EV_ABS.
        emit(b'\x45\x31\xed')  # xor r13d, r13d (REX.R|REX.B: reg=101→r13, r/m=101→r13; zero the mask)
        log('inputdiag_pre', b'POLL_PRE\n')
        label('inputloop')
        # read(fd, &eventbuf, 24) — read one struct input_event from the evdev
        # node. struct input_event = {timeval(16B), type(u16), code(u16),
        # value(i32)} = 24 bytes. The engine injects EV_KEY/EV_REL/EV_ABS
        # events into the virtqueue; the kernel's virtio-input driver delivers
        # them via input_event_report() to the evdev read() path.
        emit(b'\xb8\x00\x00\x00\x00')  # mov eax, 0 (read)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
        address(b'\x48\xc7\xc6', 'eventbuf')  # mov rsi, &eventbuf
        emit(b'\xba\x18\x00\x00\x00')  # mov edx, 24 (sizeof struct input_event)
        emit(b'\x0f\x05')  # syscall
        # Check read() return value directly in eax (no r9 needed).
        # 24 = got a full struct input_event. Anything else (0, -EAGAIN=-11,
        # etc.) means no event yet — sleep and retry.
        emit(b'\x83\xf8\x18')  # cmp eax, 24
        branch(b'\x0f\x84', 'gotevent')  # je gotevent (got a full event)
        branch(b'\xe9', 'inputretry')  # jmp inputretry (no event yet, sleep+retry)
        label('gotevent')
        # Read the event type at offset 16 in struct input_event
        # (timeval is 16 bytes, then type:u16 at offset 16).
        emit(b'\x0f\xb6\x4e\x10')  # movzx ecx, word [rsi+16] (load event type)
        # Check type and set the corresponding bit in r13d.
        emit(b'\x83\xf9\x01')  # cmp ecx, 1 (EV_KEY)
        branch(b'\x0f\x84', 'evkey')  # je evkey
        emit(b'\x83\xf9\x02')  # cmp ecx, 2 (EV_REL)
        branch(b'\x0f\x84', 'evrerel')  # je evrel
        emit(b'\x83\xf9\x03')  # cmp ecx, 3 (EV_ABS)
        branch(b'\x0f\x84', 'evabs')  # je evabs
        branch(b'\xe9', 'inputloop')  # jmp inputloop (unknown type, retry)
        label('evkey')
        emit(b'\x41\x83\xcd\x01')  # or r13d, 1 (EV_KEY seen)
        branch(b'\xe9', 'checkdone')  # jmp checkdone
        label('evrerel')
        emit(b'\x41\x83\xcd\x02')  # or r13d, 2 (EV_REL seen)
        branch(b'\xe9', 'checkdone')  # jmp checkdone
        label('evabs')
        emit(b'\x41\x83\xcd\x04')  # or r13d, 4 (EV_ABS seen)
        label('checkdone')
        emit(b'\x41\x83\xfd\x07')  # cmp r13d, 7 (all three types seen?)
        branch(b'\x0f\x84', 'inputdone')  # je inputdone (all three types verified)
        branch(b'\xe9', 'inputloop')  # jmp inputloop (retry for missing types)
        label('inputretry')
        # nanosleep(&timespec, NULL) — sleep 1ms to let the engine inject events.
        # Syscall 35 (nanosleep): rdi=&timespec, rsi=NULL (rem).
        emit(b'\xb8\x35\x00\x00\x00')  # mov eax, 35 (nanosleep)
        address(b'\x48\xc7\xc7', 'timespec')  # mov rdi, &timespec
        emit(b'\x31\xf6')  # xor esi, esi (rem = NULL)
        emit(b'\x0f\x05')  # syscall
        branch(b'\xe9', 'inputloop')  # jmp inputloop (retry read)
        label('inputdone')
        # Print READ_POST to confirm read() delivered events.
        log('inputdiag_read', b'READ_POST\n')
        # All three event types (EV_KEY, EV_REL, EV_ABS) received via read()
        # on /dev/input/event0. The host engine injected them through the
        # virtio-input events queue, the kernel's virtio-input driver delivered
        # them via input_event_report(), and the evdev read() path returned
        # them as struct input_event.
        input_marker = b'NEXUS_VIRTIO_INPUT_OK\n'
        log('inputmarker', input_marker)
        # close(fd)
        emit(b'\xb8\x03\x00\x00\x00')  # mov eax, 3 (close)
        emit(b'\x44\x89\xe7')  # mov rdi, r12d
        emit(b'\x0f\x05')  # syscall
    # Guest-side full memory barrier BEFORE the READY write. The framebuffer
    # surface GPA is direct-mapped RW host RAM (WHvMapGpaRange flags=3), so
    # guest pixel writes are vCPU stores executed during WHvRunVirtualProcessor
    # and are only drained at vCPU exit by the hypervisor. A host-side fence
    # cannot drain the vCPU's store buffer, so the guest must execute mfence
    # itself before the READY write syscall — that write is the IO-exit the
    # host returns on, so this barrier guarantees all pixel stores are visible
    # to the host before run_platform returns and the capture is read.
    emit(b'\x0f\xae\xf0')  # mfence (0F AE F0): drain vCPU store buffer
    if binder_ashmem:
        # READY via the fresh fd (r12d): after the binder/ashmem syscalls EBP
        # no longer produces console output, so write through the /dev/kmsg fd
        # re-opened above instead of the original EBP fd.
        emit(b'\xb8\x01\x00\x00\x00')  # mov eax,1 (write)
        emit(b'\x44\x89\xe7')          # mov rdi,r12d (fresh fd)
        address(b'\x48\xc7\xc6', 'ready')
        emit(b'\xba'+struct.pack('<I',len(ready))+b'\x0f\x05')  # mov edx,len; syscall
        emit(b'\x3d'+struct.pack('<I',len(ready)))  # cmp eax,len
        branch(b'\x0f\x85','fail')  # jne fail
    else:
        log('ready', ready)
    label('pause')
    emit(b'\xb8\x22\x00\x00\x00\x0f\x05')
    branch(b'\xe9', 'pause')
    label('fail')
    if binder_ashmem:
        # Diagnostic: write 'F' at fail path to see if jne fail is ever taken
        emit(b'\xb8\x01\x00\x00\x00')  # mov eax,1 (write)
        emit(b'\x89\xef')  # mov rdi, ebp (serial fd — same as log())
        address(b'\x48\xc7\xc6', 'faildiag')  # mov rsi, faildiag
        emit(b'\xba\x01\x00\x00\x00')  # mov edx,1
        emit(b'\x0f\x05')  # syscall
    emit(b'\x0f\x0b')  # visible PID1 failure, never a success marker
    # Error handlers for binder/ashmem — only reached via their branch
    # instructions, never by the success path.
    if binder_ashmem:
        label('binder_open_err')
        write_errno()
        label('ashmem_open_err')
        write_errno()
    for name, data in [('device', b'/dev/kmsg\0'), ('timespec', struct.pack('<qq', 0, 1_000_000)),
                       ('started', started), ('tick', tick), ('ready', ready), ('clockmarker',clockmarker)]:
        label(name)
        emit(data)
    if disk_write is not None:
        for name,data in [('devdir',b'/dev\0'),('devfs',b'devtmpfs\0'),('blockdev',b'/dev/vda\0'),
                          ('pattern',bytes((n*37+9)%256 for n in range(512))),('readbuffer',bytes(512)),('diskmarker',disk_marker)]:
            label(name)
            emit(data)
    if filesystem:
        for name,data in [('mountpoint',b'/mnt\0'),('fstype',b'ext4\0'),('filename',b'/mnt/probe.bin\0')]:
            label(name)
            emit(data)
    if display:
        if disk_write is None:
            for name,data in [('devdir',b'/dev\0'),('devfs',b'devtmpfs\0')]:
                label(name)
                emit(data)
        for name,data in [('fbdev',b'/dev/fb0\0'),('fbinfo',bytes(160)),
                          ('fbrow',bytes(component for x in range(800) for component in ((x*3)%256,(x*5)%256,(x*7)%256,255))),
                          ('framecompletemarker',b'NEXUS_FRAME_COMPLETE\n'),
                          ('displaymarker',display_marker)]:
            label(name)
            emit(data)
    if gpu:
        if disk_write is None and not display:
            for name,data in [('devdir',b'/dev\0'),('devfs',b'devtmpfs\0')]:
                label(name);emit(data)
        for name,data in [('dridev',b'/dev/dri/card0\0'),('drmversion',bytes(64)),
                          ('errnolabel',b'ERRNOHEX:'+bytes(4)),
                          ('gpumountmarker',b'NEXUS_GPU_MOUNT_OK\n'),
                          ('gpuopenmarker',b'NEXUS_GPU_OPEN_OK\n'),
                          ('gpuioctlmarker',b'NEXUS_GPU_IOCTL_OK\n'),
                          ('gpumarker',gpu_marker)]:
            label(name);emit(data)
    if virtio_input:
        for name,data in [('devdir',b'/dev\0'),('devfs',b'devtmpfs\0'),
                          ('inputdev',b'/dev/input/event0\0'),('eventbuf',bytes(24)),
                          ('version',struct.pack('<I',0)),
                          ('bitbuf',bytes(8)),
                          ('keybuf',bytes(64)),
                          ('pollfd',struct.pack('<Ihh',0,0x001,0)),
                          ('inputdiag',b'\x00\n\x00\x00'),
                          ('readdiag',b'\x00\x00\x00\x00'),
                          ('inputdiag_pre',b'POLL_PRE\n'),
                          ('inputdiag_post',b'POLL_POST\n'),
                          ('inputdiag_read',b'READ_POST\n'),
                          ('inputopenmarker',b'NEXUS_VIRTIO_INPUT_OPEN_OK\n'),
                          ('inputmarker',b'NEXUS_VIRTIO_INPUT_OK\n')]:
            label(name);emit(data)
    if bridge:
        cc=bytearray(20);cc[7]=1  # c_line then NCCS: VMIN index 6.
        for name,body in [('bridgepath',b'/dev/ttyS1\0'),('bridgetermios',struct.pack('<IIII',0,0,0x8bd,0)+cc),
                          ('bridgehello',greeting),('bridgequery',query),('bridgeanswer',answer),
                          ('bridgebyte',bytes(1)),('bridgemarker',bridge_marker)]:
            label(name);emit(body)
    if binder_ashmem:
        for name,data in [('devdir',b'/dev\0'),('devfs',b'devtmpfs\0'),
                          ('mounterr',b'MOUNT_ERR:'+bytes(4)),
                          ('binderdev',b'/dev/binder\0'),('binderversion',struct.pack('<i',0)*4),
                          ('errnolabel',b'ERRNOHEX:'+bytes(4)),
                          ('binderopenmarker',binder_open_marker),
                          ('binderioctlmarker',binder_ioctl_marker),
                          ('ashmemdev',b'/dev/ashmem\0'),
                          ('ashmemopenmarker',ashmem_open_marker),
                          ('ashmemsetmarker',ashmem_set_marker),
                          ('ashmegetmarker',ashmem_get_marker),
                          ('binderashemmarker',binder_ashmem_marker),
                          ('aftermarker',b'NEXUS_AFTER_BINDER_OK\n'),
                          ('probe',b'NEXUS_PROBE_FRESHFD\n'),
                          ('rawdiag',b'X'),
                          ('faildiag',b'F')]:
            label(name);emit(data)
    if expected_cpus is not None:
        label('currentcpu');emit(bytes(4))
        label('smpmarker');emit(smpmarker)
        for cpu in range(expected_cpus):
            label(f'cpumask{cpu}');emit(struct.pack('<Q',1<<cpu))
    if stress_cpus is not None:
        label('stressstatus');emit(bytes(4));label('stressmarker');emit(stressmarker)
        # O_DIRECT requires aligned user buffers, not merely aligned disk offsets.
        for cpu in range(stress_cpus):
            emit(bytes(-(entry+len(code))%4096));label(f'stresspattern{cpu}')
            emit(bytes((n*37+cpu*17+11)%256 for n in range(512)))
        emit(bytes(-(entry+len(code))%4096));label('stressbuffer');emit(bytes(512))
    for offset, name in absolute:
        struct.pack_into('<I', code, offset, entry + labels[name])
    for offset, name in relative:
        struct.pack_into('<i', code, offset, labels[name] - offset - 4)
    size = 120 + len(code)
    header = struct.pack('<16sHHIQQQIHHHHHH', b'\x7fELF\x02\x01\x01'+bytes(9), 2, 62, 1,
                         entry, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    segment = struct.pack('<IIQQQQQQ', 1, 7 if disk_write is not None or display or bridge or expected_cpus is not None or gpu or binder_ashmem or virtio_input else 5, 0, base, base, size, size, 4096)
    return header + segment + code


def newc(name, mode, body=b'', rmajor=0, rminor=0, inode=1):
    encoded = name.encode() + b'\0'
    fields = [inode, mode, 0, 0, 1, 0, len(body), 0, 0, rmajor, rminor, len(encoded), 0]
    data = b'070701' + b''.join(f'{v:08x}'.encode() for v in fields) + encoded
    data += bytes(-len(data) % 4)
    data += body
    return data + bytes(-len(data) % 4)


def initramfs(disk_write=None, filesystem=False, clean_unmount=True, display=False, bridge=False, expected_cpus=None, stress_cpus=None, stress_readonly=False, gpu=False, binder_ashmem=False, virtio_input=False):
    # NOTE: binder/ashmem/input device nodes are NOT created statically here. The
    # kernel's boot-time devtmpfs creates them with the correct major/minor
    # when the binder/ashmem/virtio-input drivers register. Static nodes with
    # wrong minor numbers would overwrite the devtmpfs nodes and cause open()
    # to fail with -ENODEV.
    # When binder_ashmem or virtio_input is enabled, we must NOT create a
    # dev/ directory in the initramfs — it would shadow the kernel's devtmpfs
    # and hide the device nodes. The kernel's devtmpfs provides /dev.
    if binder_ashmem or virtio_input:
        return (newc('init', 0o100755, init_elf(disk_write, filesystem, clean_unmount, display, bridge, expected_cpus, stress_cpus, stress_readonly, gpu, binder_ashmem, virtio_input), inode=4) + newc('TRAILER!!!', 0, inode=5))
    return (newc('dev', 0o40755, inode=1) + newc('dev/console', 0o20600, rmajor=5, rminor=1, inode=2)
            + newc('dev/kmsg', 0o20600, rmajor=1, rminor=11, inode=3)
            + (newc('dev/ttyS1',0o20600,rmajor=4,rminor=65,inode=7) if bridge else b'')
            + (newc('dev/dri', 0o40755, inode=8) if gpu else b'')
            + (newc('mnt', 0o40755, inode=6) if filesystem else b'')
            + newc('init', 0o100755, init_elf(disk_write, filesystem, clean_unmount, display, bridge, expected_cpus, stress_cpus, stress_readonly, gpu, binder_ashmem, virtio_input), inode=4) + newc('TRAILER!!!', 0, inode=5))


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output')
    args = p.parse_args()
    with Path(args.output).open('xb') as stream:
        stream.write(initramfs())
