// build.rs — eBPF programs are optional.
//
// The default build is a pure userspace daemon: no clang, no libbpf, no
// vmlinux.h. eBPF sits behind the `bpf` feature because it needs a
// toolchain most machines do not have, and a system-info daemon must
// build anywhere.

use std::process::Command;

const PROGRAMS: [&str; 5] = [
    "exec_tracer",
    "net_filter",
    "fs_monitor",
    "syscall_audit",
    "lsm_hooks",
];

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=bpf/");

    // Nothing to do unless the feature was asked for.
    if std::env::var_os("CARGO_FEATURE_BPF").is_none() {
        return;
    }

    let out_dir = std::path::PathBuf::from(
        std::env::var("OUT_DIR").expect("OUT_DIR is set by cargo"),
    );
    let bpf_dir = std::path::Path::new("bpf");

    for program in PROGRAMS {
        let source = bpf_dir.join(format!("{program}.c"));
        if !source.exists() {
            continue;
        }
        println!("cargo:rerun-if-changed={}", source.display());

        let object = out_dir.join(format!("{program}.o"));
        let status = Command::new("clang")
            .args(["-O2", "-g", "-target", "bpfel", "-c"])
            .arg(&source)
            .arg("-o")
            .arg(&object)
            .status()
            .unwrap_or_else(|error| {
                panic!("cannot run clang for {program}: {error}")
            });
        assert!(status.success(), "clang failed for {}", source.display());
    }
}
