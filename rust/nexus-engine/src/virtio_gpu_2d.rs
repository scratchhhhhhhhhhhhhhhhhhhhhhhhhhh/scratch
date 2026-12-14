//! Standard virtio-gpu control queue 2D resource model.
//!
//! The caller must stop all vCPUs while processing guest memory. This model
//! implements one software scanout, not virgl, blob resources, or 3D.
use std::collections::HashMap;
use crate::{guest_memory::GuestMemory, virtio_gpu::GpuBackend, virtqueue::{Chain, MAX_TRANSFER}};

const OK_NODATA:u32=0x1100;
const OK_DISPLAY:u32=0x1101;
const ERR_UNSPEC:u32=0x1200;
const ERR_OUT_OF_MEMORY:u32=0x1201;
const ERR_SCANOUT:u32=0x1202;
const ERR_RESOURCE:u32=0x1203;
const ERR_PARAMETER:u32=0x1205;
const MAX_RESOURCE:usize=64*1024*1024;
const MAX_TOTAL:usize=128*1024*1024;
const MAX_RESOURCES:usize=256;
const MAX_ENTRIES:usize=8192;

#[derive(Clone,Copy,Debug,PartialEq,Eq)]
struct Rect {x:u32,y:u32,w:u32,h:u32}
impl Rect {
    fn fits(self,w:u32,h:u32)->bool {
        self.w>0 && self.h>0 && self.x.checked_add(self.w).is_some_and(|v|v<=w)
            && self.y.checked_add(self.h).is_some_and(|v|v<=h)
    }
}
#[derive(Clone,Copy,Debug)]
struct Entry {addr:u64,len:usize}
struct Resource {width:u32,height:u32,format:u32,pixels:Vec<u8>,backing:Vec<Entry>}
#[derive(Debug,PartialEq,Eq)]
struct FlushPixels {resource_id:u32, x:u32, y:u32, width:u32, height:u32, crc32:u32, nonzero_rgb_bytes:usize, nonblack_pixels:usize}
#[derive(Default,Debug)]
struct Diagnostics {last_active_flush:Option<FlushPixels>,resets:u64,display_info:u64,display_info_errors:u64,create:u64,create_errors:u64,last_create:Option<(u32,u32,u32,u32,u32)>,last_create_error:Option<(u32,u32,u32,u32,u32)>,attach:u64,attach_errors:u64,set:u64,set_errors:u64,flush:u64,flush_errors:u64,transfer:u64,transfer_errors:u64,last_set:Option<(u32,u32,u32,u32)>}
#[derive(Default)]
pub struct Device {resources:HashMap<u32,Resource>,scanout:Option<(u32,Rect)>,allocated:usize,frame_changed:bool,scanout_changed:bool,diagnostics:Diagnostics}

fn u32_at(b:&[u8],n:usize)->u32 {u32::from_le_bytes(b[n..n+4].try_into().unwrap())}
fn u64_at(b:&[u8],n:usize)->u64 {u64::from_le_bytes(b[n..n+8].try_into().unwrap())}
fn rect(b:&[u8],n:usize)->Rect {Rect{x:u32_at(b,n),y:u32_at(b,n+4),w:u32_at(b,n+8),h:u32_at(b,n+12)}}
fn put32(b:&mut [u8],n:usize,v:u32) {b[n..n+4].copy_from_slice(&v.to_le_bytes());}

impl Device {
    pub fn reset(&mut self) {
        let mut diagnostics=std::mem::take(&mut self.diagnostics);
        diagnostics.resets=diagnostics.resets.saturating_add(1);
        *self=Self::default();self.diagnostics=diagnostics;self.scanout_changed=true;
    }
    pub fn take_frame_changed(&mut self)->bool {std::mem::take(&mut self.frame_changed)}
    pub fn take_scanout_changed(&mut self)->bool {std::mem::take(&mut self.scanout_changed)}
    pub fn scanout_enabled(&self)->bool {self.scanout.is_some()}
    pub fn diagnostic(&self)->String {format!("{:?}",self.diagnostics)}

