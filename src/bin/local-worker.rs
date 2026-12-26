//! Local, review-only patch queue. No generated program or command is run.
use serde_json::{Value, json};
use std::os::unix::fs::DirBuilderExt;
use std::{
    env,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn private(path: &Path) -> Result<()> {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(path)?;
    Ok(())
}
fn enqueue(
    root: &Path,
    file: &str,
    range: &str,
    task: &str,
    required: Option<&String>,
    repair: bool,
) -> Result<()> {
    if !file.starts_with("src/")
        || !file.ends_with(".rs")
        || file.contains("..")
        || !file
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/_-.".contains(&b))
        || !Path::new(file)
            .canonicalize()?
            .starts_with(env::current_dir()?.canonicalize()?)
    {
        return Err("Choose a relative src/*.rs file inside this project".into());
    }
    let (a, b) = range.split_once(':').ok_or("Expected START:END")?;
    let (a, b) = (a.parse::<usize>()?, b.parse::<usize>()?);
    let mut source = String::new();
    File::open(file)?.take(65537).read_to_string(&mut source)?;
    if source.len() > 65536
        || !source.ends_with('\n')
        || source.contains('\r')
        || a == 0
        || a > b
        || b > source.lines().count()
        || task.trim().is_empty()
        || task.len() > 1000
        || required.is_some_and(|r| r.trim().is_empty() || r.len() > 256 || source.contains(r))
    {
        return Err("Check line range, task, and LF-terminated source (64 KiB maximum)".into());
    }
    let id = SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_nanos()
        .to_string();
    let tmp = root.join(format!(".{id}"));
    fs::create_dir(&tmp)?;
    fs::write(
        tmp.join("job.json"),
        serde_json::to_vec(
            &json!({"source":source,"file":file,"a":a,"b":b,"task":task,"required":required,"repair":repair}),
        )?,
    )?;
    fs::rename(tmp, root.join(format!("{id}.queued")))?;
    println!("{id}");
    Ok(())
}
fn replace(source: &str, a: usize, b: usize, answer: &str) -> Result<String> {
    let text = answer.trim_matches('\n');
    let code = if text.trim().starts_with("```") {
        text.trim()
            .split_once('\n')
            .and_then(|(_, s)| s.strip_suffix("```"))
            .ok_or("Bad code fence")?
    } else {
        text
    };
    if code.trim().is_empty()
        || code.len() > 8192
        || code.contains("```")
        || code
            .chars()
            .any(|c| c.is_control() && c != '\n' && c != '\t')
    {
        return Err("Invalid replacement".into());
    }
    if a == 0 || a > b {
        return Err("Invalid range".into());
    }
    let mut lines = source.split_inclusive('\n');
    let mut offset = 0;
    let mut start = 0;
    for n in 1..=b {
        if n == a {
            start = offset;
        }
        offset += lines.next().ok_or("Invalid range")?.len();
    }
    let output = format!(
        "{}{}\n{}",
        &source[..start],
        code.trim_end(),
        &source[offset..]
    );
    if code.trim() == source[start..offset].trim() {
        return Err("No change".into());
    }
    Ok(output)
}
fn generate(prompt: &str) -> Result<String> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(55)))
        .build()
        .into();
    let mut response=agent.post("http://127.0.0.1:18081/v1/chat/completions").send_json(json!({
 "model":"default_model","temperature":0.1,"max_tokens":768,"stream":false,
 "messages":[{"role":"system","content":"Return only Rust source replacing the selected lines. No explanations. Keep unrelated code and tests unchanged."},{"role":"user","content":prompt}]}))?;
    let data: Value = response
        .body_mut()
        .with_config()
        .limit(131072)
        .read_json()?;
    response_code(&data)
}
fn response_code(data: &Value) -> Result<String> {
    let choice = data["choices"].get(0).ok_or("No model choices")?;
    if choice["finish_reason"] != "stop" {
        return Err("Incomplete model response".into());
    }
    Ok(choice["message"]["content"]
        .as_str()
        .filter(|c| !c.trim().is_empty())
        .ok_or("Missing code")?
        .into())
}
// Check a standalone snapshot without Cargo, linking or running the proposal.
fn diagnose(dir: &Path, file: &str) -> Result<Option<String>> {
    let source = fs::read_to_string(dir.join(file))?;
    if source.contains(['#', '!'])
        || source
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .any(|word| matches!(word, "mod" | "extern" | "unsafe"))
    {
        return Err(
            "Repair requires standalone safe Rust without macros, attributes or modules".into(),
        );
    }
    let out = Command::new(option_env!("WORKER_TIMEOUT").unwrap_or("timeout"))
        .current_dir(dir)
        .args([
            "12",
            option_env!("WORKER_RUSTC").unwrap_or("rustc"),
            "--edition=2024",
            "--crate-type=lib",
            "--emit=metadata",
            "--error-format=short",
            "--cap-lints=allow",
            "-o",
            "check.rmeta",
            file,
        ])
        .output()?;
    if out.status.success() {
        return Ok(None);
    }
    if out.status.code() != Some(1) {
        return Err("Compiler unavailable or timed out".into());
    }
    let errors = String::from_utf8_lossy(&out.stderr);
    let summary = errors
        .lines()
        .filter(|s| s.contains(": error"))
        .take(3)
        .collect::<Vec<_>>()
        .join("\n");
    if summary.is_empty() {
        return Err("No usable diagnostic".into());
    }
    Ok(Some(summary.chars().take(500).collect()))
}

