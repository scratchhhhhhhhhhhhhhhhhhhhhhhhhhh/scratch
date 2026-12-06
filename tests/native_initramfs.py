"""Deterministic dependency-free Linux diagnostic PID1 ELF/newc fixture.
Not Android, a shell, an installer or a production init system.
PID1 proves getpid and two real nanosleep returns via /dev/kmsg markers.
"""
import struct


def init_elf(disk_write=None, filesystem=False, clean_unmount=True, display=False, bridge=False, expected_cpus=None, stress_cpus=None, stress_readonly=False, gpu=False, binder_ashmem=False, virtio_input=False, display_sentinel_delta=0, display_x=255, live_input=False):
    if live_input and not virtio_input:
        raise ValueError("Live input helper requires virtio input")
    if display_sentinel_delta not in (None, -4, 0, 8) or not isinstance(display_x,int) or not 0<=display_x<=255:
        raise ValueError("Invalid display fixture pixel data")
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
    def label(name):
        if name in labels: raise ValueError(f'Duplicate fixture label: {name}')
        labels[name] = len(code)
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
        exit_label=f'err_exit_{len(code)}'
        branch(b'\x0f\x85', exit_label)  # write != 13
        label(exit_label)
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
        branch(b'\x0f\x85','clock_syscall_fail' if expected_cpus is not None else 'fail')
        emit(b'\x48\x8b\x04\x24\x48\x69\xc0'+struct.pack('<I',1_000_000_000)+b'\x48\x03\x44\x24\x08')
    clock_sample()
    emit(b'\x49\x89\xc4\xbb\x00\x10\x00\x00')  # previous timestamp, 4096 samples
    label('clocksample')
    clock_sample()
    emit(b'\x4c\x39\xe0');branch(b'\x0f\x82','clock_backward_fail' if expected_cpus is not None else 'fail')  # no backward clock
    emit(b'\x49\x89\xc5\x4c\x29\xe0\x48\x85\xc0')
    branch(b'\x0f\x84','clocknext')  # equality allowed, but not for every sample
    emit(b'\x48\x3d'+struct.pack('<I',1_000_000));branch(b'\x0f\x83','clocknext')
    emit(b'\x41\xbe\x01\x00\x00\x00')  # observed positive delta below 1 ms
    label('clocknext')
    emit(b'\x4d\x89\xec\xff\xcb');branch(b'\x0f\x85','clocksample')
    emit(b'\x45\x85\xf6');branch(b'\x0f\x84','clock_resolution_fail' if expected_cpus is not None else 'fail')
    emit(b'\x48\x83\xc4\x10')
    clockmarker=b'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA\n'
    log('clockmarker',clockmarker)
    if expected_cpus is not None:
        # Measure CLOCK_MONOTONIC between RDTSC brackets on the current pinned
        # vCPU. The host converts cycles using the WHP capability, validates
        # both bracket widths, and compares the interval (never host invariance).
        # Begin/end messages also delimit approximate observer snapshots of
        # post-handoff timer counters; they are not exact guest instruction times.
        clock_begin=b'NEXUS_CLOCK_INTERVAL_BEGIN\n'
        clock_fields=('ns0','ns1','t0lo','t0hi','t1lo','t1hi')
        clock_interval=('NEXUS_CLOCK_INTERVAL '+ ' '.join(name+'='+'0'*16 for name in clock_fields)+'\n').encode()
        def clock_store(name):
            address(b'\x48\xbb',name);emit(b'\x48\x89\x03')  # [rbx]=rax
        def clock_tsc():
            emit(b'\x0f\xae\xe8\x0f\x31\x0f\xae\xe8\x48\xc1\xe2\x20\x48\x09\xd0')
        # An RDTSC before and after each affinity migration catches an
        # observable backwards cross-vCPU jump. Migration latency can hide
        # smaller skew, so this is not a simultaneous synchronization proof.
        for cpu in range(expected_cpus):
            clock_tsc();emit(b'\x49\x89\xc4')  # r12 = before
            emit(b'\xb8\xcb\x00\x00\x00\x31\xff\xbe\x08\x00\x00\x00')
            address(b'\x48\xc7\xc2',f'cpumask{cpu}')
            emit(b'\x0f\x05\x85\xc0');branch(b'\x0f\x85','fail')
            clock_tsc();emit(b'\x4c\x39\xe0');branch(b'\x0f\x82','fail')
        migration_clock=f'NEXUS_SMP_RDTSC_NONDECREASING cpus={expected_cpus}\n'.encode()
        log('migration_clock',migration_clock)
        log('clock_begin',clock_begin)
        emit(b'\x48\x83\xec\x10')
        clock_tsc();clock_store('t0lo');clock_sample();clock_store('ns0');clock_tsc();clock_store('t0hi')
        label('interval_sleep')
        emit(b'\xb8\x23\x00\x00\x00');address(b'\x48\xc7\xc7','clock_wait')
        emit(b'\x31\xf6\x0f\x05\x83\xf8\xfc');branch(b'\x0f\x84','interval_sleep')
        emit(b'\x85\xc0');branch(b'\x0f\x85','fail')
        clock_tsc();clock_store('t1lo');clock_sample();clock_store('ns1');clock_tsc();clock_store('t1hi')
        emit(b'\x48\x83\xc4\x10')
        for field in clock_fields:
            position=clock_interval.index((field+'=').encode())+len(field)+1
            address(b'\x48\xbb',field);emit(b'\x48\x8b\x03')  # rax = sample
            address(b'\x48\xbf','clock_interval');emit(b'\x48\x81\xc7'+struct.pack('<I',position+15))
            emit(b'\xb9\x10\x00\x00\x00')
            label('hex_'+field)
            emit(b'\x48\x89\xc2\x83\xe2\x0f\x83\xfa\x09')
            branch(b'\x0f\x86','digit_'+field)
            emit(b'\x83\xc2\x27');label('digit_'+field)
            emit(b'\x83\xc2\x30\x88\x17\x48\xff\xcf\x48\xc1\xe8\x04\xff\xc9')
            branch(b'\x0f\x85','hex_'+field)
        log('clock_interval',clock_interval)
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
        # Binder/input modes mounted it before opening kmsg.
        if not (binder_ashmem or virtio_input):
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
        if disk_write is None and not (binder_ashmem or virtio_input):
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
        # Map the fbdev surface and write rows through the guest mapping.
        emit(b'\xb8\x09\x00\x00\x00\x31\xff\xbe\x00\x50\x1d\x00\xba\x03\x00\x00\x00')
        emit(b'\x41\xba\x01\x00\x00\x00\x45\x89\xe0\x45\x31\xc9\x0f\x05\x48\x85\xc0')
        branch(b'\x0f\x88', 'fail')
        emit(b'\x49\x89\xc6')  # mov r14, rax (surface base)
        emit(b'\x4d\x89\xf7')  # mov r15, r14 (dest pointer = surface base)
        # Check the last source pixel before the first row is modified. This
        # distinguishes a damaged source buffer from a faulty framebuffer copy.
        address(b'\x48\xbb', 'fbrow')
        emit(b'\x48\x81\xc3'+struct.pack('<I',3196))  # add rbx, 3196
        emit(b'\x81\x3b\x5d\x9b\xd9'+bytes([display_x]))  # cmp last source pixel
        branch(b'\x0f\x85', 'fbsourcefail')
        emit(b'\x41\xbd\x58\x02\x00\x00')  # mov r13d, 0x258 (600 rows)
        label('drawrow')
        # Copy the first cache line with SSE stores and the rest with rep movsb.
        # Exact host capture is checked separately by native_display_checkpoint.py.
        address(b'\x48\xc7\xc6', 'fbrow')  # mov rsi, fbrow (source)
        emit(b'\x4c\x89\xff')  # mov rdi, r15 (dest)
        emit(b'\xf0\x83\x07\x00')  # lock addl $0, [rdi] (force write-allocate, cannot be dropped)
        emit(b'\x0f\xae\xf0')  # mfence: drain store buffer, 0 is in cache (not memory)
        # 4 × movdqu pairs = 64 bytes = first cache line (regular SSE stores
        # go through cache, updating the dirty line with correct pixel data)
        emit(b'\xf3\x0f\x6f\x06')  # movdqu [rsi], xmm0 (load 16 bytes from source)
        emit(b'\xf3\x0f\x7f\x07')  # movdqu [rdi], xmm0 (store 16 bytes — goes through cache)
        emit(b'\x48\x83\xc6\x10')  # add rsi, 16
        emit(b'\x48\x83\xc7\x10')  # add rdi, 16
        emit(b'\xf3\x0f\x6f\x06')  # movdqu [rsi], xmm0
        emit(b'\xf3\x0f\x7f\x07')  # movdqu [rdi], xmm0
        emit(b'\x48\x83\xc6\x10')  # add rsi, 16
        emit(b'\x48\x83\xc7\x10')  # add rdi, 16
        emit(b'\xf3\x0f\x6f\x06')  # movdqu [rsi], xmm0
        emit(b'\xf3\x0f\x7f\x07')  # movdqu [rdi], xmm0
        emit(b'\x48\x83\xc6\x10')  # add rsi, 16
        emit(b'\x48\x83\xc7\x10')  # add rdi, 16
        emit(b'\xf3\x0f\x6f\x06')  # movdqu [rsi], xmm0
        emit(b'\xf3\x0f\x7f\x07')  # movdqu [rdi], xmm0
        emit(b'\x48\x83\xc6\x10')  # add rsi, 16
        emit(b'\x48\x83\xc7\x10')  # add rdi, 16
        # Remaining 3136 bytes after the four 16-byte SSE stores.
        emit(b'\xb9'+struct.pack('<I',800*4-64))  # mov ecx, 0xc40 (3136)
        emit(b'\xf3\xa4')  # rep movsb
        # Compare the complete row through the guest mapping before tinting
        # the source. A failure identifies a guest-visible copy mismatch.
        address(b'\x48\xc7\xc6', 'fbrow')
        emit(b'\x4c\x89\xff')  # mov rdi, r15
        emit(b'\xb9\x80\x0c\x00\x00\xfc\xf3\xa6')  # 3200 bytes; cld; repe cmpsb
        branch(b'\x0f\x85', 'fbcopyfail')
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
        # A recognizable pattern is ordinary guest data, not an address hint.
        # Exercise it both inside the last pixels and in the mapped padding.
        if display_sentinel_delta is not None:
            sentinel_offset=800*600*4-4+display_sentinel_delta
            emit(b'\x41\xc7\x86'+struct.pack('<I',sentinel_offset)+b'\xde\xad\xbe\xef')
            emit(b'\x41\x81\xbe'+struct.pack('<I',sentinel_offset)+b'\xde\xad\xbe\xef')
            branch(b'\x0f\x85', 'fail')
        # Order and flush the guest's completed frame before the marker.
        emit(b'\x31\xc0\x0f\xa2')  # xor eax,eax; cpuid
        emit(b'\x0f\xae\xf0')  # mfence: drain vCPU store buffer to cache
        emit(b'\x0f\xae\xe8')  # lfence
        emit(b'\x0f\xae\xf8')  # sfence
        emit(b'\x0f\xae\xf0')  # mfence: order stores before flushing
        # clflush loop: flushes all pixel data to memory
        emit(b'\x4c\x89\xf7')  # mov rdi, r14 (surface base)
        emit(b'\x4c\x89\xf3')  # mov rbx, r14 (loop end pointer)
        emit(b'\x48\x81\xc3'+struct.pack('<I',1920000))  # add rbx, 1920000 (surface end)
        label('fbclflush')
        emit(b'\x0f\xae\x3f')  # clflush [rdi]
        emit(b'\x48\x83\xc7\x40')  # add rdi, 0x40 (next 64-byte line)
        emit(b'\x48\x39\xdf')  # cmp rdi, rbx
        branch(b'\x0f\x85', 'fbclflush')  # jne fbclflush
        emit(b'\x0f\xae\xf0')  # mfence: ensure all clflush operations completed before exit
        # Read each line back through the guest mapping.
        emit(b'\x4c\x89\xf7')  # mov rdi, r14 (surface base)
        emit(b'\x4c\x89\xf3')  # mov rbx, r14 (loop end pointer)
        emit(b'\x48\x81\xc3'+struct.pack('<I',1920000))  # add rbx, 1920000 (surface end)
        label('fbread')
        emit(b'\x48\x8b\x07')  # mov rax, [rdi]
        emit(b'\x48\x83\xc7\x40')  # add rdi, 0x40 (next 64-byte line)
        emit(b'\x48\x39\xdf')  # cmp rdi, rbx
        branch(b'\x0f\x85', 'fbread')  # jne fbread
        emit(b'\x0f\xae\xf0')  # mfence: ensure all read-backs completed before exit
        emit(b'\x31\xc0\x0f\xa2')  # xor eax,eax; cpuid: full serializer, drains ALL stores before the marker
        emit(b'\x0f\xae\xe8')  # lfence: drain remaining stores before the frame-complete marker
        # This is a diagnostic marker only; the host captures after the vCPU
        # stops and does not require magic bytes in the framebuffer padding.
        log('framecompletemarker', b'NEXUS_FRAME_COMPLETE\n')
        # Unmap the guest view after finishing the frame.
        emit(b'\xb8\x0b\x00\x00\x00\x4c\x89\xf7\xbe\x00\x50\x1d\x00\x0f\x05')  # munmap(r14, 0x1d5000)
        display_marker=b'NEXUS_FB0_PATTERN_WRITTEN\n'
        log('displaymarker',display_marker)
    if gpu:
        if disk_write is None and not display and not (binder_ashmem or virtio_input):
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
        # The input fragment reuses r12 for evdev and closes it. Preserve the
        # fresh kmsg descriptor in EBP, the shared log() descriptor instead.
        emit(b'\x44\x89\xe5')  # mov ebp,r12d
    if virtio_input and live_input:
        # Fork a static evdev helper. Parent requires a clean exit before READY;
        # the helper discovers the device, checks identity/bounds and compares
        # every real player event in order. No synthetic stream bypass in guest.
        emit(b'\xb8\x39\x00\x00\x00\x0f\x05\x48\x85\xc0')
        branch(b'\x0f\x88','fail');branch(b'\x0f\x84','liveinputchild')
        emit(b'\x48\x89\xc7\xb8\x3d\x00\x00\x00')
        address(b'\x48\xc7\xc6','liveinputstatus')
        emit(b'\x31\xd2\x45\x31\xd2\x0f\x05\x48\x85\xc0')
        branch(b'\x0f\x8e','fail')
        address(b'\x48\xbb','liveinputstatus');emit(b'\x83\x3b\x00')
        branch(b'\x0f\x85','fail');branch(b'\xe9','liveinputdone')
        label('liveinputchild')
        emit(b'\x31\xc0\x50')
        address(b'\x48\xc7\xc7','liveinputpath')
        emit(b'\x57\x48\x89\xe6\x31\xd2\xb8\x3b\x00\x00\x00\x0f\x05')
        branch(b'\xe9','fail')
        label('liveinputdone')
    elif virtio_input:
            # Open /dev/input/event0 O_RDONLY (blocking) — the evdev node created
            # by the kernel's virtio-input driver. Blocking read() waits for the
            # kernel to deliver events via the virtio-input ISR, without depending
            # on the TSC clocksource (which can go unstable on WHP, breaking
            # nanosleep — CI 679: guest stuck in POLL_PRE forever).
            emit(b'\xb8\x02\x00\x00\x00')  # mov eax, 2 (open)
            address(b'\x48\xc7\xc7', 'inputdev')
            emit(b'\xbe\x00\x00\x00\x00\x31\xd2\x0f\x05\x85\xc0')  # mov esi,0 (O_RDONLY); xor edx,edx (mode); syscall; test eax,eax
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
            # them via input_event_report() to the evdev read() path. Blocking
            # read() waits for the kernel to deliver events — no nanosleep needed.
            emit(b'\xb8\x00\x00\x00\x00')  # mov eax, 0 (read)
            emit(b'\x44\x89\xe7')  # mov rdi, r12d (fd)
            address(b'\x48\xc7\xc6', 'eventbuf')  # mov rsi, &eventbuf
            emit(b'\xba\x18\x00\x00\x00')  # mov edx, 24 (sizeof struct input_event)
            emit(b'\x0f\x05')  # syscall
            # Check read() return value directly in eax (no r9 needed).
            # 24 = got a full struct input_event. Blocking read() only returns
            # when an event is available (or on error). No -EAGAIN possible.
            emit(b'\x83\xf8\x18')  # cmp eax, 24
            branch(b'\x0f\x84', 'gotevent')  # je gotevent (got a full event)
            branch(b'\x0f\x88', 'fail')  # js fail (read returned negative — error)
            branch(b'\xe9', 'inputloop')  # jmp inputloop (short read, retry)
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
    # Guest-side full memory barrier before READY. This is retained from the
    # display diagnostic; its necessity and the cause of the older partial
    # capture have not been established. READY is not an explicit frame/capture
    # handshake, so the existing checkpoint does not prove that contract.
    emit(b'\x0f\xae\xf0')  # mfence (0F AE F0): drain vCPU store buffer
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
    if expected_cpus is not None:
        # Preserve which clock assertion failed before the deliberate PID1 trap.
        # Do not weaken the monotonic or sub-millisecond requirements.
        for name, message in [('clock_syscall_fail', b'NEXUS_CLOCK_SYSCALL_FAILED\n'),
                              ('clock_backward_fail', b'NEXUS_CLOCK_WENT_BACKWARD\n'),
                              ('clock_resolution_fail', b'NEXUS_CLOCK_NO_SUBMS_DELTA\n')]:
            label(name)
            log(name + '_message', message)
            branch(b'\xe9', 'fail')
    if display:
        label('fbsourcefail')
        log('fbsourcemismatch', b'NEXUS_FB_SOURCE_MISMATCH\n')
        branch(b'\xe9', 'fail')
        label('fbcopyfail')
        # repe cmpsb leaves RCX as the remaining byte count and RSI/RDI one
        # byte beyond the mismatch. Preserve those details in the serial log.
        copy_error=b'NEXUS_FB_COPY_MISMATCH remaining=00000000 source=00000000 dest=00000000\n'
        for field,load in [('remaining',b'\x89\xc8'),  # mov eax, ecx
                           ('source',b'\x0f\xb6\x46\xff'),  # movzx eax, byte [rsi-1]
                           ('dest',b'\x0f\xb6\x47\xff')]:  # movzx eax, byte [rdi-1]
            emit(load)
            address(b'\x48\xbb', 'fbcopymismatch')
            emit(b'\x48\x83\xc3'+bytes([copy_error.index(field.encode()+b'=')+len(field)+1]))
            emit(b'\x41\xb8\x08\x00\x00\x00')  # mov r8d, 8
            label('hex'+field)
            emit(b'\xc1\xc0\x04\x89\xc2\x83\xe2\x0f\x80\xfa\x09')
            emit(b'\x76\x03\x80\xc2\x07\x80\xc2\x30\x88\x13')
            emit(b'\x48\xff\xc3\x41\xff\xc8')
            branch(b'\x0f\x85', 'hex'+field)
        log('fbcopymismatch', copy_error)
        branch(b'\xe9', 'fail')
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
                          ('fbrow',bytes(component for x in range(800) for component in ((x*3)%256,(x*5)%256,(x*7)%256,display_x))),
                          ('framecompletemarker',b'NEXUS_FRAME_COMPLETE\n'),
                          ('fbsourcemismatch',b'NEXUS_FB_SOURCE_MISMATCH\n'),
                          ('fbcopymismatch',b'NEXUS_FB_COPY_MISMATCH remaining=00000000 source=00000000 dest=00000000\n'),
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
        if disk_write is None and not display and not gpu:
            label('devdir');emit(b'/dev\0');label('devfs');emit(b'devtmpfs\0')
        for name,data in [('inputdev',b'/dev/input/event0\0'),('eventbuf',bytes(24)),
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
    if live_input:
        label('liveinputpath');emit(b'/native-input-helper\0')
        label('liveinputstatus');emit(bytes(4))
    if bridge:
        cc=bytearray(20);cc[7]=1  # c_line then NCCS: VMIN index 6.
        for name,body in [('bridgepath',b'/dev/ttyS1\0'),('bridgetermios',struct.pack('<IIII',0,0,0x8bd,0)+cc),
                          ('bridgehello',greeting),('bridgequery',query),('bridgeanswer',answer),
                          ('bridgebyte',bytes(1)),('bridgemarker',bridge_marker)]:
            label(name);emit(body)
    if binder_ashmem:
        if disk_write is None and not display and not gpu and not virtio_input:
            label('devdir');emit(b'/dev\0');label('devfs');emit(b'devtmpfs\0')
        if not gpu:
            label('errnolabel');emit(b'ERRNOHEX:'+bytes(4))
        for name,data in [('mounterr',b'MOUNT_ERR:'+bytes(4)),
                          ('binderdev',b'/dev/binder\0'),('binderversion',struct.pack('<i',0)*4),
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
        for name, message in [('clock_syscall_fail_message', b'NEXUS_CLOCK_SYSCALL_FAILED\n'),
                              ('clock_backward_fail_message', b'NEXUS_CLOCK_WENT_BACKWARD\n'),
                              ('clock_resolution_fail_message', b'NEXUS_CLOCK_NO_SUBMS_DELTA\n')]:
            label(name);emit(message)
        label('migration_clock');emit(migration_clock)
        label('clock_begin');emit(clock_begin)
        label('clock_interval');emit(clock_interval)
        label('clock_wait');emit(struct.pack('<qq',1,200_000_000))
        for field in clock_fields:
            label(field);emit(bytes(8))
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


def initramfs(disk_write=None, filesystem=False, clean_unmount=True, display=False, bridge=False, expected_cpus=None, stress_cpus=None, stress_readonly=False, gpu=False, binder_ashmem=False, virtio_input=False, display_sentinel_delta=0, display_x=255, live_input_elf=None):
    # NOTE: binder/ashmem/input device nodes are NOT created statically here. The
    # kernel's boot-time devtmpfs creates them with the correct major/minor
    # when the binder/ashmem/virtio-input drivers register. Static nodes with
    # wrong minor numbers would overwrite the devtmpfs nodes and cause open()
    # to fail with -ENODEV.
    # When binder_ashmem or virtio_input is enabled, we must NOT create a
    # dev/ directory in the initramfs — it would shadow the kernel's devtmpfs
    # and hide the device nodes. The kernel's devtmpfs provides /dev.
    if live_input_elf is not None and not virtio_input:
        raise ValueError("Live input helper requires virtio input")
    if binder_ashmem or virtio_input:
        if live_input_elf is not None:
            # Reuse the independent strict static-x86-64 ELF validator.
            from native_live_input_initramfs import initramfs as validate_helper
            validate_helper(live_input_elf)
        return ((newc('mnt', 0o40755, inode=6) if filesystem else b'')
                + (newc('native-input-helper', 0o100755, live_input_elf, inode=9) if live_input_elf is not None else b'')
                + newc('init', 0o100755, init_elf(disk_write, filesystem, clean_unmount, display, bridge, expected_cpus, stress_cpus, stress_readonly, gpu, binder_ashmem, virtio_input, display_sentinel_delta, display_x, live_input_elf is not None), inode=4)
                + newc('TRAILER!!!', 0, inode=5))
    return (newc('dev', 0o40755, inode=1) + newc('dev/console', 0o20600, rmajor=5, rminor=1, inode=2)
            + newc('dev/kmsg', 0o20600, rmajor=1, rminor=11, inode=3)
            + (newc('dev/ttyS1',0o20600,rmajor=4,rminor=65,inode=7) if bridge else b'')
            + (newc('dev/dri', 0o40755, inode=8) if gpu else b'')
            + (newc('mnt', 0o40755, inode=6) if filesystem else b'')
            + newc('init', 0o100755, init_elf(disk_write, filesystem, clean_unmount, display, bridge, expected_cpus, stress_cpus, stress_readonly, gpu, binder_ashmem, virtio_input, display_sentinel_delta, display_x), inode=4) + newc('TRAILER!!!', 0, inode=5))


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output')
    args = p.parse_args()
    with Path(args.output).open('xb') as stream:
        stream.write(initramfs())
