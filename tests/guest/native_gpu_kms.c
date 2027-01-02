/* Real Linux DRM KMS dumb-buffer fixture; included in native_input_init.c.
 * Keep the KMS file open until the VM stops so the kernel doesn't destroy the
 * framebuffer during the live-input phase. No libdrm userspace library needed.
 */
#include <drm.h>
#include <sys/mman.h>
#include <sys/wait.h>

static int kms_setup(void)
{
    int fd = open("/dev/dri/card0", O_RDWR | O_CLOEXEC);
    if (fd < 0) { perror("KMS open"); return -1; }
    struct drm_mode_card_res res = {0};
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) < 0) { perror("KMS resources counts"); return -1; }
    if (!res.count_connectors || !res.count_crtcs || res.count_connectors > 32 || res.count_crtcs > 32) {
        fprintf(stderr, "KMS invalid counts connectors=%u crtcs=%u\n", res.count_connectors, res.count_crtcs); return -1;
    }
    uint32_t connectors[32] = {0}, crtcs[32] = {0};
    res.connector_id_ptr = (uintptr_t)connectors; res.crtc_id_ptr = (uintptr_t)crtcs;
    res.count_fbs = 0; res.count_encoders = 0;
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) < 0) { perror("KMS resources"); return -1; }
    struct drm_mode_get_connector conn = {0};
    conn.connector_id = connectors[0];
    if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &conn) < 0) { perror("KMS connector counts"); return -1; }
    if (!conn.count_modes || conn.count_modes > 256) { fprintf(stderr, "KMS invalid mode count %u\n", conn.count_modes); return -1; }
    struct drm_mode_modeinfo modes[256] = {{0}};
    conn.modes_ptr = (uintptr_t)modes; conn.count_props = 0; conn.count_encoders = 0;
    if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &conn) < 0) { perror("KMS connector modes"); return -1; }
    size_t selected = conn.count_modes;
    for (size_t n = 0; n < conn.count_modes && n < 256; ++n) {
        if (modes[n].hdisplay == 800 && modes[n].vdisplay == 600) { selected = n; break; }
    }
    if (selected >= conn.count_modes || selected >= 256) { fprintf(stderr, "KMS 800x600 mode not found\n"); return -1; }
    struct drm_mode_create_dumb dumb = {.width=800, .height=600, .bpp=32};
    if (ioctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &dumb) < 0) { perror("KMS create dumb"); return -1; }
    if (dumb.pitch < 3200 || dumb.size < (uint64_t)dumb.pitch * 600 || dumb.size > 64*1024*1024) {
        fprintf(stderr, "KMS invalid buffer size or pitch\n"); return -1;
    }
    struct drm_mode_map_dumb map = {.handle=dumb.handle};
    if (ioctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &map) < 0) { perror("KMS map dumb"); return -1; }
    uint8_t *pixels = mmap(NULL, (size_t)dumb.size, PROT_READ|PROT_WRITE, MAP_SHARED, fd, (off_t)map.offset);
    if (pixels == MAP_FAILED) { perror("KMS mmap"); return -1; }
    for (unsigned y=0; y<600; ++y) for (unsigned x=0; x<800; ++x) {
        size_t at=(size_t)y*dumb.pitch+x*4;
        pixels[at]=(uint8_t)(x*11+y*3);pixels[at+1]=(uint8_t)(x*17+y*7);pixels[at+2]=(uint8_t)(x*23+y*13);pixels[at+3]=0x47;
    }
    size_t last=(size_t)599*dumb.pitch+799*4;
    pixels[last]=0xde;pixels[last+1]=0xad;pixels[last+2]=0xbe;pixels[last+3]=0xef;
    struct drm_mode_fb_cmd fb = {.width=800,.height=600,.pitch=dumb.pitch,.bpp=32,.depth=24,.handle=dumb.handle};
    if (ioctl(fd, DRM_IOCTL_MODE_ADDFB, &fb) < 0) { perror("KMS addfb"); return -1; }
    struct drm_mode_crtc crtc = {.set_connectors_ptr=(uintptr_t)&connectors[0],.count_connectors=1,
                                .crtc_id=crtcs[0],.fb_id=fb.fb_id,.mode_valid=1,.mode=modes[selected]};
    if (ioctl(fd, DRM_IOCTL_MODE_SETCRTC, &crtc) < 0) { perror("KMS setcrtc"); return -1; }
    struct drm_mode_fb_dirty_cmd dirty = {.fb_id=fb.fb_id};
    if (ioctl(fd, DRM_IOCTL_MODE_DIRTYFB, &dirty) < 0) { perror("KMS dirtyfb"); return -1; }
    printf("NEXUS_DRM_KMS_PATTERN_SUBMITTED fb=%u pitch=%u\n",fb.fb_id,dumb.pitch);
    fflush(stdout);tcdrain(STDOUT_FILENO);
    return 0;
}

static int start_kms_worker(void)
{
    int fds[2]; if (pipe(fds) < 0) { perror("KMS pipe"); return -1; }
    pid_t child=fork();
    if (child < 0) { perror("KMS fork"); return -1; }
    if (child == 0) {
        close(fds[0]); char result=kms_setup()==0 ? 'Y' : 'N';
        if (write(fds[1],&result,1)!=1 || result!='Y') _exit(1);
        close(fds[1]); for (;;) pause();
    }
    close(fds[1]);char result=0;ssize_t got;
    do { got=read(fds[0],&result,1); } while (got<0 && errno==EINTR);
    close(fds[0]);
    if (got!=1 || result!='Y') { fprintf(stderr,"KMS worker failed\n");return -1; }
    return 0;
}
