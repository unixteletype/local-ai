# Local AI

Rust command-line tools for local inference and repair proposals. A single
MLX server can handle planning, code generation and review in separate requests.
The optional Python coordinator checks a proposed set of edits against a trusted
Cargo workspace before returning a combined diff.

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
| --helper plan | Split a goal into per-function instructions as JSON |
| --helper audit | Check proposed expressions against a goal and return PASS or FAIL |
| --direct | Local Chat Completions, the default |
| --solo | Send a per-request seed for MLX-LM versions that process seeded requests individually |
| --gateway | Optional local LiteLLM Responses endpoint on port 14000 with model alias qwen |

Helpers read up to 8192 bytes of UTF-8 from stdin and request at most 128 output tokens (256 for planning). They use direct inference only. Treat replies as suggestions. The client grants no filesystem or shell tools to the model. Redact sensitive inputs and check your server's logging and upstream routing. Never execute generated commands automatically.

For interactive chat, omit the prompt. Direct interactive chat requests concise
plain text by default and the terminal renders common headings, bold text, inline
code and fenced code without visible markup. Code inside fences is preserved.
Pass `--markdown` to restore raw streaming output. Other Markdown constructs may remain. One-shot prompts and machine helpers are
unchanged. Use /clear and /exit. Add --stats for timing. For gateway mode set ASK_KEY_FILE to the path of a restricted, least-privilege token file outside the project. Keep secrets out of version control.

## Coordinate a multi-file repair

With the local model running, try a disposable order-pricing example. It creates
a temporary Git repository, asks for two changes, checks the patch, then repeats
the task using local memory. It needs no GitHub credentials.

```sh
nix run '.#local-team' -- --demo
```

For a different three-file task with signed integer boundary cases and
saturating arithmetic, run `nix run '.#local-team' -- --demo-restock`.
Both demos require only the local inference endpoint. They verify a specific
fixture, not general coding intelligence, and do not modify your repositories.

For your own project, build the command in this repository first. Then run it
from the root of a clean, **trusted** Cargo checkout with a committed Cargo.lock,
cached dependencies and a failing test. Existing build scripts and tests run
with your account permissions. The temporary clone is not a security sandbox.

```sh
nix build '.#local-team' -o result-team
team="$PWD/result-team/bin/local-team"
cd /path/to/orders
"$team" 'Clamp discount percentages to 0 through 100 and quantities to 1 through 25 inclusive.' \
  src/discount.rs:discount src/quantity.rs:quantity
```

Select two to four distinct files under `src/`. Each named function must have
a simple three-line definition with primitive integer inputs and return type.

```rust
pub fn discount(pct: i32) -> i32 {
    pct.max(0)
}
```

1. You select the functions. Give each one a short, self-contained clause in the goal.
   The planner assigns verbatim excerpts to the supplied function IDs. The
   coordinator checks that the plan covers all IDs and numeric limits.
2. The worker proposes one expression per function, sequentially. The coordinator
   reconstructs only allowed integer expressions before Cargo sees a change.
3. The entire set must pass workspace checks and tests. Restoring any one
   original expression must make a check or test fail. This checks necessity
   under the current suite. It cannot prove correctness for untested inputs. The
   coordinator also rejects unexpected untracked files in the temporary checkout;
   Cargo build artifacts are isolated in its private Git directory.
4. A fresh request to the same model reviews the goal and expressions without
   the plan or test results. Only an exact PASS permits a diff.
5. Verified expressions are cached as a group in the local SQLite database
   described below. A hit skips planning and coding but repeats tests,
   removal checks and review. A stale result can trigger up to two fresh rounds.

The command prints JSON. A successful run includes a `patch` for manual review.
Failure returns a nonzero exit status. No edits are applied to the original tree
or sent to GitHub. This on-demand command uses a private temporary worker queue,
separate from any scheduled worker. Do not submit sensitive goals, code or test logs.

## Ask the local model about a real repository

From `local-ai`, run:

