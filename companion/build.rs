//! Embed the Autonomous release version (download name), not the Cargo crate version.
//! Set by `companion_build.py` via `AUTONOMOUS_VERSION`; falls back to parsing
//! `../autonomous/__init__.py` for local `cargo build`.

use std::path::PathBuf;

fn main() {
    let ver = std::env::var("AUTONOMOUS_VERSION")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(read_autonomous_init_version)
        .unwrap_or_else(|| "dev".to_string());
    println!("cargo:rustc-env=AUTONOMOUS_VERSION={ver}");
    println!("cargo:rerun-if-env-changed=AUTONOMOUS_VERSION");
    if let Ok(manifest) = std::env::var("CARGO_MANIFEST_DIR") {
        let init = PathBuf::from(manifest).join("../autonomous/__init__.py");
        println!("cargo:rerun-if-changed={}", init.display());
    }
}

fn read_autonomous_init_version() -> Option<String> {
    let manifest = std::env::var_os("CARGO_MANIFEST_DIR")?;
    let path = PathBuf::from(manifest).join("../autonomous/__init__.py");
    let text = std::fs::read_to_string(path).ok()?;
    for line in text.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix("__version__") {
            let rest = rest.trim().trim_start_matches('=').trim();
            let quote = rest.chars().next()?;
            if quote != '"' && quote != '\'' {
                continue;
            }
            let inner = rest.trim_start_matches(quote).trim_end_matches(quote);
            if !inner.is_empty() {
                return Some(inner.to_string());
            }
        }
    }
    None
}
