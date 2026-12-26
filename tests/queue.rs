use std::{fs, process::Command};
#[test]
fn batch_limits_recovers_and_continues_after_failure() {
    let home = std::env::temp_dir().join(format!("local-ai-test-{}", std::process::id()));
    fs::create_dir(&home).unwrap();
    let root = home.join(".local/state/local-ai/jobs");
    fs::create_dir_all(&root).unwrap();
    for name in ["1.running", "2.queued", "3.queued", "10.queued"] {
        fs::create_dir(root.join(name)).unwrap();
    }
    let run = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_local-worker"))
            .env("HOME", &home)
            .args(args)
            .output()
            .unwrap()
            .status
            .success()
    };
    for n in ["0", "9", "nan"] {
        assert!(!run(&["batch", n]));
    }
    assert!(run(&["pause"]));
    assert!(run(&["batch", "2"]));
    assert!(root.join("1.interrupted").exists());
    assert!(root.join("2.queued").exists());
    assert!(run(&["resume"]));
    // Missing job metadata forces failure before any inference.
    assert!(!run(&["batch", "2"]));
    for id in [2, 3] {
        assert!(root.join(format!("{id}.failed/failure.txt")).exists());
    }
    assert!(root.join("10.queued").exists());
    assert!(!run(&["once"]));
    assert!(root.join("10.failed").exists());
    assert!(run(&["batch", "8"]));
    fs::remove_dir_all(home).unwrap();
}