    // Commands are gathered before dispatch, supporting a header and SG list
    // split across any number of readable descriptors. Response capacity and
    // DMA mappings are validated before mutating device state.
    pub fn execute_chain(&mut self,m:&mut GuestMemory<'_>,chain:&Chain,backend:&mut dyn GpuBackend)->Result<u32,String> {
        let mut request=Vec::new();let mut response_capacity=0usize;let mut writable=false;
        for d in &chain.descriptors {
            if d.writable {
                writable=true;
                response_capacity=response_capacity.checked_add(d.length as usize).ok_or("GPU response overflow")?;
                m.validate(d.address,d.length as usize,true)?;
            } else {
                if writable {return Err("GPU readable descriptor follows writable descriptor".into());}
                let length=request.len().checked_add(d.length as usize).ok_or("GPU request overflow")?;
                if length>MAX_TRANSFER {return Err("GPU request exceeds limit".into());}
                let old=request.len();request.resize(length,0);m.read(d.address,&mut request[old..])?;
            }
        }
        if request.len()<24||response_capacity<24 {return Err("GPU control header/response too short".into());}
        let opcode=u32_at(&request,0);
        let required=if opcode==0x100 {24+16*24} else {24};
        if response_capacity<required {return Err("GPU response buffer too short".into());}
        let (result,payload)=self.execute(m,backend,&request);
        let mut response=vec![0; if result==OK_DISPLAY {24+16*24} else {24}];
        put32(&mut response,0,result);
        // Fenced responses echo fence id, context and ring index.
        let flags=u32_at(&request,4);
        if flags&1!=0 {put32(&mut response,4,flags&3);response[8..24].copy_from_slice(&request[8..24]);}
        if result==OK_DISPLAY {
            put32(&mut response,24+8,payload.0);put32(&mut response,24+12,payload.1);put32(&mut response,24+16,1);
        }
        let mut offset=0;
        for d in chain.descriptors.iter().filter(|d|d.writable) {
            let count=(d.length as usize).min(response.len()-offset);
            if count!=0 {m.write(d.address,&response[offset..offset+count])?;offset+=count;}
            if offset==response.len() {break;}
        }
        Ok(offset as u32)
    }

    fn execute(&mut self,m:&GuestMemory<'_>,backend:&mut dyn GpuBackend,b:&[u8])->(u32,(u32,u32)) {
        let result=self.command(m,backend,b);
        let failed=result.is_err();
        let d=&mut self.diagnostics;
        match u32_at(b,0) {
            0x100=>{d.display_info=d.display_info.saturating_add(1);if failed {d.display_info_errors=d.display_info_errors.saturating_add(1);}}
            0x101=>{d.create=d.create.saturating_add(1);if failed {d.create_errors=d.create_errors.saturating_add(1);}
                if b.len()>=40 {
                    let sample=(u32_at(b,24),u32_at(b,28),u32_at(b,32),u32_at(b,36),result.as_ref().map_or_else(|code|*code,|v|v.0));
                    d.last_create=Some(sample);if failed {d.last_create_error=Some(sample);}
                }}
            0x106=>{d.attach=d.attach.saturating_add(1);if failed {d.attach_errors=d.attach_errors.saturating_add(1);}}
            0x103=>{d.set=d.set.saturating_add(1);if failed {d.set_errors=d.set_errors.saturating_add(1);}
                if b.len()>=48 {d.last_set=Some((u32_at(b,32),u32_at(b,36),u32_at(b,44),result.as_ref().map_or_else(|code|*code,|v|v.0)));}}
            0x104=>{d.flush=d.flush.saturating_add(1);if failed {d.flush_errors=d.flush_errors.saturating_add(1);}}
            0x105=>{d.transfer=d.transfer.saturating_add(1);if failed {d.transfer_errors=d.transfer_errors.saturating_add(1);}}
            _=>{}
        }
        match result {Ok(payload)=>payload,Err(code)=>(code,(0,0))}
    }

