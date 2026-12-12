/* Verify real Linux block IRQ handler counts on APs, not merely host routing. */
#include <ctype.h>
#include <sched.h>
#include <stdlib.h>
#include <sys/io.h>
#include <sys/stat.h>

static int block_interrupts(unsigned *irq, unsigned *cpus, unsigned long long counts[8])
{
    FILE *f=fopen("/proc/interrupts","r");
    if (!f) {perror("open /proc/interrupts");return -1;}
    char line[4096];
    if (!fgets(line,sizeof(line),f)) {fclose(f);return -1;}
    unsigned ncpu=0;char *p=line;
    while ((p=strstr(p,"CPU")) != NULL) {++ncpu;p+=3;}
    if (!ncpu || ncpu>8) {fclose(f);return -1;}
    while (fgets(line,sizeof(line),f)) {
        if (!strstr(line,"virtio0")) continue;
        p=line;while (isspace((unsigned char)*p)) ++p;
        char *end;unsigned long number=strtoul(p,&end,10);
        if (end==p || *end!=':') continue;
        p=end+1;
        for (unsigned n=0;n<ncpu;++n) {
            while (isspace((unsigned char)*p)) ++p;
            counts[n]=strtoull(p,&end,10);if (end==p) {fclose(f);return -1;}p=end;
        }
        printf("NEXUS_BLOCK_IRQ_LINE %s",line);fflush(stdout);
        fclose(f);*irq=(unsigned)number;*cpus=ncpu;return 0;
    }
    fclose(f);fprintf(stderr,"virtio0 not found in /proc/interrupts\n");return -1;
}

static int test_ap_block_irqs(void)
{
    if (mkdir("/proc",0555)<0 && errno!=EEXIST) {perror("mkdir proc");return -1;}
    if (mount("proc","/proc","proc",0,NULL)<0 && errno!=EBUSY) {perror("mount proc");return -1;}
    if (ioperm(0x21,1,1)<0 || ioperm(0xa1,1,1)<0) {perror("PIC ioperm");return -1;}
    outb(0xff,0x21);outb(0xff,0xa1);
    if (inb(0x21)!=0xff || inb(0xa1)!=0xff) {fprintf(stderr,"PIC masks failed\n");return -1;}
    unsigned irq=0,cpus=0;unsigned long long before[8]={0},after[8]={0};
    if (block_interrupts(&irq,&cpus,before)<0 || irq!=5) {fprintf(stderr,"unexpected block IRQ %u\n",irq);return -1;}
    printf("NEXUS_PIC_MASKED master=ff slave=ff cpus=%u\n",cpus);fflush(stdout);
    cpu_set_t affinity;CPU_ZERO(&affinity);CPU_SET(0,&affinity);
    if (sched_setaffinity(0,sizeof(affinity),&affinity)<0) {perror("pin IRQ issuer to BSP");return -1;}
    int disk=open("/dev/vda",O_RDONLY|O_DIRECT|O_CLOEXEC);
    if (disk<0) {perror("open direct block");return -1;}
    void *buffer=NULL;if (posix_memalign(&buffer,4096,4096)!=0) {close(disk);return -1;}
    for (unsigned cpu=0;cpu<cpus;++cpu) {
        char path[128],value[32];snprintf(path,sizeof(path),"/proc/irq/%u/smp_affinity_list",irq);
        int fd=open(path,O_WRONLY|O_CLOEXEC);if (fd<0) {perror("open IRQ affinity");goto fail;}
        int len=snprintf(value,sizeof(value),"%u\n",cpu);
        if (write(fd,value,(size_t)len)!=len) {perror("set IRQ affinity");close(fd);goto fail;}close(fd);
        // Linux may defer affinity migration until the next IRQ handler. A
        // read after the write drives that transition; only sample the test
        // counters once the effective mask is actually the requested CPU.
        int migrated=0;
        for (unsigned attempt=0;attempt<8;++attempt) {
            if (pread(disk,buffer,4096,(off_t)(4096*(cpu*16+attempt)))!=4096) {perror("IRQ migration read");goto fail;}
            snprintf(path,sizeof(path),"/proc/irq/%u/effective_affinity_list",irq);
            fd=open(path,O_RDONLY|O_CLOEXEC);if (fd<0) {perror("open effective IRQ affinity");goto fail;}
            ssize_t got=read(fd,value,sizeof(value)-1);close(fd);
            if (got<=0) {perror("read effective IRQ affinity");goto fail;}
            value[got]=0;char *end;unsigned long effective=strtoul(value,&end,10);
            if (end==value || (*end!='\n' && *end!='\0')) {fprintf(stderr,"invalid effective IRQ affinity: %s\n",value);goto fail;}
            if (effective==cpu) {migrated=1;break;}
        }
        if (!migrated) {fprintf(stderr,"IRQ affinity migration did not reach CPU%u: %s\n",cpu,value);goto fail;}
        printf("NEXUS_IRQ_AFFINITY_EFFECTIVE irq=%u cpu=%u\n",irq,cpu);fflush(stdout);
        if (block_interrupts(&irq,&cpus,before)<0) goto fail;
        for (unsigned n=0;n<4;++n) {
            if (pread(disk,buffer,4096,(off_t)(4096*(cpu*4+n)))!=4096) {perror("direct block read");goto fail;}
        }
        unsigned read_irq=0,read_cpus=0;
        if (block_interrupts(&read_irq,&read_cpus,after)<0 || read_irq!=irq || read_cpus!=cpus ||
            after[cpu]<before[cpu] || after[cpu]-before[cpu]<2 || inb(0x21)!=0xff || inb(0xa1)!=0xff) {
            fprintf(stderr,"AP IRQ missing or PIC unmasked cpu=%u before=%llu after=%llu\n",cpu,before[cpu],after[cpu]);goto fail;
        }
        printf("NEXUS_CPU_BLOCK_IRQ_OK irq=%u cpu=%u before=%llu after=%llu pic=ffff\n",irq,cpu,before[cpu],after[cpu]);
        fflush(stdout);tcdrain(STDOUT_FILENO);
    }
    free(buffer);close(disk);return 0;
fail:
    free(buffer);close(disk);return -1;
}
