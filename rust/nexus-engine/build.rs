use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    let icon = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../assets/nexus-engine.ico");
    println!("cargo:rerun-if-changed={}", icon.display());
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") ||
       env::var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc") {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let rc = out.join("z-lag-icon.rc");
    let res = out.join("z-lag-icon.res");
    assert!(icon.is_file(), "missing application icon");
    fs::write(&rc, format!("1 ICON \"{}\"\n", icon.display().to_string().replace('\\', "/")))
        .expect("cannot write icon resource script");
    let status = Command::new("rc.exe").arg("/nologo")
        .arg(format!("/fo{}", res.display())).arg(&rc).status()
        .expect("Windows resource compiler rc.exe is required");
    assert!(status.success(), "Windows icon resource compilation failed");
    println!("cargo:rustc-link-arg-bin=nexus-engine={}", res.display());
}
