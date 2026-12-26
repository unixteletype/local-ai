"""Plan, propose and verify a set of interdependent Rust expression repairs."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from project_repair import evaluate, expression, memory, propose, run, workspace


IDENT = r"[A-Za-z_][a-zA-Z_0-9]*"
INTEGER = r"[iu](?:8|16|32|64|128|size)"
ARG = rf"{IDENT}: *{INTEGER}"


@dataclass(frozen=True)
class Target:
    file: str
    signature: str
    names: tuple
    line: int
    prefix: str
    body: str
    suffix: str

    @property
    def label(self):
        return f"{self.file}:{self.signature}"

    @property
    def original(self):
        return self.prefix + self.body + self.suffix

    def replace(self, raw):
        code = expression(raw, self.names)
        if code == self.body.strip():
            raise ValueError("No change")
        indent = self.body[:len(self.body) - len(self.body.lstrip())]
        return self.prefix + indent + code + "\n" + self.suffix, code


def locate(work, spec):
    """Accept only unambiguous, three-line integer functions selected by the caller."""
    path, _, name = spec.partition(":")
    if not re.fullmatch(r"src/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.rs", path):
        raise ValueError("Expected a file under src/")
    src = work / path
    if src.resolve() != src or not src.is_file() or not re.fullmatch(IDENT, name):
        raise ValueError("Expected a regular file and function name")
    if src.stat().st_size > 65536:
        raise ValueError("Source exceeds the worker's 64 KiB limit")
    text = src.read_bytes().decode()
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("Expected LF-terminated source")
    pattern = re.compile(
        rf"^(?:pub(?:\(crate\))? +)?fn +({name}\( *({ARG}(?: *, *{ARG})*) *\) *-> *{INTEGER}) *\{{\n"
        r"([ \t]+[^\n]+\n)\}$", re.MULTILINE)
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one three-line integer function for {spec}")
    match = matches[0]
    names = tuple(arg.split(":")[0].strip() for arg in match[2].split(","))
    prefix = text[:match.start(3)]
    return Target(path, match[1], names, prefix.count("\n") + 1, prefix,
                  match[3], text[match.end(3):])


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate target ID")
    return dict(pairs)


def mapping(text, targets):
    data = json.loads(text, object_pairs_hook=unique)
    if not isinstance(data, dict) or data.keys() != targets.keys():
        raise ValueError("Incomplete or unexpected targets")
    for value in data.values():
        if (not isinstance(value, str) or not value.strip() or not value.isprintable()
                or len(value.encode()) > 240):
            raise ValueError("Invalid assignment")
    return data


def assignment(text, targets, goal):
    plan = mapping(text, targets)
    if any(quote not in goal for quote in plan.values()):
        raise ValueError("Planner invented instructions")
    numbers = re.findall(r"-?[0-9]+", goal)
    if not set(numbers).issubset(re.findall(r"-?[0-9]+", " ".join(plan.values()))):
        raise ValueError("Planner omitted a numeric constraint")
    return plan


class Roles:
    """Each call has fresh context. The two binaries share the local MLX endpoint."""
    def __init__(self, bin_dir):
        self.bin_dir = Path(bin_dir).resolve()

    def ask(self, role, payload):
        if role == "plan":
            functions = ", ".join(f"{k}={v}" for k, v in payload["functions"].items())
            data = f"Functions: {functions}.\nGoal: {payload['goal']}"
        else:
            data = json.dumps(payload)
        result = subprocess.run([self.bin_dir / "ask-fast", "--helper", role],
                                input=data, text=True, capture_output=True,
                                check=True, timeout=130)
        return result.stdout.strip()

    def code(self, home, work, target, task, feedback):
        prompt = ("Return just one Rust expression without a semicolon. "
                  "Use integer arithmetic, min, max, clamp or saturating methods. "
                  "When both limits are given, use the input directly with .clamp(lower, upper). "
                  f"Function: {target.signature}. {task}")
        if feedback:
            prompt += " Previous attempt failed: " + feedback
        return propose(self.bin_dir / "local-worker", home, work, target.file,
                       target.line, prompt.encode()[:1000].decode(errors="ignore"),
                       target.prefix, target.suffix).strip()


def check_tree(work, targets, sources):
    if run(["git", "ls-files", "--others", "-z"], work):
        raise ValueError("Untracked files in temporary checkout")
    changed = run(["git", "diff", "--no-ext-diff", "--name-only", "HEAD"], work).splitlines()
    if sorted(changed) != sorted(t.file for t in targets.values()):
        raise ValueError("Unexpected set of changed files")
    for key, target in targets.items():
        src = work / target.file
        if src.resolve() != src or src.read_bytes() != sources[key].encode():
            raise ValueError("Unexpected source change")
    run(["git", "diff", "--check", "HEAD"], work)


def coordinate(root, goal, scope, roles):
    if not 2 <= len(scope) <= 4 or not goal.strip() or len(goal.encode()) > 600:
        raise ValueError("Supply a short goal and two to four targets")
    if len({spec.split(':')[0] for spec in scope}) != len(scope):
        raise ValueError("Choose one target per file")
    with workspace(root) as (home, work, head):
        targets = {k: locate(work, spec) for k, spec in zip("ABCD", scope)}
        functions = {k: t.signature for k, t in targets.items()}
        if len(set(functions.values())) != len(functions):
            functions = {k: t.label for k, t in targets.items()}
        baseline = evaluate(work, benchmark=False)
        report = dict(commit=head, functions=functions, baseline=baseline, attempts=[],
                      planner_calls=0, worker_jobs=0, review_calls=0, patch=None)
        if "failed" not in baseline:
            return dict(report, stopped="Baseline passes. Add a failing regression test first.")

        # One bundle per task. Recheck on every run, including after test changes.
        fingerprint = [str(root.resolve()), goal, scope, [t.original for t in targets.values()]]
        key = "team-v1:" + hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()
        with memory() as db:
            cached = db.execute("SELECT code FROM fixes WHERE key=?", (key,)).fetchone()
        feedback = ""
        for attempt in range(-1 if cached else 0, 2):
            for t in targets.values():
                (work / t.file).write_text(t.original)
            record = {"source": "memory" if attempt == -1 else "model"}
            report["attempts"].append(record)
            if attempt == -1:
                try:
                    raw = mapping(cached[0], targets)
                except ValueError:
                    record["failed"] = "invalid cache"
                    continue
            else:
                if "plan" not in report:
                    report["planner_calls"] += 1
                    plan = roles.ask("plan", dict(functions=functions, goal=goal))
                    try:
                        report["plan"] = assignment(plan, targets, goal)
                    except ValueError:
                        record["failed"] = "invalid plan"
                        continue
                raw = {}
                for k, t in targets.items():
                    report["worker_jobs"] += 1
                    raw[k] = roles.code(home, work, t, report["plan"][k], feedback)
            try:
                # Never stage or test a partial set, or copy free-form model output.
                edits = {k: t.replace(raw[k]) for k, t in targets.items()}
            except (ValueError, SyntaxError):
                record["failed"] = "invalid expression"
                feedback = "Return only a changed integer expression."
                continue
            sources = {k: edit[0] for k, edit in edits.items()}
            proposals = {t.label: edits[k][1] for k, t in targets.items()}
            for k, t in targets.items():
                (work / t.file).write_text(sources[k])
            outcome = evaluate(work)
            record.update(outcome)
            if "failed" in outcome:
                feedback = outcome["detail"]
                continue
            check_tree(work, targets, sources)

            # A passing combined patch must also need every change.
            report["controls"] = {}
            for k, t in targets.items():
                src = work / t.file
                src.write_text(t.original)
                control = evaluate(work, benchmark=False)
                src.write_text(sources[k])
                report["controls"][k] = control.get("failed", "passed")
                if "failed" not in control:
                    return dict(report, stopped=f"Tests do not require change {k}")
            check_tree(work, targets, sources)
            report["review_calls"] += 1
            verdict = roles.ask("audit", dict(goal=goal, proposals=proposals))
            if verdict != "PASS":
                return dict(report, stopped="Independent review did not approve")
            patch = run(["git", "diff", "--no-ext-diff", "--no-textconv", "HEAD"], work)
            if run(["git", "rev-parse", "HEAD"], root).strip() != head or run(
                    ["git", "status", "--porcelain"], root).strip():
                raise ValueError("Checkout changed during evaluation")
            if attempt >= 0:
                with memory() as db:
                    db.execute("INSERT OR REPLACE INTO fixes VALUES (?,?)", (key, json.dumps(raw)))
            return dict(report, patch=patch, review=verdict)
        return dict(report, stopped="No verified bundle within budget")


def main():
    parser = argparse.ArgumentParser(
        prog="local-team", description=__doc__,
        epilog="Run only in a trusted Cargo checkout. The Nix command also accepts --demo.")
    parser.add_argument("goal", help="One goal describing the required changes")
    parser.add_argument("scope", nargs="+", metavar="src/file.rs:function",
                        help="Two to four targets in different files, one expression per function")
    parser.add_argument("--bin-dir", type=Path, default=Path(__file__).resolve().parents[1]/"result/bin")
    args = parser.parse_args()
    try:
        result = coordinate(Path.cwd(), args.goal, args.scope, Roles(args.bin_dir))
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, sqlite3.Error) as error:
        print(json.dumps(dict(patch=None, stopped=str(error))))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["patch"] else 1


if __name__ == "__main__":
    sys.exit(main())
