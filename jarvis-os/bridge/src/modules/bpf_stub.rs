//! Honest fallback for bridge builds without the optional eBPF feature.

use crate::modules::{result_ok, ModuleHandler};
use async_trait::async_trait;
use serde_json::Value;

pub struct BpfModule;

impl BpfModule {
    pub fn new() -> Self {
        Self
    }
}

impl Default for BpfModule {
    fn default() -> Self {
        Self::new()
    }
}

#[async_trait]
impl ModuleHandler for BpfModule {
    async fn handle(&self, method: &str, _params: &Value) -> Result<Value, String> {
        match method {
            "status" => Ok(result_ok(serde_json::json!({
                "loaded": false,
                "available": false,
                "programs": [],
                "reason": "bridge was built without the `bpf` feature",
            }))),
            _ => Err(
                "eBPF support is not compiled into this bridge; rebuild with `--features bpf`"
                    .to_string(),
            ),
        }
    }
}