#[test]
fn compiler_feedback() {
    let dir = env::temp_dir().join(format!("local-ai-check-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let check = |s: &str| {
        fs::write(dir.join("test.rs"), s).unwrap();
        diagnose(&dir, "test.rs")
    };
    assert!(
        check("fn f(x:i32)->i32{x.clamp(0..=100)}")
            .unwrap()
            .unwrap()
            .contains("E0061")
    );
    assert!(check("fn f(x:i32)->i32{x.clamp(0,100)}").unwrap().is_none());
    assert!(check("mod secret;").is_err());
    assert!(check("include!(\"other.rs\");").is_err());
    fs::remove_dir_all(dir).unwrap();
}

fn attempt(dir: &Path) -> Result<()> {
    let job: Value = serde_json::from_slice(&fs::read(dir.join("job.json"))?)?;
    let source = job["source"].as_str().ok_or("Missing source")?;
    let name = job["file"].as_str().ok_or("Missing name")?;
    let a = job["a"].as_u64().ok_or("Missing start")? as usize;
    let b = job["b"].as_u64().ok_or("Missing end")? as usize;
    let mut prompt = format!(
        "Task: {}\nSelected lines:\n{}",
        job["task"],
        source
            .lines()
            .skip(a - 1)
            .take(b - a + 1)
            .collect::<Vec<_>>()
            .join("\n")
    );
    let required = job["required"].as_str();
    if let Some(r) = required {
        prompt.push_str(&format!("\nInclude this literal code fragment: {r}"));
    }
    if prompt.len() > 8192 {
        return Err("Select a smaller region".into());
    }
    fs::write(dir.join("before.rs"), source)?;
    let repair = job["repair"] == true;
    if repair {
        let reason = diagnose(dir, "before.rs")?.ok_or("Already type checks")?;
        fs::write(dir.join("compiler-0.txt"), &reason)?;
        prompt.push_str(&format!(
            "\nFix this compiler error while preserving behavior and signature: {reason}"
        ));
    }
    let base_prompt = prompt.clone();
    for round in 1..=2 {
        if prompt.len() > 8192 {
            return Err("Feedback exceeds prompt limit".into());
        }
        let answer = generate(&prompt)?;
        let candidate = match replace(source, a, b, &answer) {
            Ok(c) => c,
            Err(e) => {
                prompt.push_str(&format!("\nPrevious attempt: {e}. Try again."));
                continue;
            }
        };
        if let Some(r) = required {
            if !candidate.contains(r) {
                prompt.push_str(&format!(
                    "\nMissing required fragment. Include exactly: {r}"
                ));
                continue;
            }
        }
        fs::write(dir.join("after.rs"), candidate)?;
        let check = Command::new(option_env!("WORKER_FMT").unwrap_or("rustfmt"))
            .current_dir(dir)
            .args([
                "--edition",
                "2024",
                "--config",
                "skip_children=true",
                "--emit",
                "stdout",
                "after.rs",
            ])
            .stdout(std::process::Stdio::null())
            .output()?;
        if !check.status.success() {
            let err = String::from_utf8_lossy(&check.stderr)
                .chars()
                .take(500)
                .collect::<String>();
            fs::write(dir.join(format!("parse-{round}.txt")), &err)?;
            prompt.push_str(&format!(
                "\nLast attempt failed to parse: {err}. Try again."
            ));
            continue;
        }
        if repair {
            if let Some(reason) = diagnose(dir, "after.rs")? {
                fs::write(dir.join(format!("compiler-{round}.txt")), &reason)?;
                prompt = format!(
                    "{base_prompt}\nRejected answer: {}\nCompiler: {reason}\nCorrect it.",
                    answer.chars().take(1200).collect::<String>()
                );
                continue;
            }
            fs::write(dir.join("typechecked.txt"), format!("round {round}\n"))?;
        }
        let diff = Command::new(option_env!("WORKER_DIFF").unwrap_or("diff"))
            .current_dir(dir)
            .args([
                "-u",
                "-L",
                &format!("a/{name}"),
                "-L",
                &format!("b/{name}"),
                "before.rs",
                "after.rs",
            ])
            .output()?;
        if diff.status.code() != Some(1) {
            return Err("Diff failed".into());
        }
        fs::write(dir.join("proposal.patch"), diff.stdout)?;
        return Ok(());
    }
    Err("Two unsuccessful proposals".into())
}
fn run() -> Result<()> {
    let root =
        PathBuf::from(env::var_os("HOME").ok_or("No home")?).join(".local/state/local-ai/jobs");
    private(&root)?;
    let args: Vec<_> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("add" | "repair") if (4..=5).contains(&args.len()) => enqueue(&root, &args[1], &args[2], &args[3],args.get(4),args[0]=="repair"),
        Some("status") => {
    let mut jobs: Vec<_> = fs::read_dir(&root)?
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.is_dir()
                && !p.is_symlink()
                && p.file_stem()
                    .is_some_and(|s| s.to_string_lossy().parse::<u128>().is_ok())
        })
        .collect();
    jobs.sort();
            if root.join("paused").exists(){println!("Paused");}
            for job in jobs {
                println!("{}", job.display())
            }
            Ok(())
        }
        Some("pause") => Ok(fs::write(root.join("paused"), "")?),
        Some("resume") => {
            if root.join("paused").exists() {
                fs::remove_file(root.join("paused"))?
            }
            Ok(())
        }
        Some("once" | "batch") => {
            let limit = match args[0].as_str() {
                "once" => 1,
                _ => args.get(1).filter(|_| args.len()==2)
                    .and_then(|v| v.parse::<usize>().ok())
                    .filter(|n| (1..=8).contains(n)).ok_or("Expected batch size 1..8")?,
            };
            let lock = File::options()
                .create(true)
                .truncate(false)
                .write(true)
                .open(root.join("lock"))?;
            lock.try_lock()?;
            // Re-read after locking so stale observations never move another worker's job.
            let mut pending = Vec::new();
            for item in fs::read_dir(&root)? {
                let item = item?;
                if !item.file_type()?.is_dir()
                    || item
                        .path()
                        .file_stem()
                        .is_none_or(|s| s.to_string_lossy().parse::<u128>().is_err())
                {
                    continue;
                }
                let path = item.path();
                match path.extension().and_then(|s| s.to_str()) {
                    Some("running") => fs::rename(&path, path.with_extension("interrupted"))?,
                    Some("queued") => pending.push(path),
                    _ => {}
                }
            }
            pending.sort_by_key(|p| p.file_stem().unwrap().to_string_lossy().parse::<u128>().unwrap());
            let mut failure = None;
            for job in pending.into_iter().take(limit) {
                if root.join("paused").try_exists()? {break;}
                let dir = job.with_extension("running");
                fs::rename(job, &dir)?;
                match attempt(&dir) {
                    Ok(()) => fs::rename(&dir, dir.with_extension("review"))?,
                    Err(e) => {
                        fs::write(dir.join("failure.txt"), e.to_string())?;
                        fs::rename(&dir, dir.with_extension("failed"))?;
                        failure = Some(e);
                    }
                }
            }
            failure.map_or(Ok(()), Err)
        }
        _ => Err(
            "local-worker (add|repair) src/file.rs START:END 'task' [required-fragment] | once | batch N | status | pause | resume".into(),
        ),
    }
}
fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1)
    }
}
#[test]
fn boundaries() {
    assert_eq!(
        replace("a\nb\nc\n", 2, 2, "```rust\nx\n```").unwrap(),
        "a\nx\nc\n"
    );
    for invalid in ["", "b", "```rust\nx", "x\0"] {
        assert!(replace("b\n", 1, 1, invalid).is_err())
    }
    assert!(replace("x\n", 0, 1, "y").is_err());
}

#[test]
fn unicode_ranges() {
    let src = "a\né\n🦀\nz\n";
    for a in 1..=4 {
        for b in a..=4 {
            let lines: Vec<_> = src.split_inclusive('\n').collect();
            let expected = format!("{}  new\n{}", lines[..a - 1].concat(), lines[b..].concat());
            assert_eq!(replace(src, a, b, "  new").unwrap(), expected);
        }
    }
    assert!(replace(src, 2, 5, "x").is_err());
    assert!(replace("  x\n", 1, 1, "x").is_err());
}
#[test]
fn model_content() {
    assert!(response_code(&json!({"choices":[]})).is_err());
    for (finish, text) in [("stop", " "), ("length", "ok"), ("stop", "  ok")] {
        let data = json!({"choices":[{"finish_reason":finish,"message":{"content":text}}]});
        assert_eq!(
            response_code(&data).ok().as_deref(),
            (finish == "stop" && !text.trim().is_empty()).then_some(text)
        );
    }
}
