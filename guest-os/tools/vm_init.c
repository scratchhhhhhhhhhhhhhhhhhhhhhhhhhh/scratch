/* Experimental first-stage init for isolated Waydroid VM diagnostics only.
 * No guest modifications, no bypass of verified boot, no Home claim.
 * Build statically; PID1 must run only against a disposable COW disk.
 */
#define _GNU_SOURCE
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/sysmacros.h>
#include <grp.h>
#include <sys/syscall.h>
#include <sys/resource.h>
#include <dirent.h>
#include <sys/wait.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static void fail(const char *step) {
    fprintf(stderr,"NEXUS_VM_INIT_FAILED step=%s errno=%d %s\n",step,errno,strerror(errno));
    fflush(stderr);
    for (;;) pause(); /* kernel deadline is a failure, not a successful boot */
}
static void must_mount(const char *source,const char *target,const char *type,unsigned long flags,const char *data) {
    if (mount(source,target,type,flags,data)) fail(target);
    printf("NEXUS_VM_INIT_MOUNT_OK target=%s source=%s\n",target,source);fflush(stdout);
}
static void wait_block(const char *path) {
    struct stat st;
    for (int i=0;i<200;i++) {
        if (!stat(path,&st)&&S_ISBLK(st.st_mode)) {printf("NEXUS_VM_INIT_BLOCK_OK %s major=%u minor=%u\n",path,major(st.st_rdev),minor(st.st_rdev));fflush(stdout);return;}
        struct timespec delay={0,100000000};nanosleep(&delay,NULL);
    }
    errno=ETIMEDOUT;fail(path);
}
static int cmdline_contains(const char *line,const char *token) {
    size_t len=strlen(token);
    while (*line) {
        while (*line==' '||*line=='\n'||*line=='\t') line++;
        const char *start=line;
        while (*line&&*line!=' '&&*line!='\n'&&*line!='\t') line++;
        if ((size_t)(line-start)==len && !memcmp(start,token,len)) return 1;
    }
    return 0;
}
static int cmdline_has(const char *token) {
    char data[4096]={0};int fd=open("/proc/cmdline",O_RDONLY|O_CLOEXEC);
    if(fd<0) fail("/proc/cmdline");
    ssize_t n=read(fd,data,sizeof(data)-1);close(fd);if(n<0) fail("read cmdline");
    return cmdline_contains(data,token);
}
static int has_handoff(void) {return cmdline_has("nexus.handoff=1");}
/* Report the exact option that a tmpfs mount rejects instead of only the
 * aggregate EINVAL that init prints later. */
static void probe_tmpfs(const char *base) {
    char target[160];
    const char *options[] = {NULL,"size=1m","mode=0755","mode=0755,uid=0,gid=0","mode=0755,uid=0,gid=1000"};
    for (unsigned i=0;i<sizeof(options)/sizeof(*options);i++) {
        snprintf(target,sizeof(target),"%s/tmpfs%u",base,i);
        if (mkdir(target,0755) && errno!=EEXIST) {fprintf(stderr,"NEXUS_TMPFS_PROBE opt=%s mkdir_failed errno=%d\n",options[i]?options[i]:"(none)",errno);continue;}
        int mounted=!mount("tmpfs",target,"tmpfs",MS_NOSUID|MS_NODEV|MS_NOEXEC,options[i]);
        printf("NEXUS_TMPFS_PROBE opt=%s ok=%d errno=%d %s\n",options[i]?options[i]:"(none)",mounted,mounted?0:errno,mounted?"":strerror(errno));
        if (mounted) umount(target);
        fflush(stdout);
    }
}
/* Android's first stage calls setgroups() and capget() before it mounts
 * tmpfs, so report the raw syscall results next to the mount probes. */
