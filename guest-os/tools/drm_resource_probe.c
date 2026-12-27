/* Disposable VM DRM resource inspection plus a bounded display pre-activation
 * experiment (--modeset-once). Opening a primary node can implicitly acquire
 * DRM master if none exists. DRM UAPI types and ioctls are from the system's
 * libdrm development headers. SET_CLIENT_CAP is per-open-file state, not a
 * global display configuration.
 */
#include <drm.h>
#include <drm_fourcc.h>
#include <drm_mode.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define MAX_OBJECTS 128
#define PTR(a) ((uint64_t)(uintptr_t)(a))

static void caps(int fd, uint64_t cap, const char *name) {
    struct drm_set_client_cap req = {.capability=cap,.value=1};
    errno=0; int rc=ioctl(fd,DRM_IOCTL_SET_CLIENT_CAP,&req);
    printf("NEXUS_DRM_PROBE_CAP %s rc=%d errno=%d\n",name,rc,errno);
}
static void plane_type(int fd, uint32_t id) {
    uint32_t ids[MAX_OBJECTS]={0};uint64_t values[MAX_OBJECTS]={0};
    struct drm_mode_obj_get_properties obj={.obj_id=id,.obj_type=DRM_MODE_OBJECT_PLANE,
        .props_ptr=PTR(ids),.prop_values_ptr=PTR(values),.count_props=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_OBJ_GETPROPERTIES,&obj)<0) {
        printf("NEXUS_DRM_PROBE_PLANE_PROPERTIES id=%u errno=%d\n",id,errno);return;
    }
    uint32_t n=obj.count_props<MAX_OBJECTS?obj.count_props:MAX_OBJECTS;
    for (uint32_t i=0;i<n;i++) {
        struct drm_mode_get_property p={.prop_id=ids[i]};
        if (ioctl(fd,DRM_IOCTL_MODE_GETPROPERTY,&p)==0 && strncmp(p.name,"type",sizeof(p.name))==0)
            printf("NEXUS_DRM_PROBE_PLANE_TYPE id=%u value=%" PRIu64 "\n",id,(uint64_t)values[i]);
    }
}
static int render_dumb_probe(void) {
    const char *node="/dev/dri/renderD128";
    int fd=open(node,O_RDWR|O_CLOEXEC);
    if (fd<0) {int error=errno;printf("NEXUS_RENDER_DUMB_OPEN node=%s rc=-1 errno=%d message=%s\n",node,error,strerror(error));return 1;}
    struct drm_mode_create_dumb request={.width=16,.height=16,.bpp=32};
    errno=0;
    int rc=ioctl(fd,DRM_IOCTL_MODE_CREATE_DUMB,&request);
    int error=rc<0?errno:0;
    printf("NEXUS_RENDER_DUMB_CREATE node=%s width=16 height=16 bpp=32 rc=%d errno=%d message=%s handle=%u pitch=%u size=%" PRIu64 "\n",
           node,rc,error,strerror(error),request.handle,request.pitch,(uint64_t)request.size);
    if (rc==0) {
        struct drm_mode_destroy_dumb destroy={.handle=request.handle};
        errno=0;int drc=ioctl(fd,DRM_IOCTL_MODE_DESTROY_DUMB,&destroy);int derr=drc<0?errno:0;
        printf("NEXUS_RENDER_DUMB_DESTROY rc=%d errno=%d message=%s\n",drc,derr,strerror(derr));
    }
    close(fd);return 0;
}
int master_matrix_probe(void) {
    /* Reproduce the composer's master acquisition exactly: open card0 more
     * than once, claim master on each fd in turn, and hand over between
     * fds. EBUSY on the second fd while the first holds master is the
     * self-contention signature; EPERM without root is a privilege gate.
     * Step rc values land in one line each so a single serial/inspection
     * read answers every master hypothesis at once. */
    int fd1=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if (fd1<0) {int error=errno;printf("NEXUS_MASTER_MATRIX_OPEN1 rc=-1 errno=%d message=%s\n",error,strerror(error));return 1;}
    int uid=getuid();
    printf("NEXUS_MASTER_MATRIX uid=%d\n",uid);
    errno=0;int s1=ioctl(fd1,DRM_IOCTL_SET_MASTER,0);
    printf("NEXUS_MASTER_MATRIX_SET1 fd=1 rc=%d errno=%d message=%s\n",s1,s1<0?errno:0,strerror(s1<0?errno:0));
    int fd2=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if (fd2<0) {int error=errno;printf("NEXUS_MASTER_MATRIX_OPEN2 rc=-1 errno=%d message=%s\n",error,strerror(error));close(fd1);return 1;}
    errno=0;int s2=ioctl(fd2,DRM_IOCTL_SET_MASTER,0);
    printf("NEXUS_MASTER_MATRIX_SET2 fd=2 rc=%d errno=%d message=%s\n",s2,s2<0?errno:0,strerror(s2<0?errno:0));
    if (s1==0) {
        errno=0;int d1=ioctl(fd1,DRM_IOCTL_DROP_MASTER,0);
        printf("NEXUS_MASTER_MATRIX_DROP1 fd=1 rc=%d errno=%d message=%s\n",d1,d1<0?errno:0,strerror(d1<0?errno:0));
        errno=0;int s3=ioctl(fd2,DRM_IOCTL_SET_MASTER,0);
        printf("NEXUS_MASTER_MATRIX_SET3 fd=2-after-handover rc=%d errno=%d message=%s\n",s3,s3<0?errno:0,strerror(s3<0?errno:0));
        if (s3==0) {errno=0;int d2=ioctl(fd2,DRM_IOCTL_DROP_MASTER,0);
            printf("NEXUS_MASTER_MATRIX_DROP2 fd=2 rc=%d errno=%d message=%s\n",d2,d2<0?errno:0,strerror(d2<0?errno:0));}
    } else if (s2==0) {
        errno=0;int d2=ioctl(fd2,DRM_IOCTL_DROP_MASTER,0);
        printf("NEXUS_MASTER_MATRIX_DROP2 fd=2 rc=%d errno=%d message=%s\n",d2,d2<0?errno:0,strerror(d2<0?errno:0));
    }
    close(fd2);close(fd1);return 0;
}
/* Look up the property id that belongs to a KMS object, or 0 when absent. */
static uint32_t prop_id_of(int fd, uint32_t obj_id, uint32_t obj_type, const char *want) {
    uint32_t ids[MAX_OBJECTS]={0};uint64_t values[MAX_OBJECTS]={0};
    struct drm_mode_obj_get_properties query={.obj_id=obj_id,.obj_type=obj_type,
        .props_ptr=PTR(ids),.prop_values_ptr=PTR(values),.count_props=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_OBJ_GETPROPERTIES,&query)<0) return 0;
    uint32_t n=query.count_props<MAX_OBJECTS?query.count_props:MAX_OBJECTS;
    for (uint32_t i=0;i<n;i++) {
        struct drm_mode_get_property p={.prop_id=ids[i]};
        if (ioctl(fd,DRM_IOCTL_MODE_GETPROPERTY,&p)==0 && strncmp(p.name,want,sizeof(p.name))==0)
            return ids[i];
    }
    return 0;
}
/* Value of a named property (plane "type", for instance), or UINT64_MAX. */
static uint64_t prop_value_of(int fd, uint32_t obj_id, uint32_t obj_type, const char *want) {
    uint32_t ids[MAX_OBJECTS]={0};uint64_t values[MAX_OBJECTS]={0};
    struct drm_mode_obj_get_properties query={.obj_id=obj_id,.obj_type=obj_type,
        .props_ptr=PTR(ids),.prop_values_ptr=PTR(values),.count_props=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_OBJ_GETPROPERTIES,&query)<0) return UINT64_MAX;
    uint32_t n=query.count_props<MAX_OBJECTS?query.count_props:MAX_OBJECTS;
    for (uint32_t i=0;i<n;i++) {
        struct drm_mode_get_property p={.prop_id=ids[i]};
        if (ioctl(fd,DRM_IOCTL_MODE_GETPROPERTY,&p)==0 && strncmp(p.name,want,sizeof(p.name))==0)
            return values[i];
    }
    return UINT64_MAX;
}
/* One DPMS-on commit with no framebuffer: crtc ACTIVE=1 plus the mode
 * blob and the connector binding, all planes untouched. A crtc that is active
 * but blank is a legal atomic state, and it is exactly the missing first
 * commit of the boot: the composer applies power mode only inside its next
 * present, the present needs a frame, and the frame needs the vsync that an
 * inactive crtc never produces. Activating the crtc once, before the composer
 * claims master, starts the vblank timer so the composer's vsync thread, the
 * framework's Choreographer, and the first real frame all unblock. The
 * fallback path, only when the blank commit is rejected, attaches a zeroed
 * dumb framebuffer on the primary plane: black scanout, but a real scanout
 * the composer can replace later. Master is dropped before exit; the file
 * descriptor stays open for the life of the process because a kernel may
 * reset crtc state when a master-carrying fd closes. */