    fn command(&mut self,m:&GuestMemory<'_>,backend:&mut dyn GpuBackend,b:&[u8])->Result<(u32,(u32,u32)),u32> {
        let op=u32_at(b,0);
        let ok=||Ok((OK_NODATA,(0,0)));
        let require=|n|if b.len()>=n {Ok(())} else {Err(ERR_PARAMETER)};
        match op {
            0x100=>Ok((OK_DISPLAY,(crate::framebuffer::WIDTH as u32,crate::framebuffer::HEIGHT as u32))),
            0x101=>{
                require(40)?;let id=u32_at(b,24);let format=u32_at(b,28);let width=u32_at(b,32);let height=u32_at(b,36);
                if id==0||self.resources.contains_key(&id) {return Err(ERR_RESOURCE);}
                if !matches!(format,1|2|67|134)||width==0||height==0 {return Err(ERR_PARAMETER);}
                let bytes=(width as usize).checked_mul(height as usize).and_then(|n|n.checked_mul(4)).ok_or(ERR_PARAMETER)?;
                if bytes>MAX_RESOURCE||self.allocated.checked_add(bytes).is_none_or(|n|n>MAX_TOTAL)||self.resources.len()>=MAX_RESOURCES {return Err(ERR_OUT_OF_MEMORY);}
                let mut pixels=Vec::new();pixels.try_reserve_exact(bytes).map_err(|_|ERR_OUT_OF_MEMORY)?;pixels.resize(bytes,0);
                self.resources.insert(id,Resource{width,height,format,pixels,backing:Vec::new()});self.allocated+=bytes;ok()
            }
            0x102=>{
                require(32)?;let id=u32_at(b,24);let resource=self.resources.remove(&id).ok_or(ERR_RESOURCE)?;
                self.allocated-=resource.pixels.len();if self.scanout.is_some_and(|(r,_)|r==id) {self.scanout=None;self.scanout_changed=true;}ok()
            }
            0x103=>{
                require(48)?;let r=rect(b,24);let scanout=u32_at(b,40);let id=u32_at(b,44);
                if scanout!=0 {return Err(ERR_SCANOUT);}
                if id==0 {if self.scanout.take().is_some() {self.scanout_changed=true;}return ok();}
                let res=self.resources.get(&id).ok_or(ERR_RESOURCE)?;
                let dynamic=backend.dynamic_scanout();
                let (limit_w,limit_h)=if dynamic {(1920,1080)} else {(crate::framebuffer::WIDTH as u32,crate::framebuffer::HEIGHT as u32)};
                if !r.fits(res.width,res.height)||r.w>limit_w||r.h>limit_h {return Err(ERR_PARAMETER);}
                let (width,height)=if dynamic {(r.w,r.h)} else {(limit_w,limit_h)};
                let resize=if dynamic {backend.scanout().width!=width||backend.scanout().height!=height}
                    else {backend.scanout().width<r.w||backend.scanout().height<r.h};
                if resize {
                    *backend.scanout_mut()=crate::virtio_gpu::Surface::allocate(
                        width,height,crate::virtio_gpu::FORMAT_XRGB8888,width*4).map_err(|_|ERR_OUT_OF_MEMORY)?;
                }
                if self.scanout!=Some((id,r)) {
                    // SET_SCANOUT can follow a transfer that happened before
                    // selection. Publish the new resource contents immediately,
                    // never the old scanout or a fabricated unavailable state.
                    let pixels=resource_rectangle(res,r)?;
                    backend.blit_to_scanout(0,0,r.w,r.h,&pixels).map_err(|_|ERR_UNSPEC)?;
                    self.scanout_changed=true;
                }
                self.scanout=Some((id,r));ok()
            }
            0x104=>{
                require(48)?;let flush=rect(b,24);let id=u32_at(b,40);let res=self.resources.get(&id).ok_or(ERR_RESOURCE)?;
                if !flush.fits(res.width,res.height) {return Err(ERR_PARAMETER);}
                if let Some((scan_id,scan))=self.scanout.filter(|(sid,_)|*sid==id) {
                    let _=scan_id;
                    let x=flush.x.max(scan.x);let y=flush.y.max(scan.y);
                    let end_x=(flush.x+flush.w).min(scan.x+scan.w);let end_y=(flush.y+flush.h).min(scan.y+scan.h);
                    if x<end_x&&y<end_y {
                        let pixels=resource_rectangle(res,Rect{x,y,w:end_x-x,h:end_y-y})?;
                        backend.blit_to_scanout(x-scan.x,y-scan.y,end_x-x,end_y-y,&pixels).map_err(|_|ERR_UNSPEC)?;
                        // Statistics describe the converted, intersected BGRX
                        // rectangle just copied to the active scanout, not an
                        // assertion about the whole frame or desktop content.
                        let nonzero_rgb_bytes=pixels.chunks_exact(4).map(|p|p[..3].iter().filter(|&&b|b!=0).count()).sum();
                        let nonblack_pixels=pixels.chunks_exact(4).filter(|p|p[0]!=0||p[1]!=0||p[2]!=0).count();
                        self.diagnostics.last_active_flush=Some(FlushPixels{resource_id:id,x:x-scan.x,y:y-scan.y,
                            width:end_x-x,height:end_y-y,crc32:!crate::image::crc32(&pixels,!0),nonzero_rgb_bytes,nonblack_pixels});
                        self.frame_changed=true;
                    }
                }ok()
            }
            0x105=>{
                require(56)?;let r=rect(b,24);let offset=u64_at(b,40);let id=u32_at(b,48);
                let res=self.resources.get_mut(&id).ok_or(ERR_RESOURCE)?;
                if !r.fits(res.width,res.height)||res.backing.is_empty() {return Err(ERR_PARAMETER);}
                let row_bytes=(r.w as usize)*4;let stride=(res.width as usize)*4;
                let bytes=row_bytes.checked_mul(r.h as usize).ok_or(ERR_PARAMETER)?;
                let mut copy=Vec::new();copy.try_reserve_exact(bytes).map_err(|_|ERR_OUT_OF_MEMORY)?;copy.resize(bytes,0);
                for row in 0..r.h as usize {
                    let start=offset.checked_add((row*stride) as u64).ok_or(ERR_PARAMETER)?;
                    read_backing(m,&res.backing,start,&mut copy[row*row_bytes..(row+1)*row_bytes]).map_err(|_|ERR_PARAMETER)?;
                }
                for row in 0..r.h as usize {
                    let dst=((r.y as usize+row)*res.width as usize+r.x as usize)*4;
                    res.pixels[dst..dst+row_bytes].copy_from_slice(&copy[row*row_bytes..(row+1)*row_bytes]);
                }ok()
            }
            0x106=>{
                require(32)?;let id=u32_at(b,24);let count=u32_at(b,28) as usize;
                if count==0||count>MAX_ENTRIES||32usize.checked_add(count*16).is_none_or(|n|n>b.len()) {return Err(ERR_PARAMETER);}
                let res=self.resources.get_mut(&id).ok_or(ERR_RESOURCE)?;
                if !res.backing.is_empty() {return Err(ERR_PARAMETER);}
                let mut entries=Vec::with_capacity(count);let mut total=0usize;
                for n in 0..count {
                    let addr=u64_at(b,32+n*16);let len=u32_at(b,40+n*16) as usize;
                    if len==0||m.validate(addr,len,false).is_err() {return Err(ERR_PARAMETER);}
                    total=total.checked_add(len).ok_or(ERR_PARAMETER)?;entries.push(Entry{addr,len});
                }
                if total<res.pixels.len() {return Err(ERR_PARAMETER);}
                res.backing=entries;ok()
            }
            0x107=>{
                require(32)?;let res=self.resources.get_mut(&u32_at(b,24)).ok_or(ERR_RESOURCE)?;
                if res.backing.is_empty() {return Err(ERR_PARAMETER);}res.backing.clear();ok()
            }
            _=>Err(ERR_UNSPEC),
        }
    }
}