static void probe_multiuser(void) {
    gid_t list[8]={0};
    struct { unsigned int version; int pid; } header={0x20080522,0};
    struct { unsigned int effective,permitted,inheritable; } data={0,0,0};
    long results[5];
    results[0]=syscall(39);                       /* getpid */
    results[1]=syscall(102);                      /* getuid */
    results[2]=syscall(115,(long)(sizeof(list)/sizeof(*list)),list);  /* getgroups */
    results[3]=syscall(116,(long)1,list);         /* setgroups */
    results[4]=syscall(125,&header,&data);        /* capget */
    printf("NEXUS_MULTIUSER_PROBE getpid=%ld getuid=%ld getgroups=%ld setgroups=%ld capget=%ld errno=%d %s\n",
           results[0],results[1],results[2],results[3],results[4],errno,strerror(errno));
    fflush(stdout);
}
/* The running kernel's own report, so a config that did not take effect is
 * visible in the boot log rather than inferred from the build directory. */
static void probe_version(void) {
    char buffer[256];int fd=open("/proc/version",O_RDONLY);
    if(fd<0) {printf("NEXUS_VERSION_PROBE unavailable errno=%d\n",errno);return;}
    ssize_t count=read(fd,buffer,sizeof(buffer)-1);close(fd);
    if(count<=0) {printf("NEXUS_VERSION_PROBE empty\n");return;}
    buffer[count]='\0';
    for(char *p=buffer;*p;p++) if(*p=='\n') *p=' ';
    printf("NEXUS_VERSION_PROBE %s\n",buffer);
    fflush(stdout);
}
static void require_dir(const char *p) {
    struct stat st;if(lstat(p,&st)||!S_ISDIR(st.st_mode)) {errno=ENOTDIR;fail(p);}
}
/* The Android-side fatal-signal dumps show every process dying with its
 * stack pointer within one page of the stack VMA bottom, which means the
 * kernel refuses to expand the main stack downward. PID1 is statically
 * linked and shallow, so it survives to report the layout that the dynamic
 * linker never survives to report: its full maps, its RLIMIT_STACK, and
 * whether a forked child can grow its stack through 1024 frames (~4 MiB). */
static int __attribute__((noinline)) stack_sinker(int depth) {
    volatile char frame[4096];
    frame[0]=(char)depth;frame[4095]=(char)depth;
    if(depth<=0) return frame[0]+frame[4095];
    return stack_sinker(depth-1)+1;
}
static void probe_stack_layout(void) {
    FILE *maps=fopen("/proc/self/maps","r");
    if(maps) {
        char line[1024];int count=0;
        printf("NEXUS_PID1_MAPS_BEGIN\n");
        while(fgets(line,sizeof(line),maps)&&count<200) {printf("NEXUS_PID1_MAP %s",line);count++;}
        fclose(maps);
        printf("NEXUS_PID1_MAPS_END lines=%d\n",count);
    } else printf("NEXUS_PID1_MAPS unavailable errno=%d\n",errno);
    struct rlimit rl;
    if(!getrlimit(RLIMIT_STACK,&rl))
        printf("NEXUS_PID1_RLIMIT_STACK cur=%lu max=%lu\n",(unsigned long)rl.rlim_cur,(unsigned long)rl.rlim_max);
    else printf("NEXUS_PID1_RLIMIT_STACK unavailable errno=%d\n",errno);
    {pid_t pid=fork();
     if(pid==0) _exit(stack_sinker(1024)&0xff);
     else if(pid>0) {
        int status=0;waitpid(pid,&status,0);
        printf("NEXUS_PID1_STACK_GROWTH_PROBE status=%d exited=%d exitcode=%d sig=%d\n",
               status,WIFEXITED(status),WIFEXITED(status)?WEXITSTATUS(status):-1,
               WIFSIGNALED(status)?WTERMSIG(status):-1);
     } else printf("NEXUS_PID1_STACK_GROWTH_PROBE fork_failed errno=%d\n",errno);}
}
/* Android-spawned processes die at the stack wall during dynamic linking
 * before any observer inside them can run. PID1 itself is healthy (the
 * 1024-frame probe above passes), so it forks a child that execs the
 * Android dynamically-linked shell and polls /proc/<child>/maps from the
 * outside: the parent survives, the child dies at the wall, and the
 * captured maps show which VMA sits below [stack] in every such process. */
