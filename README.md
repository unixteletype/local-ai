# Local AI

A small Rust command-line client for local language models. Pipe a short build error or code snippet to a helper and get a focused reply. One model can serve all three roles.

## Try it

Start an MLX-LM compatible Chat Completions server on 127.0.0.1 port 18081 with the model alias `default_model`. Model weights and the server are separate. Build with Nix flakes or use Rust with edition 2024 support and Cargo.

```sh
nix build
./result/bin/ask-fast "Explain a borrow checker error in two sentences."
printf '%s\n' 'fn first(a: &[u8]) -> u8 { a[0] }' | ./result/bin/ask-fast --helper review
```

For Cargo, run `cargo build --locked --release` and use `./target/release/ask-fast`.

| Mode | Purpose |
| --- | --- |
| --helper triage | Locate an actionable error in a short log |
| --helper tests | Suggest two edge cases for a snippet |
| --helper review | Flag a possible correctness issue |
| --direct | Local Chat Completions, the default |
| --solo | Send a per-request seed for MLX-LM versions that process seeded requests individually |
| --gateway | Optional local LiteLLM Responses endpoint on port 14000 with model alias qwen |

Helpers read up to 8192 bytes of UTF-8 from stdin and request at most 128 output tokens. They use direct inference only. Treat replies as suggestions. The client grants no filesystem or shell tools to the model. Redact sensitive inputs and check your server's logging and upstream routing. Never execute generated commands automatically.

For interactive chat, omit the prompt. Use /clear and /exit. Add --stats for timing. For gateway mode set ASK_KEY_FILE to the path of a restricted, least-privilege token file outside the project. Keep secrets out of version control.

## Reuse

Pin this repository as a Nix flake input and use its ask-fast package. Call the binary as a subprocess with an argument array and a timeout. Keep database queries, permissions and application-specific actions in the consuming project.

Run `cargo test --locked` for the offline unit suite after fetching dependencies.

## Local patch worker

Build with Nix. The worker uses the same loopback MLX endpoint. From the project root, enqueue a small Rust change using a 1-based inclusive line range. For example, if lines 10 through 20 contain the whole function:

```sh
./result/bin/local-worker add src/lib.rs 10:20 'Add a doc comment describing empty input'
./result/bin/local-worker once
./result/bin/local-worker status
```

An optional final argument requires a new literal fragment in the proposal. This is a text check only. Use a user scheduler to run `once` every minute. Each invocation takes one queued task under an exclusive lock. Empty queues make no inference requests. Use `pause` to stop picking up new jobs and `resume` to allow them. Interrupted tasks are marked for inspection on the next invocation.

Only submit non-sensitive UTF-8 source. The private queue at `~/.local/state/local-ai/jobs` keeps the whole source snapshot (up to 64 KiB), task and results until you remove them. Only the selected lines, task, optional constraint and possible parser feedback go to the model. Prompts are capped at 8192 bytes before retries. Each attempt requests up to 768 tokens. The same user queue serves all projects.

A review folder contains a unified diff against the snapshot. Review it against the right project, then check applicability with `git apply --check`. The worker checks syntax with rustfmt and can retry once. It never executes generated programs, runs project tests, applies edits, commits or publishes. Review and test changes separately. A parseable patch can still be wrong.
