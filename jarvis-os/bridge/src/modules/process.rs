//! Process information module.

use crate::modules::{ModuleHandler, result_ok, param_optional_u64, param_optional_string};
use async_trait::async_trait;
use serde_json::Value;
use std::fs;

pub struct ProcessModule;

#[async_trait]
impl ModuleHandler for ProcessModule {
    async fn handle(&self, method: &str, params: &Value) -> Result<Value, String> {
        match method {
            "list" => self.process_list(params).await,
            "info" => self.process_info(params).await,
            "tree" => self.process_tree().await,
            _ => Err(format!("Unknown process method: {}", method)),
        }
    }
}

impl ProcessModule {
    async fn process_list(&self, params: &Value) -> Result<Value, String> {
        let limit = param_optional_u64(params, "limit").unwrap_or(100) as usize;
        let sort_by = param_optional_string(params, "sort_by").unwrap_or("cpu".to_string());
        
        let mut processes = Vec::new();
        
        if let Ok(entries) = fs::read_dir("/proc") {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().to_string();
                if let Ok(pid) = name.parse::<u32>() {
                    if let Ok(proc_info) = Self::read_process_info(pid) {
                        processes.push(proc_info);
                    }
                }
            }
        }
        
        // CPU percentage is a delta between two samples; with one read
        // every process ties at zero and sorting by CPU means nothing.
        // Take the samples before sorting.
        let pids: Vec<u32> = processes
            .iter()
            .filter_map(|p| p.get("pid").and_then(|v| v.as_u64()).map(|v| v as u32))
            .collect();

        let before: std::collections::HashMap<u32, u64> = pids
            .iter()
            .filter_map(|pid| Self::read_cpu_ticks(*pid).map(|ticks| (*pid, ticks)))
            .collect();
        tokio::time::sleep(std::time::Duration::from_millis(200)).await;
        let after: std::collections::HashMap<u32, u64> = pids
            .iter()
            .filter_map(|pid| Self::read_cpu_ticks(*pid).map(|ticks| (*pid, ticks)))
            .collect();

        let ticks_per_second = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
        let ticks_per_second = if ticks_per_second > 0 {
            ticks_per_second as f64
        } else {
            100.0
        };
        let elapsed_ticks = (0.2 * ticks_per_second).max(1.0);

        for process in processes.iter_mut() {
            let pid = match process.get("pid").and_then(|v| v.as_u64()) {
                Some(pid) => pid as u32,
                None => continue,
            };
            let (start, end) = match (before.get(&pid), after.get(&pid)) {
                (Some(start), Some(end)) => (*start, *end),
                _ => continue,
            };
            let delta = end.saturating_sub(start) as f64;
            let percent = (delta / elapsed_ticks * 100.0 * 10.0).round() / 10.0;
            process["cpu_percent"] = serde_json::json!(percent);
        }

        // Sort
        match sort_by.as_str() {
            "cpu" => processes.sort_by(|a, b| b.get("cpu_percent").and_then(|v| v.as_f64()).unwrap_or(0.0)
                .partial_cmp(&a.get("cpu_percent").and_then(|v| v.as_f64()).unwrap_or(0.0))
                .unwrap_or(std::cmp::Ordering::Equal)),
            "memory" => processes.sort_by(|a, b| b.get("memory_rss").and_then(|v| v.as_u64()).unwrap_or(0)
                .cmp(&a.get("memory_rss").and_then(|v| v.as_u64()).unwrap_or(0))),
            "pid" => processes.sort_by(|a, b| a.get("pid").and_then(|v| v.as_u64()).unwrap_or(0)
                .cmp(&b.get("pid").and_then(|v| v.as_u64()).unwrap_or(0))),
            _ => {}
        }
        
        if processes.len() > limit {
            processes.truncate(limit);
        }
        
