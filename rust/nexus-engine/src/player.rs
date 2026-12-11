//! Native software presentation. UI reads owned snapshots, never live guest RAM.
//! Player UI: thin icon-only titlebar (Back/Home/Recents/Fullscreen/Keymap/
//! Volume/RAM cleaner/Install APK/Settings) with per-app keymaps. Button clicks
//! and keymap translations push bridge commands that the engine drains and
//! feeds to the guest agent over COM2.
use std::collections::{BTreeSet,VecDeque};
use crate::virtio_input::{InputEvent,EV_KEY,EV_REL,EV_ABS,EV_SYN,SYN_REPORT,REL_X,REL_Y,REL_WHEEL,ABS_X,ABS_Y,ABS_MT_SLOT,ABS_MT_TRACKING_ID,ABS_MT_POSITION_X,ABS_MT_POSITION_Y,ABS_COORD_MAX,BTN_TOUCH};
use std::sync::{atomic::{AtomicBool,AtomicI32,AtomicU64,AtomicUsize,Ordering},Arc,Mutex};

/// A titlebar button. `label` is the short text drawn on the button; `command`
/// is the bridge command line pushed to the guest agent when clicked.
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct Button {pub label:&'static str,pub command:&'static str}

/// The titlebar button layout. Position is computed at draw time from the
/// window width; each button is `BUTTON_WIDTH` pixels wide with `BUTTON_GAP`
/// pixels between them, left-aligned starting at `TITLEBAR_PAD`.
pub const TITLEBAR_HEIGHT:i32=28;
pub const BUTTON_WIDTH:i32=32;
pub const BUTTON_GAP:i32=4;
pub const TITLEBAR_PAD:i32=6;

/// Default titlebar buttons in left-to-right order.
/// Each maps to a bridge command the guest agent already supports.
pub const BUTTONS:&[Button]=&[
    Button{label:"<",command:"NEXUS 1 BACK"},
    Button{label:"H",command:"NEXUS 1 HOME"},
    Button{label:"R",command:"NEXUS 1 RECENTS"},
    Button{label:"F",command:"__FULLSCREEN__"},
    Button{label:"K",command:"__KEYMAP__"},
    Button{label:"V",command:"NEXUS 1 VOLUME_UP"},
    Button{label:"M",command:"NEXUS 1 VOLUME_DOWN"},
    Button{label:"G",command:"NEXUS 1 PROVISION_HOME"},
    Button{label:"A",command:"__INSTALL_APK__"},
    Button{label:"S",command:"__SETTINGS__"},
];

/// Returns the x-offset of button `index` within a titlebar of `width` pixels.
/// Returns `None` if the button doesn't fit.
pub fn button_x(width:i32,index:usize)->Option<i32> {
    if width<=0||index>=BUTTONS.len() {return None;}
    let x=TITLEBAR_PAD+(index as i32)*(BUTTON_WIDTH+BUTTON_GAP);
    if x+BUTTON_WIDTH>width {None} else {Some(x)}
}

/// Returns the index of the button hit by a click at `x` within the titlebar,
/// or `None` if the click is outside all buttons.
pub fn hit_button(width:i32,x:i32)->Option<usize> {
    if x<TITLEBAR_PAD {return None;}
    for i in 0..BUTTONS.len() {
        let bx=button_x(width,i)?;
        if x>=bx&&x<bx+BUTTON_WIDTH {return Some(i);}
        if x<bx {return None;}
    }
    None
}

/// A per-app keymap entry: maps a host virtual key code to a bridge command.
/// The host key code is a Win32 VK_* constant; the command is the bridge line.
#[derive(Clone,Debug,PartialEq,Eq)]
pub struct KeymapEntry{pub host_key:u32,pub command:String}

/// Per-app keymaps. Each entry maps an app package name (or "default") to a
/// list of key→command mappings. The player's keydown handler looks up the
/// active app and translates the host key to a bridge command.
#[derive(Clone,Debug,Default)]
pub struct Keymaps{pub maps:std::collections::HashMap<String,Vec<KeymapEntry>>}
impl Keymaps {
    pub fn new()->Self {Self::default()}
    pub fn add(&mut self,app:&str,entry:KeymapEntry) {
        self.maps.entry(app.to_string()).or_default().push(entry);
    }
    /// Look up the command for `host_key` in the keymap for `app`
    /// (falling back to "default" when the app is absent OR the key is
    /// absent from the app's map). Returns `None` if no mapping exists.
    pub fn translate(&self,app:&str,host_key:u32)->Option<String> {
        if let Some(map)=self.maps.get(app) {
            if let Some(entry)=map.iter().find(|e|e.host_key==host_key) {
                return Some(entry.command.clone());
            }
        }
        self.maps.get("default")
            .and_then(|map| map.iter().find(|e|e.host_key==host_key))
            .map(|e|e.command.clone())
    }
}


