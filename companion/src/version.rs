//! Autonomous release this companion binary was built for (same as the download name).

pub fn autonomous_version() -> &'static str {
    env!("AUTONOMOUS_VERSION")
}