        Ok(result_ok(serde_json::json!({"processes": processes, "count": processes.len()})))
    }

    async fn process_info(&self, params: &Value) -> Result<Value, String> {
        let pid = param_optional_u64(params, "pid").ok_or("pid parameter required")? as u32;
        
        let info = Self::read_process_info(pid)?;
        Ok(result_ok(info))
    }

    async fn process_tree(&self) -> Result<Value, String> {
        let mut processes = std::collections::HashMap::new();
        
        if let Ok(entries) = fs::read_dir("/proc") {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().to_string();
                if let Ok(pid) = name.parse::<u32>() {
                    if let Ok(proc_info) = Self::read_process_info(pid) {
                        processes.insert(pid, proc_info);
                    }
                }
            }
        }
        
        // Build tree
        let mut children: std::collections::HashMap<u32, Vec<u32>> = std::collections::HashMap::new();
        let mut roots = Vec::new();
        
        for (pid, info) in &processes {
            if let Some(ppid) = info.get("ppid").and_then(|v| v.as_u64()) {
                children.entry(ppid as u32).or_default().push(*pid);
            } else {
                roots.push(*pid);
            }
        }
        
        fn build_tree(
            pid: u32,
            processes: &std::collections::HashMap<u32, Value>,
            children: &std::collections::HashMap<u32, Vec<u32>>,
        ) -> Value {
            let mut node = processes.get(&pid).cloned().unwrap_or(serde_json::json!({}));
            if let Some(child_pids) = children.get(&pid) {
                let child_nodes: Vec<Value> = child_pids.iter()
                    .map(|cpid| build_tree(*cpid, processes, children))
                    .collect();
                node["children"] = serde_json::json!(child_nodes);
            }
            node
        }
        
        let tree: Vec<Value> = roots.iter()
            .map(|pid| build_tree(*pid, &processes, &children))
            .collect();
        
        Ok(result_ok(serde_json::json!({"tree": tree})))
    }

    /// `utime + stime` for a pid, in clock ticks.
    fn read_cpu_ticks(pid: u32) -> Option<u64> {
        let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        // Parse from after the last ')': `comm` may contain spaces.
        let rest = stat.rsplit_once(')')?.1;
        let fields: Vec<&str> = rest.split_whitespace().collect();
        // `rest` starts at field 3 (state); utime is field 14.
        let utime = fields.get(11)?.parse::<u64>().ok()?;
        let stime = fields.get(12)?.parse::<u64>().ok()?;
        Some(utime + stime)
    }

    fn read_process_info(pid: u32) -> Result<Value, String> {
        let stat_path = format!("/proc/{}/stat", pid);
        let status_path = format!("/proc/{}/status", pid);
        let cmdline_path = format!("/proc/{}/cmdline", pid);
        let exe_path = format!("/proc/{}/exe", pid);
        let cwd_path = format!("/proc/{}/cwd", pid);
        
        // Read stat. `comm` (field 2) is wrapped in parentheses and may
        // itself contain spaces and parentheses — "Web Content", for
        // example. Splitting the whole line on whitespace shifts every
        // later field, so parse from after the last ')'.
        let stat_content = fs::read_to_string(&stat_path).map_err(|e| e.to_string())?;
        let rest = stat_content
            .rsplit_once(')')
            .map(|(_, rest)| rest)
            .ok_or_else(|| "Invalid stat format".to_string())?;
        let fields: Vec<&str> = rest.split_whitespace().collect();

        // `rest` starts at field 3 (state); utime is field 14.
        if fields.len() < 22 {
            return Err("Invalid stat format".to_string());
        }

        let ppid = fields[1].parse::<u32>().unwrap_or(0);
        let vsize = fields[20].parse::<u64>().unwrap_or(0);
        let rss = fields[21].parse::<u64>().unwrap_or(0);
        
        // Read cmdline
        let cmdline = fs::read_to_string(&cmdline_path).unwrap_or_default();
        let cmdline: Vec<String> = cmdline.split('\0').filter(|s| !s.is_empty()).map(|s| s.to_string()).collect();
        
        // Read status for memory info
        let mut uid = 0u32;
        let mut gid = 0u32;
        let mut state = String::new();
        let mut threads = 0u32;
        
        if let Ok(status_content) = fs::read_to_string(&status_path) {
            for line in status_content.lines() {
                if line.starts_with("Uid:") {
                    let parts: Vec<&str> = line.split_whitespace().collect();
                    if parts.len() >= 2 {
                        uid = parts[1].parse().unwrap_or(0);
                    }
                } else if line.starts_with("Gid:") {
                    let parts: Vec<&str> = line.split_whitespace().collect();
                    if parts.len() >= 2 {
                        gid = parts[1].parse().unwrap_or(0);
                    }
                } else if line.starts_with("State:") {
                    state = line["State:".len()..].trim().split_whitespace().next().unwrap_or("").to_string();
                } else if line.starts_with("Threads:") {
                    let parts: Vec<&str> = line.split_whitespace().collect();
                    if parts.len() >= 2 {
                        threads = parts[1].parse().unwrap_or(0);
                    }
                }
            }
        }
        
        // A kernel thread has no cmdline, so fall back to comm — the
        // name the kernel itself uses. Without this every kthread shows
        // up nameless.
        let comm = fs::read_to_string(format!("/proc/{pid}/comm"))
            .map(|s| s.trim().to_string())
            .unwrap_or_default();
        let name = if !comm.is_empty() {
            comm
        } else {
            cmdline.first().cloned().unwrap_or_default()
        };
        
        // Read exe link
        let exe = fs::read_link(&exe_path).ok().and_then(|p| p.to_str().map(|s| s.to_string()));
        let cwd = fs::read_link(&cwd_path).ok().and_then(|p| p.to_str().map(|s| s.to_string()));
        
        // CPU percentage is filled in by `process_list`, which can take
        // two samples. One read is always zero by definition.
        let cpu_percent = 0.0;
        
        Ok(serde_json::json!({
            "pid": pid,
            "ppid": ppid,
            "name": name,
            "cmdline": cmdline,
            "state": state,
            "uid": uid,
            "gid": gid,
            "threads": threads,
            "cpu_percent": cpu_percent,
            "memory_vsize": vsize,
            "memory_rss": rss * 4096, // pages to bytes
            "exe": exe,
            "cwd": cwd,
        }))
    }
}