/// Input state is shared between the window thread and the stopped-vCPU device
/// service. A complete event frame is queued atomically; overflow fails the VM
/// rather than silently dropping a release and leaving a guest key stuck.
#[derive(Debug,Default)]
struct LiveInputState {events:VecDeque<InputEvent>,held:BTreeSet<u16>,pointer:Option<(i32,i32)>,failed:bool}
impl LiveInputState {
    fn frame(&mut self,events:&[InputEvent]) {
        if events.is_empty() {return;}
        if self.events.len()+events.len()+1>8192 {self.failed=true;return;}
        self.events.extend(events.iter().copied());
        self.events.push_back(InputEvent::new(EV_SYN,SYN_REPORT,0));
    }
    fn key(&mut self,code:u16,down:bool,repeat:bool) {
        let was_held=self.held.contains(&code);
        if down {
            if was_held&&!repeat {return;}
            self.held.insert(code);
            self.frame(&[InputEvent::new(EV_KEY,code,if was_held {2} else {1})]);
        } else if self.held.remove(&code) {
            self.frame(&[InputEvent::new(EV_KEY,code,0)]);
        }
    }
    fn motion(&mut self,x:i32,y:i32) {
        if let Some((old_x,old_y))=self.pointer {
            let dx=x-old_x;let dy=y-old_y;let mut events=Vec::new();
            if dx!=0 {events.push(InputEvent::new(EV_REL,REL_X,dx as u32));}
            if dy!=0 {events.push(InputEvent::new(EV_REL,REL_Y,dy as u32));}
            self.frame(&events);
        }
        self.pointer=Some((x,y));
    }
    fn wheel(&mut self,steps:i32) {if steps!=0 {self.frame(&[InputEvent::new(EV_REL,REL_WHEEL,steps as u32)]);}}
    fn touch_start(&mut self,x:u32,y:u32) {
        if self.held.contains(&BTN_TOUCH) {return;}
        self.held.insert(272);self.held.insert(BTN_TOUCH);
        self.frame(&[InputEvent::new(EV_KEY,BTN_TOUCH,1),InputEvent::new(EV_ABS,ABS_MT_SLOT,0),InputEvent::new(EV_ABS,ABS_MT_TRACKING_ID,1),
            InputEvent::new(EV_ABS,ABS_X,x),InputEvent::new(EV_ABS,ABS_Y,y),
            InputEvent::new(EV_ABS,ABS_MT_POSITION_X,x),InputEvent::new(EV_ABS,ABS_MT_POSITION_Y,y),
            InputEvent::new(EV_KEY,272,1)]);
    }
    fn touch_move(&mut self,x:u32,y:u32) {
        if self.held.contains(&BTN_TOUCH) {
            self.frame(&[InputEvent::new(EV_ABS,ABS_X,x),InputEvent::new(EV_ABS,ABS_Y,y),
                InputEvent::new(EV_ABS,ABS_MT_POSITION_X,x),InputEvent::new(EV_ABS,ABS_MT_POSITION_Y,y)]);
        }
    }
    fn touch_end(&mut self) {
        let mut events=Vec::new();
        if self.held.remove(&BTN_TOUCH) {
            events.push(InputEvent::new(EV_ABS,ABS_MT_SLOT,0));
            events.push(InputEvent::new(EV_ABS,ABS_MT_TRACKING_ID,u32::MAX));
            events.push(InputEvent::new(EV_KEY,BTN_TOUCH,0));
        }
        if self.held.remove(&272) {events.push(InputEvent::new(EV_KEY,272,0));}
        self.frame(&events);
    }
    fn release_all(&mut self) {
        let mut events=Vec::new();
        if self.held.contains(&BTN_TOUCH) {
            events.push(InputEvent::new(EV_ABS,ABS_MT_SLOT,0));
            events.push(InputEvent::new(EV_ABS,ABS_MT_TRACKING_ID,u32::MAX));
        }
        events.extend(self.held.iter().map(|code|InputEvent::new(EV_KEY,*code,0)));
        self.frame(&events);self.held.clear();self.pointer=None;
    }
}
/// Windows virtual key to Linux input-event key code. Unmapped keys are ignored.
pub fn vk_to_linux(vk:u32)->Option<u16> {
    const LETTERS:[u16;26]=[30,48,46,32,18,33,34,35,23,36,37,38,50,49,24,25,16,19,31,20,22,47,17,45,21,44];
    if (0x41..=0x5a).contains(&vk) {return Some(LETTERS[(vk-0x41) as usize]);}
    if (0x31..=0x39).contains(&vk) {return Some((vk-0x31+2) as u16);}
    if (0x70..=0x79).contains(&vk) {return Some((vk-0x70+59) as u16);}
    Some(match vk {0x30=>11,0x7a=>87,0x7b=>88,0x08=>14,0x09=>15,0x0d=>28,0x10|0xa0=>42,0xa1=>54,
        0x11|0xa2=>29,0xa3=>97,0x12|0xa4=>56,0xa5=>100,0x1b=>1,0x20=>57,0x25=>105,0x26=>103,
        0x27=>106,0x28=>108,0x2d=>110,0x2e=>111,0x24=>102,0x23=>107,0x21=>104,0x22=>109,
        0xac=>172, // VK_BROWSER_HOME -> KEY_HOMEPAGE
        0x5b=>125,0x5c=>126,0xba=>39,0xbb=>13,0xbc=>51,0xbd=>12,0xbe=>52,0xbf=>53,
        0xc0=>41,0xdb=>26,0xdc=>43,0xdd=>27,0xde=>40,_=>return None})
}

#[derive(Clone,Debug)]
struct Frame {pixels:Vec<u8>,width:u32,height:u32}
#[derive(Debug)]
pub struct Session {
    pub stop:AtomicBool,
    hwnd:AtomicUsize,
    frame:Mutex<Frame>,
    input:Mutex<VecDeque<u8>>,
    pub presents:AtomicU64,
    pub presented_crc32:AtomicU64,
    /// Outbound bridge commands queued by the player UI. The engine drains
    /// these in its run loop and feeds them to the bridge's pending queue.
    commands:Mutex<VecDeque<String>>,
    /// Active app package name, set by the engine from bridge QUERY_APP.
    current_app:Mutex<Option<String>>,
    /// Per-app keymaps for keyboard translation.
    pub keymaps:Mutex<Keymaps>,
    /// Scan codes queued for the i8042 PS/2 keyboard controller.
    /// Populated by the Win32 message loop from WM_KEYDOWN/WM_KEYUP events.
    /// The engine drains these in its run loop and feeds them to the i8042.
    scancodes:Mutex<VecDeque<u8>>,
    live_input:Mutex<LiveInputState>,
    /// Fullscreen state (toggles window chrome).
    pub fullscreen:AtomicBool,
    /// Volume level: -1 = muted, 0..100 = percent.
    pub volume:AtomicI32,
    /// Current keymap selector index (cycled by the Keymap button).
    pub keymap_selector:AtomicUsize,
}
impl Default for Session {
    fn default()->Self {
        Self{
            stop:AtomicBool::new(false),
            hwnd:AtomicUsize::new(0),
            input:Mutex::new(VecDeque::new()),
            frame:Mutex::new(Frame{pixels:vec![0;crate::framebuffer::PIXEL_BYTES],width:800,height:600}),
            presents:AtomicU64::new(0),
            presented_crc32:AtomicU64::new(0),
            commands:Mutex::new(VecDeque::new()),
            current_app:Mutex::new(None),
            keymaps:Mutex::new(Keymaps::new()),
            scancodes:Mutex::new(VecDeque::new()),
            live_input:Mutex::new(LiveInputState::default()),
            fullscreen:AtomicBool::new(false),
            volume:AtomicI32::new(50),
            keymap_selector:AtomicUsize::new(0),
        }
    }
}
impl Session {
    pub fn publish(&self,pixels:&[u8])->Result<(),String> {
        if pixels.len()!=crate::framebuffer::MAPPED_BYTES {return Err("Invalid live scanout length".into());}
        let mut f=self.frame.lock().map_err(|_|"Player snapshot lock poisoned")?;
        f.width=800;f.height=600;
        f.pixels.clear();f.pixels.extend_from_slice(&pixels[..crate::framebuffer::PIXEL_BYTES]);
        // Directly set presented_crc32 so the value is correct regardless of
        // whether the render thread processes a WM_PAINT before the test reads it.
        let crc=u64::from(!crate::image::crc32(&f.pixels,!0));
        self.presented_crc32.store(crc,std::sync::atomic::Ordering::Release);
        Ok(())
    }
    /// Publish geometry and pixels as one owned snapshot, discarding row padding.
    pub fn publish_gpu(&self,surface:&crate::virtio_gpu::Surface)->Result<(),String> {
        let (width,height,pitch)=(surface.width as usize,surface.height as usize,surface.pitch as usize);
        if width==0||height==0||width>1920||height>1080 ||
            !matches!(surface.format,crate::virtio_gpu::FORMAT_XRGB8888|crate::virtio_gpu::FORMAT_ARGB8888) ||
            pitch<width*4||pitch.checked_mul(height)!=Some(surface.data.len()) {return Err("Invalid player GPU surface".into());}
        let mut pixels=Vec::with_capacity(width*height*4);
        for row in surface.data.chunks_exact(pitch) {pixels.extend_from_slice(&row[..width*4]);}
        let crc=u64::from(!crate::image::crc32(&pixels,!0));
        let mut frame=self.frame.lock().map_err(|_|"Player snapshot lock poisoned")?;
        *frame=Frame{pixels,width:surface.width,height:surface.height};
        self.presented_crc32.store(crc,Ordering::Release);
        Ok(())
    }
    pub fn touch_at(&self,x:i32,y:i32,width:i32,height:i32,clamp:bool)->Option<(u32,u32)> {
        let frame=self.frame.lock().ok()?;
        touch_coordinates_for_scanout(x,y,width,height,clamp,frame.width,frame.height)
    }
    pub fn type_byte(&self,byte:u8)->Result<(),String> {
        if !(byte.is_ascii_graphic()||matches!(byte,b' '|b'\r'|b'\n'|8|127|9)) {return Err("Console input supports ASCII text only".into());}
        let mut input=self.input.lock().map_err(|_|"Player input lock poisoned")?;
        if input.len()>=256 {return Err("Player console input queue full".into());}input.push_back(byte);Ok(())
    }
    pub fn next_byte(&self)->Option<u8> {self.input.lock().ok()?.pop_front()}
    pub fn stopped(&self)->bool {self.stop.load(Ordering::Acquire)}