static char child_buffer[262144];
static char child_saved[262144];

/* One fork+exec experiment: the parent captures the child's final maps so a
 * crash carries its own [stack] neighborhood on serial. */
static void run_child_case(const char *label, int stack_mib, int delay_s,
                           const char *path, char *const argv[]) {
    printf("NEXUS_CHILD_CASE %s begin stack_mib=%d delay=%d\n",label,stack_mib,delay_s);
    {pid_t pid=fork();
     if(pid==0) {
        if(delay_s) sleep(delay_s);
        if(stack_mib>=0) {
            struct rlimit rl;
            rl.rlim_cur=(rlim_t)stack_mib*1024*1024;
            rl.rlim_max=RLIM_INFINITY;
            setrlimit(RLIMIT_STACK,&rl);
        }
        execve(path,argv,environ);
        printf("NEXUS_CHILD_CASE %s exec failed errno=%d\n",label,errno);
        _exit(127);
     } else if(pid>0) {
        char pathbuf[64];snprintf(pathbuf,sizeof(pathbuf),"/proc/%d/maps",(int)pid);
        ssize_t saved_len=0;
        int captured=0,status=0;
        for(int i=0;i<20000;i++) {
            int fd=open(pathbuf,O_RDONLY);
            if(fd>=0) {
                ssize_t got=read(fd,child_buffer,sizeof(child_buffer)-1);
                close(fd);
                if(got>0) {
                    memcpy(child_saved,child_buffer,(size_t)got+1);
                    saved_len=got;
                    captured=1;
                }
            }
            if(waitpid(pid,&status,WNOHANG)==pid) break;
            usleep(1000);
        }
        /* A surviving child (e.g. a zygote that will not exit) must not hang
         * PID1: kill it after the bounded observe window. */
        kill(pid,SIGKILL);
        waitpid(pid,&status,0);
        printf("NEXUS_CHILD_CASE %s exit status=%d exited=%d code=%d sig=%d\n",
               label,status,WIFEXITED(status),WIFEXITED(status)?WEXITSTATUS(status):-1,
               WIFSIGNALED(status)?WTERMSIG(status):-1);
        if(captured&&saved_len>0) {
            int lines=0;long offsets[16384];int tail=0;
            for(char *sp=child_saved;*sp;sp++) if(*sp=='\n') {
                lines++;
                if(lines<=16384) offsets[tail++]=sp-child_saved+1;
            }
            int start=0;
            if(lines>44) start=offsets[tail-45>=0?tail-45:0];
            printf("NEXUS_CHILD_CASE_MAPS %s bytes=%zd lines=%d\n",label,saved_len,lines);
            fputs(child_saved+start,stdout);
            printf("NEXUS_CHILD_CASE_MAPS_END %s\n",label);
        } else printf("NEXUS_CHILD_CASE_MAPS %s missed\n",label);
     } else printf("NEXUS_CHILD_CASE %s fork_failed errno=%d\n",label,errno);}
}