```sh
nix run '.#local-inspect' -- --repo . --path tools --term 'review_calls' --term 'audit' 'When is review repeated and what causes rejection?'
```

This reads the explicitly selected committed Git source, not working-tree edits.
It searches literal terms and supplies bounded numbered excerpts to the existing
loopback model. Output includes the commit, source evidence, cited advisory
answer and elapsed inference time. Citations are checked for existence, not
semantic correctness. `--search-only` returns evidence without loading a model.
Only selected recognized text source types are searched; hidden/sensitive-looking
paths, symlinks, binary and oversized files are skipped. Retrieval is bounded,
not a complete semantic index or security scanner. Use only trusted repositories,
explicit non-sensitive paths, and an endpoint verified to run locally; source
content can itself contain secrets and model output is untrusted. No automatic
edits, network tools, testing of repository code, or publication are performed.

## Reuse

Pin this repository as a Nix flake input and use its ask-fast package. Call the binary as a subprocess with an argument array and a timeout. Keep database queries, permissions and application-specific actions in the consuming project.

Run `nix flake check --offline` to build the Rust package (including its tests)
and run the Python coordinator regression suite with isolated temporary Git and
Cargo projects. No model, service, or API key is needed. The pinned dependencies
must already be available in the Nix store for offline operation. The same checks
are declared for Apple Silicon macOS and x86_64 Linux; run them natively on each.

Run `cargo test --locked` for the Rust unit suite after fetching dependencies.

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

### Processing a backlog

Run `local-worker batch 3` to process up to three queued proposals
sequentially under one lock. The allowed range is 1–8. A failed proposal
is recorded and the batch continues, returning a nonzero status if any
attempt failed. Pause takes effect between jobs. Use `once` for one job.
Review each diff before applying it. A syntax check cannot verify Rust types.

### Repair a standalone function

Run `local-worker repair src/example.rs 1:3 'Keep the result between 0 and 100'`
then `local-worker once` if no scheduled worker is running. Repair expects
a broken standalone file using only the standard library. It rejects # and !
characters and mod, unsafe and extern tokens, even in comments. Use add for
general proposals. Only use trusted source snapshots.

The worker checks metadata with rustc (12 seconds per check), passes short
diagnostics to the local model, and tries at most two answers. Review
compiler-0.txt, typechecked.txt and proposal.patch in the review directory.
A type check does not establish behavior. No generated binary runs and
the working tree stays unchanged.

### Check one integer expression across a trusted Cargo workspace

From a clean Git checkout with a committed Cargo.lock and cached dependencies, run

    python3 /path/to/tools/project_repair.py src/bounds.rs 2 x 'Limit x to 0 through 100' --worker /absolute/path/to/local-worker

Supply comma-separated primitive integer inputs and select one complete expression
line. Use only trusted projects. Cargo runs existing build scripts and tests with
your account permissions. The temporary clone protects source edits but provides
no security sandbox. Offline mode applies to Cargo dependency resolution.

The tool checks all workspace targets, runs tests, and sends short diagnostics
to the local worker for up to two proposals. It reconstructs arithmetic and
selected integer method calls from an allowlist. It prints JSON with the diff
and three warm Cargo test timings for passing versions. These measure the whole
test command including startup. The tool never applies or publishes the diff.
Run the regression tests with python3 -m unittest discover -s tools.

### Verified local repair memory

Project repair stores successful integer expressions under
`~/.local/state/local-ai/repairs/verified.sqlite`. The key hashes the checkout
path, target file and contents, line, inputs and task. A match runs through
the expression filter, workspace checks and tests again before reuse.
Changes in other files can invalidate a fix. In that case the worker gets
the new failure as feedback. A cache hit saves model work, not test time.
The cache stays local and contains plaintext code fragments.

Run `python3 tools/evaluate_memory.py /absolute/path/to/local-worker` with
the local model running. This temporary fixture measures a fresh proposal,
a repeat with the worker unavailable, and a changed behavioral requirement.
The report counts worker jobs, not individual model calls.