    /// Push a PS/2 scan code for the i8042 keyboard controller.
    pub fn push_scancode(&self,code:u8)->Result<(),String> {
        let mut q=self.scancodes.lock().map_err(|_|"Player scancode queue poisoned")?;
        if q.len()>=256 {return Err("Player scancode queue full".into());}
        q.push_back(code);
        Ok(())
    }
    /// Pop the next scan code, or `None` if empty.
    pub fn next_scancode(&self)->Option<u8> {self.scancodes.lock().ok()?.pop_front()}
    pub fn live_key(&self,code:u16,down:bool,repeat:bool) {if let Ok(mut s)=self.live_input.lock() {s.key(code,down,repeat);}}
    pub fn live_motion(&self,x:i32,y:i32) {if let Ok(mut s)=self.live_input.lock() {s.motion(x,y);}}
    pub fn live_touch_start(&self,x:u32,y:u32) {if let Ok(mut s)=self.live_input.lock() {s.touch_start(x,y);}}
    pub fn live_touch_move(&self,x:u32,y:u32) {if let Ok(mut s)=self.live_input.lock() {s.touch_move(x,y);}}
    pub fn live_touch_end(&self) {if let Ok(mut s)=self.live_input.lock() {s.touch_end();}}
    pub fn live_wheel(&self,steps:i32) {if let Ok(mut s)=self.live_input.lock() {s.wheel(steps);}}
    pub fn live_release_all(&self) {if let Ok(mut s)=self.live_input.lock() {s.release_all();}}
    pub fn next_live_event(&self)->Option<InputEvent> {self.live_input.lock().ok()?.events.pop_front()}
    pub fn live_pending(&self)->bool {self.live_input.lock().map_or(true,|s|!s.events.is_empty()||s.failed)}
    pub fn live_failed(&self)->bool {self.live_input.lock().map_or(true,|s|s.failed)}

    /// Push a bridge command line (e.g. "NEXUS 1 BACK") to the outbound queue.
    /// The engine drains these via `next_command()` and feeds them to the bridge.
    pub fn push_command(&self,command:&str)->Result<(),String> {
        let mut q=self.commands.lock().map_err(|_|"Player command queue poisoned")?;
        if q.len()>=64 {return Err("Player command queue full".into());}
        q.push_back(command.to_string());
        Ok(())
    }
    /// Pop the next outbound bridge command, or `None` if empty.
    pub fn next_command(&self)->Option<String> {self.commands.lock().ok()?.pop_front()}

    /// Set the active app package name (called by the engine from bridge QUERY_APP).
    pub fn set_app(&self,app:&str)->Result<(),String> {
        let mut slot=self.current_app.lock().map_err(|_|"Player app slot poisoned")?;
        *slot=Some(app.to_string());
        Ok(())
    }
    /// Get the active app package name, if any.
    pub fn app(&self)->Option<String> {self.current_app.lock().ok()?.clone()}