static void probe_android_child_layout(void) {
    /* Which interpreters actually exist (this image is debloated): */
    for(const char *p[]={"/system/bin/sh","/system/bin/mksh","/system/bin/toybox",
                         "/system/bin/linker64","/system/bin/bootstrap/linker64",
                         "/system/bin/app_process64","/system/bin/init",NULL},**v=p;*v;v++) {
        errno=0;
        if(access(*v,X_OK)) printf("NEXUS_BIN_CHECK %s absent errno=%d\n",*v,errno);
        else printf("NEXUS_BIN_CHECK %s present\n",*v);
    }
    {char argv_init[]="/system/bin/init";
     char *const argv_init_c[]={argv_init,"-x",(char*)NULL};
     run_child_case("init-default",-1,0,"/system/bin/init",argv_init_c);}
    {char argv_proc[]="/system/bin/app_process64";
     char *const argv_proc_c[]={argv_proc,"/system/bin","--zygote","-xlogo",(char*)NULL};
     run_child_case("app-default",-1,0,"/system/bin/app_process64",argv_proc_c);}
    {char argv_init[]="/system/bin/init";
     char *const argv_init_c[]={argv_init,"-x",(char*)NULL};
     run_child_case("init-64mib",64,0,"/system/bin/init",argv_init_c);}
    {char argv_init[]="/system/bin/init";
     char *const argv_init_c[]={argv_init,(char*)NULL};
     run_child_case("init-noarg",-1,0,"/system/bin/init",argv_init_c);}
    {char argv_proc[]="/system/bin/app_process64";
     char *const argv_proc_c[]={argv_proc,"/system/bin","--zygote","-xlogo",(char*)NULL};
     run_child_case("app-late",-1,12,"/system/bin/app_process64",argv_proc_c);}
    {char argv_init[]="/system/bin/init";
     char *const argv_init_c[]={argv_init,"-x",(char*)NULL};
     run_child_case("init-late",-1,12,"/system/bin/init",argv_init_c);}
}
int main(void) {
    if(getpid()!=1) {fprintf(stderr,"Must run as PID1\n");return 1;}
    setvbuf(stdout,NULL,_IONBF,0);setvbuf(stderr,NULL,_IONBF,0);
    puts("NEXUS_VM_INIT_BEGIN experimental");
    must_mount("proc","/proc","proc",0,NULL);
    must_mount("sysfs","/sys","sysfs",0,NULL);
    must_mount("devtmpfs","/dev","devtmpfs",0,NULL);
    if(mkdir("/dev/pts",0755)&&errno!=EEXIST) fail("mkdir /dev/pts");
    must_mount("devpts","/dev/pts","devpts",0,"newinstance,ptmxmode=0666,mode=0620");
    wait_block("/dev/vda1");wait_block("/dev/vda2");wait_block("/dev/vda3");
    must_mount("/dev/vda1","/newroot","ext4",MS_RDONLY,NULL);
    require_dir("/newroot/vendor");require_dir("/newroot/data");
    must_mount("/dev/vda2","/newroot/vendor","ext4",MS_RDONLY,NULL);
    if (has_handoff() && cmdline_has("nexus.data_mount=unsafe_diagnostic")) {
        /* Disposable COW experiment only: disabling journal barriers risks data
         * loss or corruption. Never use as a release or certification setting. */
        puts("NEXUS_DATA_MOUNT_MODE unsafe_diagnostic noatime,nodiratime,data=ordered,barrier=0");
        must_mount("/dev/vda3","/newroot/data","ext4",MS_NOSUID|MS_NODEV|MS_NOATIME|MS_NODIRATIME,"data=ordered,barrier=0");
    } else {
        puts("NEXUS_DATA_MOUNT_MODE standard");
        must_mount("/dev/vda3","/newroot/data","ext4",MS_NOSUID|MS_NODEV,NULL);
    }
    /* Record what the kernel actually mounted rather than infer from request. */
    FILE *mounts=fopen("/proc/mounts","r");
    if (mounts) {
        char line[1024];while(fgets(line,sizeof(line),mounts))
            if(strstr(line," /newroot/data ")) printf("NEXUS_DATA_MOUNT_ACTUAL %s",line);
        fclose(mounts);
    }
    for(const char *p[] = {"/newroot/dev","/newroot/proc","/newroot/sys","/newroot/apex","/newroot/linkerconfig","/newroot/mnt","/newroot/tmp",NULL},**v=p;*v;v++) require_dir(*v);
    /* /init in this system-as-root image is an absolute symlink. Do not
     * resolve it against the temporary initramfs root. Validate the expected
     * binary directly; kernel resolution of /init occurs after root switch. */
    char target[128];ssize_t link=readlink("/newroot/init",target,sizeof(target)-1);
    if(link<0) fail("readlink /newroot/init");
    target[link]='\0';
    if(strcmp(target,"/system/bin/init")&&strcmp(target,"system/bin/init")) {errno=EINVAL;fail("unexpected /init symlink");}
    if(access("/newroot/system/bin/init",X_OK)) fail("/newroot/system/bin/init");
    probe_multiuser();
    probe_version();
    /* /newroot is the read-only system image; probe where the data partition
     * is actually writable, and in the initramfs rootfs as a fallback. */
    probe_tmpfs("/newroot/data");
    probe_tmpfs("/");
    probe_stack_layout();
    puts("NEXUS_VM_MOUNTS_COMPLETE system=ro vendor=ro data=rw");
    if(!has_handoff()) {
        puts("NEXUS_USERSPACE_READY"); /* Linux mount diagnostic only */
        for (;;) pause();
    }
    must_mount("/proc","/newroot/proc",NULL,MS_MOVE,NULL);
    must_mount("/sys","/newroot/sys",NULL,MS_MOVE,NULL);
    /* Android first-stage creates its own basic device nodes.  Do not pass
     * the populated devtmpfs across the root switch: the Waydroid init
     * reports EEXIST for those nodes.  Its ueventd must coldboot devices in
     * this fresh tmpfs; retaining a devtmpfs would hide that requirement. */
    /* Android first-stage creates its own basic device nodes, so an empty
     * writable /dev is enough. Options are tried in order because a minimal
     * kernel may reject tmpfs mount data outright ("Unknown parameter");
     * moving the existing devtmpfs across root is the last resort. */
    if(!mount("tmpfs","/newroot/dev","tmpfs",MS_NOSUID,NULL))
        puts("NEXUS_VM_INIT_DEV_MOUNT_OK tmpfs");
    else if(!mount("tmpfs","/newroot/dev","tmpfs",MS_NOSUID,"mode=0755"))
        puts("NEXUS_VM_INIT_DEV_MOUNT_OK tmpfs-mode");
    else if(!mount("/dev","/newroot/dev",NULL,MS_MOVE,NULL))
        puts("NEXUS_VM_INIT_DEV_MOUNT_OK devtmpfs-move");
    else
        fprintf(stderr,"NEXUS_VM_INIT_WARN dev mount failed errno=%d %s\n",errno,strerror(errno));
    if(chdir("/newroot")) fail("chdir newroot");
    if(mount(".","/",NULL,MS_MOVE,NULL)) fail("move newroot");
    if(chroot(".")) fail("chroot");
    if(chdir("/")) fail("chdir root");
    /* Repeat the probes inside the switched root: Android's first stage runs
     * here, so a syscall that only fails in this context is visible before it
     * aborts and reboots. */
    {pid_t pid=fork();
     if(pid==0){
        probe_multiuser();
        probe_tmpfs("/data");
        probe_tmpfs("/tmp");
        printf("NEXUS_POSTSWITCH_PROBE uid=%d euid=%d pid=%d\n",(int)getuid(),(int)geteuid(),(int)getpid());
        fflush(stdout);
        _exit(0);
     } else if(pid>0){
        int status=0;waitpid(pid,&status,0);
        printf("NEXUS_POSTSWITCH_PROBE finished status=%d\n",status);
        fflush(stdout);
     }}
    probe_android_child_layout();
    puts("NEXUS_VM_ANDROID_INIT_EXEC /init");
    char *const args[]={"/init",NULL};
    char *const env[]={"PATH=/system/bin:/system/xbin:/vendor/bin",NULL};
    execve("/init",args,env);fail("exec /init");
    return 1;
}