static int modeset_once_probe(void) {
    const char *node="/dev/dri/card0";
    int fd=open(node,O_RDWR|O_CLOEXEC);
    if (fd<0) {int error=errno;printf("NEXUS_PREACTIVATE_OPEN rc=-1 errno=%d message=%s\n",error,strerror(error));return 1;}
    printf("NEXUS_PREACTIVATE_OPEN ok pid=%d uid=%d\n",getpid(),getuid());
    struct drm_set_client_cap atomic_cap={.capability=DRM_CLIENT_CAP_ATOMIC,.value=1};
    errno=0;int arc=ioctl(fd,DRM_IOCTL_SET_CLIENT_CAP,&atomic_cap);
    printf("NEXUS_PREACTIVATE_ATOMIC_CAP rc=%d errno=%d\n",arc,arc<0?errno:0);
    uint32_t crtcs[MAX_OBJECTS]={0}, encoders[MAX_OBJECTS]={0}, connectors[MAX_OBJECTS]={0};
    struct drm_mode_card_res res={.crtc_id_ptr=PTR(crtcs),.encoder_id_ptr=PTR(encoders),
        .connector_id_ptr=PTR(connectors),.count_crtcs=MAX_OBJECTS,
        .count_encoders=MAX_OBJECTS,.count_connectors=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_GETRESOURCES,&res)<0) {
        printf("NEXUS_PREACTIVATE_RESOURCES errno=%d\n",errno);close(fd);return 1;
    }
    printf("NEXUS_PREACTIVATE_RESOURCES crtcs=%u encoders=%u connectors=%u\n",res.count_crtcs,res.count_encoders,res.count_connectors);
    uint32_t connector_id=0,crtc_id=0;struct drm_mode_modeinfo mode;int have_mode=0;
    for (uint32_t i=0;i<res.count_connectors && i<MAX_OBJECTS && !connector_id;i++) {
        uint32_t ces[MAX_OBJECTS]={0};struct drm_mode_modeinfo modes[MAX_OBJECTS]={0};
        struct drm_mode_get_connector c={.connector_id=connectors[i],.encoders_ptr=PTR(ces),
            .count_encoders=MAX_OBJECTS,.modes_ptr=PTR(modes),.count_modes=MAX_OBJECTS};
        if (ioctl(fd,DRM_IOCTL_MODE_GETCONNECTOR,&c)<0) continue;
        printf("NEXUS_PREACTIVATE_CONNECTOR id=%u type=%u type_id=%u connection=%u encoder=%u modes=%u\n",
            connectors[i],c.connector_type,c.connector_type_id,c.connection,c.encoder_id,c.count_modes);
        /* connection 1 is Connected (xf86drmMode.h's drmModeConnection; the
         * UAPI header does not name it and the build compiles without
         * libdrm's convenience header). */
        if (c.connection!=1 || c.count_modes==0) continue;
        for (uint32_t j=0;j<c.count_modes && j<MAX_OBJECTS;j++) {
            if (modes[j].type & DRM_MODE_TYPE_USERDEF) {mode=modes[j];have_mode=1;break;}
        }
        if (!have_mode) for (uint32_t j=0;j<c.count_modes && j<MAX_OBJECTS;j++) {
            if (modes[j].type & DRM_MODE_TYPE_PREFERRED) {mode=modes[j];have_mode=1;break;}
        }
        if (!have_mode) {mode=modes[0];have_mode=1;}
        connector_id=connectors[i];
        if (c.encoder_id) {
            struct drm_mode_get_encoder e={.encoder_id=c.encoder_id};
            if (ioctl(fd,DRM_IOCTL_MODE_GETENCODER,&e)==0 && e.crtc_id) crtc_id=e.crtc_id;
        }
        if (!crtc_id && res.count_crtcs>0) crtc_id=crtcs[0];
    }
    if (!connector_id || !have_mode || !crtc_id) {
        printf("NEXUS_PREACTIVATE_NO_DISPLAY connector_id=%u crtc_id=%u have_mode=%d\n",connector_id,crtc_id,have_mode);
        ioctl(fd,DRM_IOCTL_DROP_MASTER,0);close(fd);return 3;
    }
    printf("NEXUS_PREACTIVATE_TARGET connector=%u crtc=%u mode=%.32s size=%ux%u refresh=%u\n",
        connector_id,crtc_id,mode.name,mode.hdisplay,mode.vdisplay,mode.vrefresh);
    /* Master is claimed only now, after the multi-second resource dump, and
     * held only across the blob and the two commit attempts: boot DY18
     * recorded the composer's 300 drmSetMaster attempts (1.1 s window at
     * ~+45 s) all EBUSY against this probe's earlier hold, after which the
     * composer fell back to a masterless null-display permanently. The
     * master window must be milliseconds, not seconds. */
    errno=0;int m=ioctl(fd,DRM_IOCTL_SET_MASTER,0);
    printf("NEXUS_PREACTIVATE_SET_MASTER rc=%d errno=%d message=%s\n",m,m<0?errno:0,strerror(m<0?errno:0));
    if (m!=0) {close(fd);return 2;}
    struct drm_mode_create_blob cb={.data=PTR(&mode),.length=(uint32_t)sizeof(mode)};
    errno=0;int brc=ioctl(fd,DRM_IOCTL_MODE_CREATEPROPBLOB,&cb);
    printf("NEXUS_PREACTIVATE_BLOB rc=%d errno=%d blob_id=%u\n",brc,brc<0?errno:0,brc==0?cb.blob_id:0);
    if (brc!=0) {ioctl(fd,DRM_IOCTL_DROP_MASTER,0);close(fd);return 4;}
    uint32_t a_active=prop_id_of(fd,crtc_id,DRM_MODE_OBJECT_CRTC,"ACTIVE");
    uint32_t a_mode=prop_id_of(fd,crtc_id,DRM_MODE_OBJECT_CRTC,"MODE_ID");
    uint32_t c_crtc=prop_id_of(fd,connector_id,DRM_MODE_OBJECT_CONNECTOR,"CRTC_ID");
    printf("NEXUS_PREACTIVATE_PROPS crtc_active=%u crtc_mode_id=%u connector_crtc_id=%u\n",a_active,a_mode,c_crtc);
    if (!a_active||!a_mode||!c_crtc) {
        printf("NEXUS_PREACTIVATE_PROPS_MISSING\n");
        struct drm_mode_destroy_blob db={.blob_id=cb.blob_id};ioctl(fd,DRM_IOCTL_MODE_DESTROYPROPBLOB,&db);
        ioctl(fd,DRM_IOCTL_DROP_MASTER,0);close(fd);return 5;
    }
    /* The composer's DRM init refuses an active crtc that carries no
     * framebuffer (boot DY11: the blank commit succeeded and the crtc read
     * back active with fb=0, but the composer never attached its pipeline,
     * the SF gate starved, and every system_server wedged in LightsService
     * waiting for the SurfaceFlinger service). Attach a zeroed dumb
     * framebuffer on the primary plane so the pre-activated state is the
     * exact shape of a normal active display; fall back to the blank-only
     * commit when the plane attach is rejected. The buffer stays black, so
     * the scanout evidence gate still reports only real content. */
    struct drm_mode_create_dumb dumb={.width=mode.hdisplay,.height=mode.vdisplay,.bpp=32};
    errno=0;int drc=ioctl(fd,DRM_IOCTL_MODE_CREATE_DUMB,&dumb);
    printf("NEXUS_PREACTIVATE_DUMB rc=%d errno=%d handle=%u pitch=%u\n",drc,drc<0?errno:0,drc==0?dumb.handle:0,dumb.pitch);
    int fb_attached=0;
    struct drm_mode_fb_cmd2 fb={.width=mode.hdisplay,.height=mode.vdisplay,
        .pixel_format=DRM_FORMAT_XRGB8888,.handles={dumb.handle,dumb.handle,dumb.handle,dumb.handle},
        .pitches={dumb.pitch,dumb.pitch,dumb.pitch,dumb.pitch}};
    if (drc==0) {
        uint32_t plane_id=0;
        uint32_t planes[MAX_OBJECTS]={0};
        struct drm_mode_get_plane_res pr={.plane_id_ptr=PTR(planes),.count_planes=MAX_OBJECTS};
        if (ioctl(fd,DRM_IOCTL_MODE_GETPLANERESOURCES,&pr)==0) {
            for (uint32_t i=0;i<pr.count_planes && i<MAX_OBJECTS;i++) {
                struct drm_mode_get_plane p={.plane_id=planes[i],.format_type_ptr=PTR((uint32_t[MAX_OBJECTS]){0}),.count_format_types=MAX_OBJECTS};
                if (ioctl(fd,DRM_IOCTL_MODE_GETPLANE,&p)==0) {
                    uint64_t t=prop_value_of(fd,planes[i],DRM_MODE_OBJECT_PLANE,"type");
                    /* 1 is Primary in xf86drmMode.h's drmModePlaneType
                     * (Overlay 0, Primary 1, Cursor 2); the UAPI header
                     * does not name the enum. */
                    if (t==1) {plane_id=planes[i];break;}
                }
            }
        }
        printf("NEXUS_PREACTIVATE_PRIMARY_PLANE id=%u\n",plane_id);
        if (plane_id) {
            struct drm_mode_map_dumb map={.handle=dumb.handle};
            if (ioctl(fd,DRM_IOCTL_MODE_MAP_DUMB,&map)==0) {
                void *mem=mmap(NULL,(size_t)dumb.size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,(__off_t)map.offset);
                if (mem!=MAP_FAILED) {memset(mem,0,(size_t)dumb.size);munmap(mem,(size_t)dumb.size);
                    printf("NEXUS_PREACTIVATE_DUMB_FILLED zeroed\n");}
                else printf("NEXUS_PREACTIVATE_MMAP errno=%d\n",errno);
            } else printf("NEXUS_PREACTIVATE_MAP errno=%d\n",errno);
            errno=0;int frc=ioctl(fd,DRM_IOCTL_MODE_ADDFB2,&fb);
            printf("NEXUS_PREACTIVATE_ADDFB2 rc=%d errno=%d fb_id=%u\n",frc,frc<0?errno:0,frc==0?fb.fb_id:0);
            if (frc==0) {
                uint32_t p_fb=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"FB_ID");
                uint32_t p_crtc=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"CRTC_ID");
                uint32_t p_srcx=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"SRC_X");
                uint32_t p_srcy=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"SRC_Y");
                uint32_t p_srcw=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"SRC_W");
                uint32_t p_srch=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"SRC_H");
                uint32_t p_crx=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"CRTC_X");
                uint32_t p_cry=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"CRTC_Y");
                uint32_t p_crw=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"CRTC_W");
                uint32_t p_crth=prop_id_of(fd,plane_id,DRM_MODE_OBJECT_PLANE,"CRTC_H");
                uint32_t c_crtc2=prop_id_of(fd,connector_id,DRM_MODE_OBJECT_CONNECTOR,"CRTC_ID");
                printf("NEXUS_PREACTIVATE_PLANE_PROPS fb=%u crtc=%u src=%u/%u/%u/%u dst=%u/%u/%u/%u conn_crtc=%u\n",
                    p_fb,p_crtc,p_srcx,p_srcy,p_srcw,p_srch,p_crx,p_cry,p_crw,p_crth,c_crtc2);
                if (p_fb&&p_crtc&&p_srcx&&p_srcy&&p_srcw&&p_srch&&p_crx&&p_cry&&p_crw&&p_crth&&c_crtc2&&a_active&&a_mode) {
                    uint32_t objs2[3]={plane_id,crtc_id,connector_id};
                    uint32_t counts2[3]={8,2,1};
                    uint32_t props2[11]={p_fb,p_crtc,p_srcx,p_srcy,p_srcw,p_srch,p_crx,p_cry,
                        a_active,a_mode,c_crtc2};
                    uint64_t values2[11]={fb.fb_id,(uint64_t)crtc_id,0,0,
                        (uint64_t)mode.hdisplay<<16,(uint64_t)mode.vdisplay<<16,0,0,
                        1,(uint64_t)cb.blob_id,(uint64_t)crtc_id};
                    struct drm_mode_atomic commit2={.flags=DRM_MODE_ATOMIC_ALLOW_MODESET,.count_objs=3,
                        .objs_ptr=PTR(objs2),.count_props_ptr=PTR(counts2),.props_ptr=PTR(props2),
                        .prop_values_ptr=PTR(values2),.reserved=0,.user_data=0};
                    errno=0;int rc2=ioctl(fd,DRM_IOCTL_MODE_ATOMIC,&commit2);
                    int error2=rc2<0?errno:0;
                    printf("NEXUS_PREACTIVATE_COMMIT dumbfb plane=%u fb=%u rc=%d errno=%d message=%s\n",
                        plane_id,fb.fb_id,rc2,error2,strerror(error2));
                    fb_attached=rc2==0;
                    if (rc2!=0) {
                        /* The atomic path was rejected; the legacy SETCRTC
                         * helpers are the other route to the same active
                         * state and are worth one bounded attempt. */
                        struct drm_mode_crtc legacy={.crtc_id=crtc_id,.fb_id=fb.fb_id,
                            .x=0,.y=0,.mode_valid=1,.mode=mode,
                            .set_connectors_ptr=PTR(&connector_id),.count_connectors=1};
                        errno=0;int lrc=ioctl(fd,DRM_IOCTL_MODE_SETCRTC,&legacy);
                        int lerror=lrc<0?errno:0;
                        printf("NEXUS_PREACTIVATE_LEGACY_SETCRTC crtc=%u fb=%u rc=%d errno=%d message=%s\n",
                            crtc_id,fb.fb_id,lrc,lerror,strerror(lerror));
                        fb_attached=lrc==0;
                    }
                }
            }
        }
    }
    if (!fb_attached) {
        uint32_t objs[2]={crtc_id,connector_id};
        uint32_t counts[2]={2,1};
        uint32_t props[3]={a_active,a_mode,c_crtc};
        uint64_t values[3]={1,(uint64_t)cb.blob_id,(uint64_t)crtc_id};
        struct drm_mode_atomic commit={.flags=DRM_MODE_ATOMIC_ALLOW_MODESET,.count_objs=2,
            .objs_ptr=PTR(objs),.count_props_ptr=PTR(counts),.props_ptr=PTR(props),
            .prop_values_ptr=PTR(values),.reserved=0,.user_data=0};
        errno=0;int rc=ioctl(fd,DRM_IOCTL_MODE_ATOMIC,&commit);
        int error=rc<0?errno:0;
        printf("NEXUS_PREACTIVATE_COMMIT blank connector=%u crtc=%u rc=%d errno=%d message=%s\n",
            connector_id,crtc_id,rc,error,strerror(error));
    }
    struct drm_mode_crtc after={.crtc_id=crtc_id};
    errno=0;int grc=ioctl(fd,DRM_IOCTL_MODE_GETCRTC,&after);
    printf("NEXUS_PREACTIVATE_READBACK crtc=%u rc=%d mode_valid=%u fb=%u\n",
        crtc_id,grc,grc==0?after.mode_valid:0,grc==0?after.fb_id:0);
    struct drm_mode_destroy_blob db={.blob_id=cb.blob_id};
    errno=0;ioctl(fd,DRM_IOCTL_MODE_DESTROYPROPBLOB,&db);
    errno=0;int d=ioctl(fd,DRM_IOCTL_DROP_MASTER,0);
    printf("NEXUS_PREACTIVATE_DROP_MASTER rc=%d errno=%d message=%s\n",d,d<0?errno:0,strerror(d<0?errno:0));
    /* Keep the descriptor open for the life of the process: closing an fd that
     * carried master can reset crtc state, and the point is a display that
     * stays active until the composer's own commits take over. */
    printf("NEXUS_PREACTIVATE_HOLD fd=%d\n",fd);
    for (;;) {sleep(3600);}
    return 0;
}
int main(int argc, char **argv) {
    setvbuf(stdout,NULL,_IONBF,0);
    if (argc==2 && strcmp(argv[1],"--render-dumb")==0) return render_dumb_probe();
    if (argc==2 && strcmp(argv[1],"--master-matrix")==0) return master_matrix_probe();
    if (argc==2 && strcmp(argv[1],"--modeset-once")==0) return modeset_once_probe();
    int claim_master=1;
    if (argc==2 && strcmp(argv[1],"--no-master")==0) claim_master=0;
    else if (argc!=1) {fprintf(stderr,"unknown probe mode\n");return 2;}
    int fd=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if (fd<0) {printf("NEXUS_DRM_PROBE_OPEN errno=%d\n",errno);return 1;}
    puts("NEXUS_DRM_PROBE_OPEN ok");
    /* Master is the whole composer question: who may claim it, and what the
     * kernel answers when nobody else should have it. The probe runs at
     * post-fs-data, before the composer, allocator, or SurfaceFlinger start,
     * so a failure here is the kernel's own answer, not a userspace race.
     * Boot DY18 recorded the composer's 300 drmSetMaster attempts falling
     * inside this probe's multi-second resource dump under --no-master's
     * predecessor: the composer retried for 1.1 s, gave up, and fell back
     * to a masterless null-display for the rest of the boot. The default
     * dump therefore runs masterless (--no-master semantics, kept as the
     * only mode the early block calls), leaving the master race to the
     * composer; --master-matrix still answers the master question in
     * isolation, on demand. */
    if (claim_master) {
        errno=0;
        int mrc=ioctl(fd,DRM_IOCTL_SET_MASTER,0);
        int merr=mrc<0?errno:0;
        printf("NEXUS_DRM_PROBE_SET_MASTER rc=%d errno=%d message=%s\n",mrc,merr,strerror(merr));
        if (mrc==0) {
            errno=0;
            int drc=ioctl(fd,DRM_IOCTL_DROP_MASTER,0);
            printf("NEXUS_DRM_PROBE_DROP_MASTER rc=%d errno=%d message=%s\n",drc,drc<0?errno:0,strerror(drc<0?errno:0));
        }
    }
    caps(fd,DRM_CLIENT_CAP_UNIVERSAL_PLANES,"UNIVERSAL_PLANES");
    caps(fd,DRM_CLIENT_CAP_ATOMIC,"ATOMIC");
    uint32_t crtcs[MAX_OBJECTS]={0}, encoders[MAX_OBJECTS]={0}, connectors[MAX_OBJECTS]={0};
    struct drm_mode_card_res res={.crtc_id_ptr=PTR(crtcs),.encoder_id_ptr=PTR(encoders),
        .connector_id_ptr=PTR(connectors),.count_crtcs=MAX_OBJECTS,
        .count_encoders=MAX_OBJECTS,.count_connectors=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_GETRESOURCES,&res)<0) {
        printf("NEXUS_DRM_PROBE_RESOURCES errno=%d\n",errno);close(fd);return 1;
    }
    printf("NEXUS_DRM_PROBE_RESOURCES crtcs=%u encoders=%u connectors=%u\n",res.count_crtcs,res.count_encoders,res.count_connectors);
    for (uint32_t i=0;i<res.count_crtcs && i<MAX_OBJECTS;i++) {
        struct drm_mode_crtc c={.crtc_id=crtcs[i]};int rc=ioctl(fd,DRM_IOCTL_MODE_GETCRTC,&c);
        printf("NEXUS_DRM_PROBE_CRTC index=%u id=%u rc=%d errno=%d mode_valid=%u fb=%u\n",i,crtcs[i],rc,rc<0?errno:0,c.mode_valid,c.fb_id);
        if (rc==0 && c.mode_valid)
            printf("NEXUS_DRM_PROBE_ACTIVE_MODE crtc=%u name=%.32s size=%ux%u refresh=%u clock_khz=%u htotal=%u vtotal=%u flags=0x%x\n",
                c.crtc_id,c.mode.name,c.mode.hdisplay,c.mode.vdisplay,c.mode.vrefresh,c.mode.clock,c.mode.htotal,c.mode.vtotal,c.mode.flags);
        if (rc==0 && c.fb_id) {
            struct drm_mode_fb_cmd2 fb={.fb_id=c.fb_id};
            int frc=ioctl(fd,DRM_IOCTL_MODE_GETFB2,&fb);
            printf("NEXUS_DRM_PROBE_ACTIVE_FB id=%u rc=%d errno=%d size=%ux%u fourcc=0x%08x pitch=%u flags=0x%x modifier=0x%" PRIx64 "\n",
                c.fb_id,frc,frc<0?errno:0,fb.width,fb.height,fb.pixel_format,fb.pitches[0],fb.flags,(uint64_t)fb.modifier[0]);
        }
    }
    for (uint32_t i=0;i<res.count_encoders && i<MAX_OBJECTS;i++) {
        struct drm_mode_get_encoder e={.encoder_id=encoders[i]};int rc=ioctl(fd,DRM_IOCTL_MODE_GETENCODER,&e);
        printf("NEXUS_DRM_PROBE_ENCODER id=%u rc=%d errno=%d type=%u crtc=%u possible_crtcs=0x%x\n",encoders[i],rc,rc<0?errno:0,e.encoder_type,e.crtc_id,e.possible_crtcs);
    }
    for (uint32_t i=0;i<res.count_connectors && i<MAX_OBJECTS;i++) {
        uint32_t ce[MAX_OBJECTS]={0};struct drm_mode_modeinfo modes[MAX_OBJECTS]={0};
        struct drm_mode_get_connector c={.connector_id=connectors[i],.encoders_ptr=PTR(ce),.count_encoders=MAX_OBJECTS,
            .modes_ptr=PTR(modes),.count_modes=MAX_OBJECTS};
        int rc=ioctl(fd,DRM_IOCTL_MODE_GETCONNECTOR,&c);
        printf("NEXUS_DRM_PROBE_CONNECTOR id=%u rc=%d errno=%d type=%u type_id=%u connection=%u encoder=%u encoders=%u modes=%u\n",connectors[i],rc,rc<0?errno:0,c.connector_type,c.connector_type_id,c.connection,c.encoder_id,c.count_encoders,c.count_modes);
        for (uint32_t j=0;rc==0 && j<c.count_encoders && j<MAX_OBJECTS;j++) printf("NEXUS_DRM_PROBE_CONNECTOR_ENCODER connector=%u index=%u id=%u\n",connectors[i],j,ce[j]);
        for (uint32_t j=0;rc==0 && j<c.count_modes && j<MAX_OBJECTS;j++)
            printf("NEXUS_DRM_PROBE_MODE connector=%u index=%u name=%.32s size=%ux%u refresh=%u type=0x%x\n",connectors[i],j,modes[j].name,modes[j].hdisplay,modes[j].vdisplay,modes[j].vrefresh,modes[j].type);
    }
    uint32_t planes[MAX_OBJECTS]={0};struct drm_mode_get_plane_res pr={.plane_id_ptr=PTR(planes),.count_planes=MAX_OBJECTS};
    if (ioctl(fd,DRM_IOCTL_MODE_GETPLANERESOURCES,&pr)<0) printf("NEXUS_DRM_PROBE_PLANES errno=%d\n",errno);
    else {
        printf("NEXUS_DRM_PROBE_PLANES count=%u\n",pr.count_planes);
        for (uint32_t i=0;i<pr.count_planes && i<MAX_OBJECTS;i++) {
            uint32_t formats[MAX_OBJECTS]={0};
            struct drm_mode_get_plane p={.plane_id=planes[i],.format_type_ptr=PTR(formats),.count_format_types=MAX_OBJECTS};int rc=ioctl(fd,DRM_IOCTL_MODE_GETPLANE,&p);
            printf("NEXUS_DRM_PROBE_PLANE id=%u rc=%d errno=%d crtc=%u possible_crtcs=0x%x formats=%u\n",planes[i],rc,rc<0?errno:0,p.crtc_id,p.possible_crtcs,p.count_format_types);
            if (rc==0) {
                plane_type(fd,planes[i]);
                for (uint32_t j=0;j<p.count_format_types && j<MAX_OBJECTS;j++)
                    printf("NEXUS_DRM_PROBE_FORMAT plane=%u index=%u fourcc=0x%08x chars=%c%c%c%c\n",planes[i],j,formats[j],
                        (int)(formats[j]&255),(int)((formats[j]>>8)&255),(int)((formats[j]>>16)&255),(int)((formats[j]>>24)&127));
            }
        }
    }
    close(fd);return 0;
}