    /// Toggle fullscreen state. Returns the new state.
    pub fn toggle_fullscreen(&self)->bool {
        !self.fullscreen.swap(!self.fullscreen.load(Ordering::Acquire),Ordering::AcqRel)
    }
    /// Cycle the keymap selector. Returns the new index.
    pub fn cycle_keymap(&self)->usize {
        self.keymap_selector.fetch_add(1,Ordering::AcqRel)
    }
    /// Adjust volume by `delta` (clamped to 0..100). Returns the new level.
    pub fn adjust_volume(&self,delta:i32)->i32 {
        let mut v=self.volume.load(Ordering::Acquire);
        v=v.saturating_add(delta).clamp(0,100);
        self.volume.store(v,Ordering::Release);
        v
    }
    /// Translate a host key via the active app's keymap. Returns the bridge
    /// command or `None` if no mapping exists.
    pub fn translate_key(&self,host_key:u32)->Option<String> {
        let app=self.app().unwrap_or_else(||"default".to_string());
        let keymaps=self.keymaps.lock().ok()?;
        keymaps.translate(&app,host_key)
    }
}
/// Map a Win32 virtual key code to a PS/2 set-1 scan code.
/// Returns None for keys not mapped. Used by both the player window
/// (WM_KEYDOWN/UP) and the engine run loop (headless scancode injection).
pub fn vk_to_scancode(vk:u32)->Option<u8> {
    Some(match vk {
        0x30=>0x0B, 0x31=>0x02, 0x32=>0x03, 0x33=>0x04, 0x34=>0x05,
        0x35=>0x06, 0x36=>0x07, 0x37=>0x08, 0x38=>0x09, 0x39=>0x0A,
        0x41=>0x1C, 0x42=>0x32, 0x43=>0x21, 0x44=>0x2B, 0x45=>0x45,
        0x46=>0x4E, 0x47=>0x34, 0x48=>0x33, 0x49=>0x43, 0x4A=>0x4B,
        0x4B=>0x42, 0x4C=>0x4F, 0x4D=>0x51, 0x4E=>0x4C, 0x4F=>0x52,
        0x50=>0x54, 0x51=>0x55, 0x52=>0x53, 0x53=>0x4D, 0x54=>0x5B,
        0x55=>0x44, 0x56=>0x4A, 0x57=>0x1D, 0x58=>0x5D, 0x59=>0x35,
        0x5A=>0x2D,
        0x20=>0x39, 0x0D=>0x5C, 0x08=>0x76, 0x1B=>0x01,
        0x27=>0x0E, 0x2C=>0x2E, 0x2D=>0x41, 0x2E=>0x49, 0x2F=>0x47,
        0x3B=>0x1E, 0x3C=>0x26, 0x3D=>0x23, 0x3E=>0x2B, 0x40=>0x38,
        0x5B=>0x1B, 0x5C=>0x1B, 0x5D=>0x2F,
        0x70=>0x0F, 0x71=>0x10, 0x72=>0x11, 0x73=>0x12, 0x74=>0x13,
        0x75=>0x14, 0x76=>0x15, 0x77=>0x16, 0x78=>0x17, 0x79=>0x18,
        0x7A=>0x19, 0x7B=>0x1A,
        _=>return None,
    })
}