// Convert guest resource pixels to the backend's BGRX scanout format.
// TRANSFER updates resource storage; FLUSH makes later updates visible.
fn resource_rectangle(res:&Resource,r:Rect)->Result<Vec<u8>,u32> {
    let width=r.w as usize;
    let bytes=width.checked_mul(r.h as usize).and_then(|n|n.checked_mul(4)).ok_or(ERR_PARAMETER)?;
    let mut pixels=Vec::new();pixels.try_reserve_exact(bytes).map_err(|_|ERR_OUT_OF_MEMORY)?;
    for row in r.y..r.y+r.h {
        let start=((row as usize)*(res.width as usize)+(r.x as usize))*4;
        for pixel in res.pixels[start..start+width*4].chunks_exact(4) {
            if matches!(res.format,67|134) {pixels.extend_from_slice(&[pixel[2],pixel[1],pixel[0],pixel[3]]);}
            else {pixels.extend_from_slice(pixel);}
        }
    }
    Ok(pixels)
}

fn read_backing(m:&GuestMemory<'_>,entries:&[Entry],offset:u64,out:&mut [u8])->Result<(),String> {
    let mut skip=usize::try_from(offset).map_err(|_|"GPU backing offset overflow")?;let mut written=0;
    for entry in entries {
        if skip>=entry.len {skip-=entry.len;continue;}
        let count=(entry.len-skip).min(out.len()-written);
        m.read(entry.addr.checked_add(skip as u64).ok_or("GPU GPA overflow")?,&mut out[written..written+count])?;
        written+=count;skip=0;if written==out.len() {return Ok(());}
    }
    Err("GPU backing range too short".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{guest_memory::RamRegion,virtio_gpu::{ScanoutBackend,Surface,FORMAT_XRGB8888},virtqueue::Descriptor};
    fn command(op:u32,len:usize)->Vec<u8> {let mut b=vec![0;len];put32(&mut b,0,op);b}
    fn backend()->ScanoutBackend {ScanoutBackend{surface:Surface::allocate(4,3,FORMAT_XRGB8888,16).unwrap()}}
    fn dispatch(dev:&mut Device,m:&mut GuestMemory<'_>,gpu:&mut ScanoutBackend,request:&[u8])->(u32,Vec<u8>) {
        // Deliberately split both the request header and the response header.
        m.write(0x1000,request).unwrap();
        let n=request.len() as u32;
        let chain=Chain{head:0,notify:true,descriptors:vec![
            Descriptor{address:0x1000,length:12,writable:false},
            Descriptor{address:0x100c,length:n-12,writable:false},
            Descriptor{address:0x2000,length:13,writable:true},
            Descriptor{address:0x2010,length:500,writable:true}]};
        let written=dev.execute_chain(m,&chain,gpu).unwrap();
        let mut result=vec![0;written as usize];m.read(0x2000,&mut result[..13]).unwrap();
        m.read(0x2010,&mut result[13..]).unwrap();(written,result)
    }
    #[test] fn standard_2d_scatter_transfer_flush_and_lifecycle() {
        let mut ram=vec![0;0x10000];
        let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut dev=Device::default();let mut gpu=backend();
        let mut c=command(0x101,40);put32(&mut c,24,4);put32(&mut c,28,67);put32(&mut c,32,4);put32(&mut c,36,3);
        put32(&mut c,4,1);c[8..16].copy_from_slice(&1234u64.to_le_bytes());
        let (len,response)=dispatch(&mut dev,&mut m,&mut gpu,&c);assert_eq!(len,24);assert_eq!(u32_at(&response,0),OK_NODATA);assert_eq!(u32_at(&response,4),1);assert_eq!(u64_at(&response,8),1234);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),ERR_RESOURCE);
        assert_eq!((dev.diagnostics.create,dev.diagnostics.create_errors),(2,1));
        assert_eq!(dev.diagnostics.last_create_error,Some((4,67,4,3,ERR_RESOURCE)));
        let pixels:Vec<u8>=(0..48).collect();m.write(0x3000,&pixels[..19]).unwrap();m.write(0x4000,&pixels[19..]).unwrap();
        let mut c=command(0x106,64);put32(&mut c,24,4);put32(&mut c,28,2);
        c[32..40].copy_from_slice(&0x3000u64.to_le_bytes());put32(&mut c,40,19);
        c[48..56].copy_from_slice(&0x4000u64.to_le_bytes());put32(&mut c,56,29);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        assert_eq!((dev.diagnostics.attach,dev.diagnostics.attach_errors),(1,0));
        let mut c=command(0x103,48);put32(&mut c,32,4);put32(&mut c,36,3);put32(&mut c,44,4);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        // A partial transfer: offset points at x=1,y=1 in the full backing.
        let mut c=command(0x105,56);put32(&mut c,24,1);put32(&mut c,28,1);put32(&mut c,32,2);put32(&mut c,36,2);
        c[40..48].copy_from_slice(&20u64.to_le_bytes());put32(&mut c,48,4);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        let mut c=command(0x104,48);put32(&mut c,32,4);put32(&mut c,36,3);put32(&mut c,40,4);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        assert_eq!(&gpu.surface.data[..20],&[0;20]);
        assert_eq!(&gpu.surface.data[20..28],&[22,21,20,23,26,25,24,27]);
        assert_eq!(&gpu.surface.data[36..44],&[38,37,36,39,42,41,40,43]);
        let mut c=command(0x107,32);put32(&mut c,24,4);assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),ERR_PARAMETER);
        let mut c=command(0x102,32);put32(&mut c,24,4);assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        assert_eq!(dev.allocated,0);assert!(dev.scanout.is_none());
    }
    struct DynamicBackend(ScanoutBackend);
    impl GpuBackend for DynamicBackend {
        fn dynamic_scanout(&self)->bool {true}
        fn scanout(&self)->&Surface {self.0.scanout()}
        fn scanout_mut(&mut self)->&mut Surface {self.0.scanout_mut()}
        fn readback(&self,x:u32,y:u32,w:u32,h:u32,out:&mut Vec<u8>)->Result<(),String> {self.0.readback(x,y,w,h,out)}
        fn blit_to_scanout(&mut self,x:u32,y:u32,w:u32,h:u32,data:&[u8])->Result<(),String> {self.0.blit_to_scanout(x,y,w,h,data)}
    }
    #[test] fn opt_in_dynamic_scanout_transfer_and_flush() {
        let mut ram=vec![0;0x10000];let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut dev=Device::default();let mut gpu=DynamicBackend(backend());
        for (id,w,h) in [(1,800,600),(2,1024,768),(3,1280,720),(4,1920,1080),(5,1921,1)] {
            let mut create=command(0x101,40);put32(&mut create,24,id);put32(&mut create,28,2);put32(&mut create,32,w);put32(&mut create,36,h);
            assert_eq!(dev.execute(&m,&mut gpu,&create).0,OK_NODATA);
            let mut set=command(0x103,48);put32(&mut set,32,w);put32(&mut set,36,h);put32(&mut set,44,id);
            assert_eq!(dev.execute(&m,&mut gpu,&set).0,if id==5 {ERR_PARAMETER} else {OK_NODATA});
            if id!=5 {assert_eq!((gpu.0.surface.width,gpu.0.surface.height),(w,h));}
        }
        // An SG-backed single pixel is transferred then made visible by flush.
        m.write(0x3000,&[4,5,6,0]).unwrap();
        // Supply backing for the last valid resource in one guest-memory segment.
        // The full backing must exist, so instead create and select a tiny resource.
        let mut create=command(0x101,40);put32(&mut create,24,6);put32(&mut create,28,2);put32(&mut create,32,1);put32(&mut create,36,1);
        assert_eq!(dev.execute(&m,&mut gpu,&create).0,OK_NODATA);
        let mut attach=command(0x106,48);put32(&mut attach,24,6);put32(&mut attach,28,1);attach[32..40].copy_from_slice(&0x3000u64.to_le_bytes());put32(&mut attach,40,4);
        assert_eq!(dev.execute(&m,&mut gpu,&attach).0,OK_NODATA);
        let mut set=command(0x103,48);put32(&mut set,32,1);put32(&mut set,36,1);put32(&mut set,44,6);assert_eq!(dev.execute(&m,&mut gpu,&set).0,OK_NODATA);
        let mut transfer=command(0x105,56);put32(&mut transfer,32,1);put32(&mut transfer,36,1);put32(&mut transfer,48,6);assert_eq!(dev.execute(&m,&mut gpu,&transfer).0,OK_NODATA);
        assert!(!dev.take_frame_changed());
        let mut flush=command(0x104,48);put32(&mut flush,32,1);put32(&mut flush,36,1);put32(&mut flush,40,6);assert_eq!(dev.execute(&m,&mut gpu,&flush).0,OK_NODATA);
        assert!(dev.take_frame_changed());assert_eq!(&gpu.0.surface.data,&[4,5,6,0]);
        let info=dev.diagnostics.last_active_flush.as_ref().unwrap();
        assert_eq!(info.resource_id,6);assert_eq!((info.width,info.height),(1,1));
        assert_eq!((info.nonzero_rgb_bytes,info.nonblack_pixels),(3,1));
        assert_eq!(info.crc32,!crate::image::crc32(&gpu.0.surface.data,!0));
        let mut ppm=Vec::new();crate::framebuffer::write_gpu_capture(&mut ppm,&gpu.0.surface).unwrap();
        assert_eq!(ppm,b"P6\n1 1\n255\n\x06\x05\x04");
        // A flush of a different resource must not overwrite the scanout or
        // replace its diagnostics with irrelevant pixels.
        put32(&mut flush,40,1);assert_eq!(dev.execute(&m,&mut gpu,&flush).0,OK_NODATA);
        assert!(!dev.take_frame_changed());assert_eq!(dev.diagnostics.last_active_flush.as_ref().unwrap().resource_id,6);
        assert!(dev.scanout_enabled());
        let _=dev.take_scanout_changed();
        // Disable invalidates the snapshot; re-enabling publishes the selected
        // resource contents even without another transfer or flush.
        let disable=command(0x103,48);
        assert_eq!(dev.execute(&m,&mut gpu,&disable).0,OK_NODATA);
        assert!(dev.take_scanout_changed());assert!(!dev.scanout_enabled());
        assert!(!dev.take_frame_changed());
        assert_eq!(dev.execute(&m,&mut gpu,&set).0,OK_NODATA);
        assert!(dev.take_scanout_changed());assert!(dev.scanout_enabled());
        assert_eq!(&gpu.0.surface.data,&[4,5,6,0]);
        put32(&mut flush,40,6);assert_eq!(dev.execute(&m,&mut gpu,&flush).0,OK_NODATA);
        assert!(dev.take_frame_changed());assert!(dev.scanout_enabled());
        let mut unref=command(0x102,32);put32(&mut unref,24,6);
        assert_eq!(dev.execute(&m,&mut gpu,&unref).0,OK_NODATA);
        assert!(dev.take_scanout_changed());assert!(!dev.scanout_enabled());
        dev.reset();assert!(dev.take_scanout_changed());assert!(!dev.scanout_enabled());
    }
    #[test] fn set_scanout_exposes_existing_transfer_without_flush_and_keeps_it() {
        let mut ram=vec![0;0x10000];
        let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut dev=Device::default();let mut gpu=DynamicBackend(backend());
        let mut create=command(0x101,40);put32(&mut create,24,7);put32(&mut create,28,67);
        put32(&mut create,32,2);put32(&mut create,36,1);
        assert_eq!(dev.execute(&m,&mut gpu,&create).0,OK_NODATA);
        m.write(0x3000,&[1,2,3,4,5,6,7,8]).unwrap();
        let mut attach=command(0x106,48);put32(&mut attach,24,7);put32(&mut attach,28,1);
        attach[32..40].copy_from_slice(&0x3000u64.to_le_bytes());put32(&mut attach,40,8);
        assert_eq!(dev.execute(&m,&mut gpu,&attach).0,OK_NODATA);
        let mut transfer=command(0x105,56);put32(&mut transfer,32,2);put32(&mut transfer,36,1);put32(&mut transfer,48,7);
        assert_eq!(dev.execute(&m,&mut gpu,&transfer).0,OK_NODATA);
        assert!(!dev.scanout_enabled());
        let mut set=command(0x103,48);put32(&mut set,24,1);put32(&mut set,32,1);put32(&mut set,36,1);put32(&mut set,44,7);
        assert_eq!(dev.execute(&m,&mut gpu,&set).0,OK_NODATA);
        assert!(dev.scanout_enabled());assert!(dev.take_scanout_changed());
        assert_eq!(&gpu.0.surface.data,&[7,6,5,8]);
        assert!(!dev.take_scanout_changed());assert!(dev.scanout_enabled());
        // Transfer updates resource memory but does not present until FLUSH.
        m.write(0x3000,&[9,10,11,12,13,14,15,16]).unwrap();
        assert_eq!(dev.execute(&m,&mut gpu,&transfer).0,OK_NODATA);
        assert_eq!(&gpu.0.surface.data,&[7,6,5,8]);assert!(dev.scanout_enabled());
        let mut flush=command(0x104,48);put32(&mut flush,24,1);put32(&mut flush,32,1);put32(&mut flush,36,1);put32(&mut flush,40,7);
        assert_eq!(dev.execute(&m,&mut gpu,&flush).0,OK_NODATA);
        assert!(dev.take_frame_changed());assert_eq!(&gpu.0.surface.data,&[15,14,13,16]);
        assert_eq!(dev.execute(&m,&mut gpu,&command(0x103,48)).0,OK_NODATA);
        assert!(dev.take_scanout_changed());assert!(!dev.scanout_enabled());
    }
    #[test] fn oversized_scanout_is_rejected_and_reported_not_clipped() {
        let mut ram=vec![0;0x10000];let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut dev=Device::default();let mut gpu=backend();
        let mut c=command(0x101,40);put32(&mut c,24,5);put32(&mut c,28,2);put32(&mut c,32,1024);put32(&mut c,36,768);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);
        let mut c=command(0x103,48);put32(&mut c,32,1024);put32(&mut c,36,768);put32(&mut c,44,5);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),ERR_PARAMETER);
        assert!(dev.scanout.is_none());assert_eq!(dev.diagnostics.set_errors,1);
        assert_eq!(dev.diagnostics.last_set,Some((1024,768,5,ERR_PARAMETER)));
    }
    #[test] fn malformed_commands_fail_without_fake_success_or_mutation() {
        let mut ram=vec![0;0x10000];let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut dev=Device::default();let mut gpu=backend();
        let mut c=command(0x101,40);put32(&mut c,24,5);put32(&mut c,28,2);put32(&mut c,32,u32::MAX);put32(&mut c,36,2);
        assert_ne!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&c).1,0),OK_NODATA);assert!(dev.resources.is_empty());
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&command(0x200,24)).1,0),ERR_UNSPEC);
        assert_eq!(u32_at(&dispatch(&mut dev,&mut m,&mut gpu,&command(0x101,24)).1,0),ERR_PARAMETER);
        let (len,r)=dispatch(&mut dev,&mut m,&mut gpu,&command(0x100,24));assert_eq!(len,408);assert_eq!(u32_at(&r,0),OK_DISPLAY);assert_eq!(u32_at(&r,32),800);assert_eq!(u32_at(&r,36),600);assert_eq!(u32_at(&r,40),1);
        assert_eq!(dev.diagnostics.display_info,1);assert_eq!(dev.diagnostics.display_info_errors,0);
        dev.reset();assert!(dev.resources.is_empty());assert_eq!(dev.diagnostics.display_info,1);assert_eq!(dev.diagnostics.resets,1);
    }
}