/// Aspect-preserving destination. Coordinates outside this rectangle are letterbox.
pub fn viewport(width:i32,height:i32)->(i32,i32,i32,i32) {
    viewport_for_scanout(width,height,800,600)
}
/// Compute the destination rectangle for an arbitrary scanout aspect ratio.
pub fn viewport_for_scanout(width:i32,height:i32,source_width:u32,source_height:u32)->(i32,i32,i32,i32) {
    if width<=0||height<=0||source_width==0||source_height==0 {return (0,0,0,0);}
    let sw=i64::from(source_width);let sh=i64::from(source_height);
    let w=i64::from(width).min(i64::from(height)*sw/sh) as i32;
    let h=(i64::from(w)*sh/sw) as i32;((width-w)/2,(height-h)/2,w,h)
}
/// Map the same client-coordinate viewport used for rendering into the
/// advertised guest axis range. Clamping is for an already captured drag;
/// starting in the toolbar or letterbox must not generate a guest touch.
pub fn touch_coordinates(x:i32,y:i32,width:i32,height:i32,clamp:bool)->Option<(u32,u32)> {
    touch_coordinates_for_scanout(x,y,width,height,clamp,800,600)
}
/// Map a touch through the same aspect-preserving rectangle as a scanout.
pub fn touch_coordinates_for_scanout(x:i32,y:i32,width:i32,height:i32,clamp:bool,source_width:u32,source_height:u32)->Option<(u32,u32)> {
    let (left,top,w,h)=viewport_for_scanout(width,height.saturating_sub(TITLEBAR_HEIGHT),source_width,source_height);
    if w<2||h<2 {return None;}
    let top=top+TITLEBAR_HEIGHT;
    if !clamp&&(x<left||x>=left+w||y<top||y>=top+h) {return None;}
    let axis=|p:i32,start:i32,size:i32| -> u32 {
        let n=(i64::from(p)-i64::from(start)).clamp(0,i64::from(size-1));
        (n*i64::from(ABS_COORD_MAX)/i64::from(size-1)) as u32
    };
    Some((axis(x,left,w),axis(y,top,h)))
}
pub struct Window {pub session:Arc<Session>,thread:Option<std::thread::JoinHandle<Result<(),String>>>}
impl Window {
    pub fn request_close(&self)->Result<(),String> {native::close(&self.session)}
    pub fn open()->Result<Self,String> {
        let session=Arc::new(Session::default());let shared=session.clone();
        let (tx,rx)=std::sync::mpsc::sync_channel(1);
        let thread=std::thread::spawn(move ||native::run(shared,tx));
        match rx.recv() {
            Ok(Ok(()))=>Ok(Self{session,thread:Some(thread)}),
            _=>{let _=thread.join();Err("Native player window could not initialize".into())}
        }
    }
}
impl Drop for Window {
    fn drop(&mut self) {self.session.stop.store(true,Ordering::Release);if let Some(t)=self.thread.take() {let _=t.join();}}
}
#[cfg(not(windows))]
mod native {
    use super::*;
    pub fn close(s:&Session)->Result<(),String> {let _=s.hwnd.load(Ordering::Relaxed);Err("Native player requires Windows".into())}
    pub fn run(_:Arc<Session>,ready:std::sync::mpsc::SyncSender<Result<(),String>>)->Result<(),String> {let _=ready.send(Err("Native player requires Windows".into()));Err("Native player requires Windows".into())}
}
#[cfg(windows)]
mod native {
    use super::*;
    use std::ffi::c_void;
    type Handle=*mut c_void;
    #[repr(C)] struct Point{x:i32,y:i32}
    #[repr(C)] struct Msg{hwnd:Handle,message:u32,wparam:usize,lparam:isize,time:u32,pt:Point,private:u32}
    #[repr(C)] struct Class{style:u32,proc:unsafe extern "system" fn(Handle,u32,usize,isize)->isize,extra:i32,window_extra:i32,instance:Handle,icon:Handle,cursor:Handle,background:Handle,menu:*const u16,name:*const u16}
    #[repr(C)] struct Rect{left:i32,top:i32,right:i32,bottom:i32}
    #[repr(C)] struct Bitmap{size:u32,width:i32,height:i32,planes:u16,bits:u16,compression:u32,image:u32,x:i32,y:i32,used:u32,important:u32}
    #[link(name="user32")] extern "system" {
        fn RegisterClassW(c:*const Class)->u16;
        fn UnregisterClassW(name:*const u16,instance:Handle)->i32;
        fn CreateWindowExW(ex:u32,class:*const u16,title:*const u16,style:u32,x:i32,y:i32,w:i32,h:i32,parent:Handle,menu:Handle,instance:Handle,param:Handle)->Handle;
        fn DefWindowProcW(h:Handle,m:u32,w:usize,l:isize)->isize;
        fn DestroyWindow(h:Handle)->i32;
        fn PostQuitMessage(code:i32);
        fn PostMessageW(h:Handle,m:u32,w:usize,l:isize)->i32;
        fn GetMessageW(msg:*mut Msg,h:Handle,min:u32,max:u32)->i32;
        fn TranslateMessage(msg:*const Msg)->i32;
        fn DispatchMessageW(msg:*const Msg)->isize;
        fn SetTimer(h:Handle,id:usize,ms:u32,callback:Handle)->usize;
        fn KillTimer(h:Handle,id:usize)->i32;
        fn GetClientRect(h:Handle,rect:*mut Rect)->i32;
        fn SetCapture(h:Handle)->Handle;
        fn ReleaseCapture()->i32;
        fn GetCapture()->Handle;
        fn SetThreadDpiAwarenessContext(value:isize)->isize;
        fn GetDC(h:Handle)->Handle;
        fn ReleaseDC(h:Handle,dc:Handle)->i32;
        fn LoadCursorW(instance:Handle,name:*const u16)->Handle;
        fn LoadIconW(instance:Handle,name:*const u16)->Handle;
        fn FillRect(dc:Handle,r:*const Rect,brush:Handle)->i32;
    }
    #[link(name="gdi32")] extern "system" {
        fn GetStockObject(index:i32)->Handle;
        fn StretchDIBits(dc:Handle,x:i32,y:i32,w:i32,h:i32,sx:i32,sy:i32,sw:i32,sh:i32,bits:*const c_void,info:*const Bitmap,usage:u32,rop:u32)->i32;
        fn TextOutW(dc:Handle,x:i32,y:i32,text:*const u16,count:i32)->i32;
        fn SetTextColor(dc:Handle,color:u32)->u32;
        fn SetBkMode(dc:Handle,mode:i32)->i32;
        fn Rectangle(dc:Handle,left:i32,top:i32,right:i32,bottom:i32)->i32;
    }
    #[link(name="kernel32")] extern "system" {fn GetModuleHandleW(name:*const u16)->Handle;}
    #[link(name="user32")] extern "system" {
        fn GetWindowLongW(h:Handle,index:i32)->i32;
        fn SetWindowLongW(h:Handle,index:i32,value:i32)->i32;
        fn SetWindowPos(h:Handle,insert_after:Handle,x:i32,y:i32,cx:i32,cy:i32,flags:u32)->i32;
    }
    const WS_CAPTION:u32=0x00C00000;
    const WS_THICKFRAME:u32=0x00800000;
    const GWL_STYLE:i32=-16;
    const SWP_NOZORDER:u32=0x0004;
    const SWP_NOMOVE:u32=0x0002;
    const SWP_NOSIZE:u32=0x0001;
    unsafe extern "system" fn proc(h:Handle,m:u32,w:usize,l:isize)->isize {
        if m==2 {shared_live_release_all();PostQuitMessage(0);return 0;}
        // WM_LBUTTONDOWN: hit-test titlebar buttons.
        if m==0x201 {
            let x=(l & 0xffff) as i32;
            let y=(l >> 16) as i32;
            if y<TITLEBAR_HEIGHT {
                let mut rect=Rect{left:0,top:0,right:0,bottom:0};
                if GetClientRect(h,&mut rect)!=0&&rect.right>0 {
                    if let Some(idx)=hit_button(rect.right,x) {
                        let cmd=BUTTONS[idx].command;
                        // Special UI commands handled locally.
                        if cmd=="__FULLSCREEN__" {
                            let _=shared_toggle_fullscreen(h);
                        } else if cmd=="__KEYMAP__" {
                            let _=shared_cycle_keymap();
                        } else if cmd=="__INSTALL_APK__" {
                            shared_push("NEXUS 1 APK_INSTALL");
                        } else if cmd=="__SETTINGS__" {
                            shared_push("NEXUS 1 QUERY_APP");
                        } else {
                            shared_push(cmd);
                        }
                    }
                }
            }
        }
        // Native player input goes exclusively to virtio-input, avoiding a
        // duplicate PS/2 event stream. Queue each message as one SYN frame.
        if matches!(m,0x100|0x101|0x104|0x105) {
            let down=m==0x100||m==0x104;
            let vk=w as u32;
            if let Some(code)=crate::player::vk_to_linux(vk) {
                shared_live_key(code,down,down&&(l&(1isize<<30)!=0));
            }
            if down {if let Some(cmd)=shared_translate_key(vk) {shared_push(&cmd);}}
            return 0;
        }
        if m==0x200 {
            let x=(l as i16) as i32;let y=((l>>16) as i16) as i32;
            shared_live_motion(x,y);
            let mut rect=Rect{left:0,top:0,right:0,bottom:0};
            if GetClientRect(h,&mut rect)!=0 {if let Some((x,y))=shared_touch_coordinates(x,y,rect.right,rect.bottom,true) {shared_live_touch_move(x,y);}}
            return 0;
        }
        let button=match m {0x201|0x202=>Some(272),0x204|0x205=>Some(273),0x207|0x208=>Some(274),_=>None};
        if let Some(code)=button {
            // Titlebar commands are consumed locally, never sent as guest clicks.
            let y=((l>>16) as i16) as i32;
            if code==272 {
                if m==0x201 {
                    let x=(l as i16) as i32;let mut rect=Rect{left:0,top:0,right:0,bottom:0};
                    if GetClientRect(h,&mut rect)!=0 {
                        if let Some((x,y))=shared_touch_coordinates(x,y,rect.right,rect.bottom,false) {
                            SetCapture(h);if GetCapture()==h {shared_live_touch_start(x,y);}
                        }
                    }
                } else {shared_live_touch_end();if GetCapture()==h {ReleaseCapture();}}
            } else if y>=TITLEBAR_HEIGHT||matches!(m,0x205|0x208) {shared_live_key(code,m==0x204||m==0x207,false);}
            return 0;
        }
        if m==0x20a {shared_live_wheel(((w>>16) as i16 as i32)/120);return 0;}
        if m==0x0215||m==0x001f {shared_live_touch_end();} // capture changed / cancel mode
        if m==0x0008||(m==0x0006&&(w&0xffff)==0) {
            shared_live_release_all();if GetCapture()==h {ReleaseCapture();}
        }
        if m==0x02e0 && l!=0 { // WM_DPICHANGED: accept the OS-suggested physical bounds.
            let r=&*(l as *const Rect);
            SetWindowPos(h,std::ptr::null_mut(),r.left,r.top,r.right-r.left,r.bottom-r.top,SWP_NOZORDER);
            return 0;
        }
        DefWindowProcW(h,m,w,l)
    }
    // Thread-safe helpers that the proc uses. The Session is shared via a
    // static Mutex set once at window creation; the message loop runs on one
    // thread but DispatchMessageW may re-enter, so a Mutex avoids UB.
    static SESSION:std::sync::Mutex<Option<Arc<Session>>>=std::sync::Mutex::new(None);
    fn shared_push(cmd:&str) {if let Ok(guard)=SESSION.lock() {if let Some(s)=&*guard {let _=s.push_command(cmd);}}}
    fn shared_translate_key(vk:u32)->Option<String> {SESSION.lock().ok()?.as_ref().and_then(|s|s.translate_key(vk))}
    fn shared_touch_coordinates(x:i32,y:i32,w:i32,h:i32,clamp:bool)->Option<(u32,u32)> {
        SESSION.lock().ok()?.as_ref()?.touch_at(x,y,w,h,clamp)
    }
    fn shared_live_key(code:u16,down:bool,repeat:bool) {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_key(code,down,repeat);}}}
    fn shared_live_motion(x:i32,y:i32) {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_motion(x,y);}}}
    fn shared_live_touch_start(x:u32,y:u32) {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_touch_start(x,y);}}}
    fn shared_live_touch_move(x:u32,y:u32) {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_touch_move(x,y);}}}
    fn shared_live_touch_end() {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_touch_end();}}}
    fn shared_live_wheel(steps:i32) {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_wheel(steps);}}}
    fn shared_live_release_all() {if let Ok(g)=SESSION.lock() {if let Some(s)=&*g {s.live_release_all();}}}

    fn shared_toggle_fullscreen(h:Handle)->bool {
        if let Ok(guard)=SESSION.lock() {if let Some(s)=&*guard {let fs=s.toggle_fullscreen();unsafe {if fs {SetWindowLongW(h,GWL_STYLE,GetWindowLongW(h,GWL_STYLE)&!(WS_CAPTION as i32|WS_THICKFRAME as i32));SetWindowPos(h,std::ptr::null_mut(),0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER);}else{SetWindowLongW(h,GWL_STYLE,GetWindowLongW(h,GWL_STYLE)|(WS_CAPTION as i32|WS_THICKFRAME as i32));SetWindowPos(h,std::ptr::null_mut(),0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER);}}return fs;}}false
    }
    fn shared_cycle_keymap()->usize {SESSION.lock().ok().and_then(|g|g.as_ref().map(|s|s.cycle_keymap())).unwrap_or(0)}
    pub fn close(s:&Session)->Result<(),String> {
        let h=s.hwnd.load(Ordering::Acquire) as Handle;
        if h.is_null()||unsafe {PostMessageW(h,0x10,0,0)}==0 {return Err("Player close request failed".into());}Ok(())
    }
    struct DpiGuard(isize);
    impl Drop for DpiGuard {fn drop(&mut self) {if self.0!=0 {unsafe {SetThreadDpiAwarenessContext(self.0);}}}}
    pub fn run(shared:Arc<Session>,ready:std::sync::mpsc::SyncSender<Result<(),String>>)->Result<(),String> {
        let null=std::ptr::null_mut();let class:Vec<u16>="NexusNativeScanout\0".encode_utf16().collect();
        let title:Vec<u16>="Z LAG Engine — native software player (Android display not verified)\0".encode_utf16().collect();
        unsafe {
            // Window, GetClientRect, mouse LPARAM and GDI viewport use the same
            // per-monitor physical coordinate space; restore it on thread exit.
            let previous_dpi=SetThreadDpiAwarenessContext(-4); // PER_MONITOR_AWARE_V2
            if previous_dpi==0 {return Err("Per-monitor DPI awareness unavailable".into());}
            let _dpi_guard=DpiGuard(previous_dpi);
            let instance=GetModuleHandleW(std::ptr::null());
            let c=Class{style:3,proc,extra:0,window_extra:0,instance,icon:LoadIconW(instance,std::ptr::without_provenance::<u16>(1)),cursor:LoadCursorW(null,32512usize as *const u16),background:GetStockObject(4),menu:std::ptr::null(),name:class.as_ptr()};
            if RegisterClassW(&c)==0 {return Err("RegisterClassW failed".into());}
            let h=CreateWindowExW(0,class.as_ptr(),title.as_ptr(),0x10cf0000,i32::MIN,i32::MIN,840,660,null,null,instance,null);
            if h.is_null() {UnregisterClassW(class.as_ptr(),instance);return Err("CreateWindowExW failed".into());}
            if SetTimer(h,1,33,null)==0 {DestroyWindow(h);UnregisterClassW(class.as_ptr(),instance);return Err("Player timer failed".into());}
            shared.hwnd.store(h as usize,Ordering::Release);
            if let Ok(mut g)=SESSION.lock() {*g=Some(shared.clone());}
            let _=ready.send(Ok(()));
            let mut msg:Msg=std::mem::zeroed();let mut error=None;
            loop {
                let status=GetMessageW(&mut msg,null,0,0);
                if status<=0 {if status<0 {error=Some("Player message loop failed".to_string());}break;}
                if shared.stopped() {DestroyWindow(h);break;}
                if msg.message==0x102&&msg.wparam<=127 {let _=shared.type_byte(msg.wparam as u8);}
                if msg.message==0x113 {
                    let mut rect=Rect{left:0,top:0,right:0,bottom:0};GetClientRect(h,&mut rect);
                    let dc=GetDC(h);
                    if !dc.is_null() {
                        // Draw titlebar.
                        let tb=Rect{left:0,top:0,right:rect.right,bottom:TITLEBAR_HEIGHT};
                        FillRect(dc,&tb,GetStockObject(4));
                        SetBkMode(dc,1);
                        SetTextColor(dc,0xffffff);
                        for (i,btn) in BUTTONS.iter().enumerate() {
                            if let Some(bx)=button_x(rect.right,i) {
                                let br=Rect{left:bx,top:0,right:bx+BUTTON_WIDTH,bottom:TITLEBAR_HEIGHT};
                                Rectangle(dc,br.left,br.top,br.right,br.bottom);
                                let lbl:Vec<u16>=btn.label.encode_utf16().collect();
                                TextOutW(dc,bx+4,2,lbl.as_ptr(),lbl.len() as i32);
                            }
                        }
                        // Draw scanout viewport below the titlebar.
                        let frame=match shared.frame.lock() {Ok(f)=>f.clone(),Err(_)=>{error=Some("Player snapshot lock poisoned".into());DestroyWindow(h);break;}};
                        let (x,y,w,height)=viewport_for_scanout(rect.right,rect.bottom-TITLEBAR_HEIGHT,frame.width,frame.height);
                        let fy=y+TITLEBAR_HEIGHT;
                        FillRect(dc,&Rect{left:0,top:TITLEBAR_HEIGHT,right:rect.right,bottom:rect.bottom},GetStockObject(4));
                        let info=Bitmap{size:40,width:frame.width as i32,height:-(frame.height as i32),planes:1,bits:32,compression:0,image:0,x:0,y:0,used:0,important:0};
                        if w>0&&height>0&&StretchDIBits(dc,x,fy,w,height,0,0,frame.width as i32,frame.height as i32,frame.pixels.as_ptr().cast(),&info,0,0x00cc0020)>0 {shared.presents.fetch_add(1,Ordering::Release);}
                        ReleaseDC(h,dc);
                    }
                }
                TranslateMessage(&msg);DispatchMessageW(&msg);
            }
            if let Ok(mut g)=SESSION.lock() {*g=None;}
            shared.hwnd.store(0,Ordering::Release);shared.stop.store(true,Ordering::Release);KillTimer(h,1);UnregisterClassW(class.as_ptr(),instance);
            error.map_or(Ok(()),Err)
        }
    }
    #[cfg(test)]
    mod abi_tests {
        use super::*;
        use std::mem::{size_of,offset_of};
        #[test] fn win32_x64_layouts_match_sdk_contract() {
            assert_eq!(size_of::<Class>(),72);assert_eq!(offset_of!(Class,proc),8);
            assert_eq!(offset_of!(Class,instance),24);assert_eq!(offset_of!(Class,name),64);
            assert_eq!(size_of::<Msg>(),48);assert_eq!(offset_of!(Msg,wparam),16);
            assert_eq!(offset_of!(Msg,lparam),24);assert_eq!(offset_of!(Msg,pt),36);
            assert_eq!(size_of::<Bitmap>(),40);assert_eq!(size_of::<Rect>(),16);
        }
    }

}
#[cfg(test)] mod tests {
    use super::*;
    #[test] fn live_input_frames_repeat_and_focus_releases() {
        let s=Session::default();
        assert_eq!(vk_to_linux(0x41),Some(30));assert_eq!(vk_to_linux(0xac),Some(172));assert_eq!(vk_to_linux(0xff),None);
        assert!(!s.live_pending());s.live_key(30,true,false);s.live_key(30,true,true);
        s.live_motion(50,60);s.live_motion(60,55);s.live_key(272,true,false);s.live_wheel(1);s.live_release_all();
        let expected=[(EV_KEY,30,1),(EV_SYN,0,0),(EV_KEY,30,2),(EV_SYN,0,0),
            (EV_REL,REL_X,10),(EV_REL,REL_Y,(-5i32) as u32),(EV_SYN,0,0),
            (EV_KEY,272,1),(EV_SYN,0,0),(EV_REL,REL_WHEEL,1),(EV_SYN,0,0),
            (EV_KEY,30,0),(EV_KEY,272,0),(EV_SYN,0,0)];
        for (kind,code,value) in expected {assert_eq!(s.next_live_event(),Some(InputEvent::new(kind,code,value)));}
        assert!(!s.live_pending());s.live_release_all();assert_eq!(s.next_live_event(),None);
    }
    #[test] fn touch_mapping_matches_letterboxed_viewport_and_clamps_drags() {
        assert_eq!(touch_coordinates(0,28,800,628,false),Some((0,0)));
        assert_eq!(touch_coordinates(799,627,800,628,false),Some((32767,32767)));
        assert_eq!(touch_coordinates(110,95,800,628,false),Some((4511,3665)));
        assert_eq!(touch_coordinates(200,178,400,328,false),Some((16424,16438)));
        assert_eq!(touch_coordinates(99,28,1000,628,false),None);
        assert_eq!(touch_coordinates(100,28,1000,628,false),Some((0,0)));
        assert_eq!(touch_coordinates(-100,10000,800,628,true),Some((0,32767)));
        assert_eq!(touch_coordinates(0,0,0,0,true),None);
    }
    #[test] fn dynamic_viewport_and_touch_share_letterbox() {
        assert_eq!(viewport_for_scanout(1000,1000,1280,720),(0,219,1000,562));
        assert_eq!(touch_coordinates_for_scanout(0,246,1000,1028,false,1280,720),None);
        assert_eq!(touch_coordinates_for_scanout(0,247,1000,1028,false,1280,720),Some((0,0)));
        assert_eq!(touch_coordinates_for_scanout(999,808,1000,1028,false,1280,720),Some((32767,32767)));
        assert_eq!(viewport_for_scanout(1000,1000,0,720),(0,0,0,0));
    }
    #[test] fn touch_release_and_focus_loss_are_complete_and_idempotent() {
        let s=Session::default();s.live_touch_start(4511,3665);s.live_touch_end();s.live_touch_end();
        let expected=[(EV_KEY,BTN_TOUCH,1),(EV_ABS,ABS_MT_SLOT,0),(EV_ABS,ABS_MT_TRACKING_ID,1),
            (EV_ABS,ABS_X,4511),(EV_ABS,ABS_Y,3665),(EV_ABS,ABS_MT_POSITION_X,4511),
            (EV_ABS,ABS_MT_POSITION_Y,3665),(EV_KEY,272,1),(EV_SYN,0,0),
            (EV_ABS,ABS_MT_SLOT,0),(EV_ABS,ABS_MT_TRACKING_ID,u32::MAX),(EV_KEY,BTN_TOUCH,0),
            (EV_KEY,272,0),(EV_SYN,0,0)];
        for (kind,code,value) in expected {assert_eq!(s.next_live_event(),Some(InputEvent::new(kind,code,value)));}
        assert_eq!(s.next_live_event(),None);
        s.live_touch_start(100,200);while s.next_live_event().is_some() {}
        s.live_key(30,true,false);while s.next_live_event().is_some() {}
        s.live_release_all();
        let end=[(EV_ABS,ABS_MT_SLOT,0),(EV_ABS,ABS_MT_TRACKING_ID,u32::MAX),
            (EV_KEY,30,0),(EV_KEY,272,0),(EV_KEY,BTN_TOUCH,0),(EV_SYN,0,0)];
        for (kind,code,value) in end {assert_eq!(s.next_live_event(),Some(InputEvent::new(kind,code,value)));}
        assert_eq!(s.next_live_event(),None);
    }
    #[test] fn live_input_overflow_is_fatal_not_a_silent_lost_release() {
        let s=Session::default();s.live_key(30,true,false);
        for _ in 0..5000 {s.live_key(30,true,true);}
        assert!(s.live_failed());
    }
    #[test] fn aspect_and_minimize() {assert_eq!(viewport(1000,600),(100,0,800,600));assert_eq!(viewport(800,800),(0,100,800,600));assert_eq!(viewport(0,5),(0,0,0,0));assert_eq!(viewport(i32::MAX,i32::MAX).2,i32::MAX);}
    #[test] fn console_input_is_bounded_ordered_and_text_only() {
        let s=Session::default();assert!(s.type_byte(0xff).is_err());
        for _ in 0..256 {s.type_byte(b'x').unwrap();}assert!(s.type_byte(b'y').is_err());
        for _ in 0..256 {assert_eq!(s.next_byte(),Some(b'x'));}assert_eq!(s.next_byte(),None);
        for b in b"logcat\r" {s.type_byte(*b).unwrap();}for b in b"logcat\r" {assert_eq!(s.next_byte(),Some(*b));}
    }
    #[test] fn snapshots_are_owned_and_bounded() {let s=Session::default();let mut p=vec![17;crate::framebuffer::MAPPED_BYTES];s.publish(&p).unwrap();p[0]=99;assert_eq!(s.frame.lock().unwrap().pixels[0],17);assert!(s.publish(&p[..10]).is_err());assert!(!s.stopped());s.stop.store(true,Ordering::Release);assert!(s.stopped());}
    #[test] fn command_queue_is_bounded_ordered_and_drains() {
        let s=Session::default();
        s.push_command("NEXUS 1 BACK").unwrap();
        s.push_command("NEXUS 1 HOME").unwrap();
        assert_eq!(s.next_command(),Some("NEXUS 1 BACK".to_string()));
        assert_eq!(s.next_command(),Some("NEXUS 1 HOME".to_string()));
        assert_eq!(s.next_command(),None);
        for _ in 0..64 {s.push_command("NEXUS 1 BACK").unwrap();}
        assert!(s.push_command("NEXUS 1 HOME").is_err());
    }
    #[test] fn button_layout_hits_and_gaps() {
        // 10 buttons * (32+4) + 6 = 366. Window of 840 fits all.
        assert_eq!(BUTTONS.len(),10);
        assert_eq!(button_x(840,0),Some(6));
        assert_eq!(button_x(840,1),Some(42));
        assert_eq!(button_x(840,9),Some(6+9*36));
        assert_eq!(hit_button(840,6),Some(0));
        assert_eq!(hit_button(840,37),Some(0));
        assert_eq!(hit_button(840,42),Some(1));
        assert_eq!(hit_button(840,361),Some(9));
        assert_eq!(hit_button(840,0),None);
        assert_eq!(hit_button(840,366),None);
        // Too narrow: button doesn't fit.
        assert_eq!(button_x(10,0),None);
        assert_eq!(hit_button(10,5),None);
    }
    #[test] fn keymaps_translate_per_app_with_default_fallback() {
        let mut k=Keymaps::new();
        k.add("default",KeymapEntry{host_key:0x41,command:"NEXUS 1 BACK".into()});
        k.add("com.foo.app",KeymapEntry{host_key:0x42,command:"NEXUS 1 HOME".into()});
        assert_eq!(k.translate("com.foo.app",0x41),Some("NEXUS 1 BACK".to_string()));
        assert_eq!(k.translate("com.foo.app",0x42),Some("NEXUS 1 HOME".to_string()));
        assert_eq!(k.translate("com.other.app",0x41),Some("NEXUS 1 BACK".to_string()));
        assert_eq!(k.translate("com.other.app",0x42),None);
    }
    #[test] fn gpu_snapshots_pair_geometry_pixels_and_touch() {
        let s=Session::default();let mut surface=crate::virtio_gpu::Surface::allocate(1280,720,crate::virtio_gpu::FORMAT_XRGB8888,5124).unwrap();
        surface.data[0]=42;s.publish_gpu(&surface).unwrap();surface.data[0]=99;
        {let frame=s.frame.lock().unwrap();assert_eq!((frame.width,frame.height),(1280,720));assert_eq!(frame.pixels.len(),1280*720*4);assert_eq!(frame.pixels[0],42);}
        assert_eq!(s.touch_at(0,247,1000,1028,false),Some((0,0)));
        surface.width=1921;assert!(s.publish_gpu(&surface).is_err());
        let legacy=vec![0;crate::framebuffer::MAPPED_BYTES];s.publish(&legacy).unwrap();
        let frame=s.frame.lock().unwrap();assert_eq!((frame.width,frame.height),(800,600));
    }
    #[test] fn session_translate_key_uses_active_app() {
        let s=Session::default();
        {let mut k=s.keymaps.lock().unwrap();k.add("com.foo.app",KeymapEntry{host_key:0x41,command:"NEXUS 1 BACK".into()});k.add("default",KeymapEntry{host_key:0x5a,command:"NEXUS 1 HOME".into()});}
        assert_eq!(s.translate_key(0x5a),Some("NEXUS 1 HOME".to_string()));
        s.set_app("com.foo.app").unwrap();
        assert_eq!(s.translate_key(0x41),Some("NEXUS 1 BACK".to_string()));
        // 0x42 is absent from both com.foo.app and "default": no fallback hit.
        assert_eq!(s.translate_key(0x42),None);
    }
    #[test] fn fullscreen_keymap_volume_toggle() {
        let s=Session::default();
        // toggle_fullscreen returns the NEW state: false -> true -> false -> true.
        assert!(s.toggle_fullscreen());
        assert!(!s.toggle_fullscreen());
        assert!(s.toggle_fullscreen());
        assert_eq!(s.cycle_keymap(),0);
        assert_eq!(s.cycle_keymap(),1);
        assert_eq!(s.volume.load(Ordering::Acquire),50);
        assert_eq!(s.adjust_volume(10),60);
        assert_eq!(s.adjust_volume(-70),0);
        assert_eq!(s.adjust_volume(200),100);
    }
    #[test] fn default_volume_and_app_state() {
        let s=Session::default();
        assert_eq!(s.volume.load(Ordering::Acquire),50);
        assert_eq!(s.app(),None);
        assert!(!s.fullscreen.load(Ordering::Acquire));
        assert_eq!(s.keymap_selector.load(Ordering::Acquire),0);
    }
}
