"""Bounded expression repair for trusted, committed Rust projects on macOS."""
from contextlib import contextmanager, closing
import hashlib
import sqlite3
import argparse
import ast
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time


def expression(text, names):
    text = text.strip()
    if len(text) > 200 or not re.fullmatch(r'[a-zA-Z0-9_ ().,+*%-]+', text):
        raise ValueError("Unsupported expression")
    def visit(node):
        if isinstance(node, ast.Name) and node.id in names:
            return node.id
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value <= 2147483647:
            return str(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return '(-' + visit(node.operand) + ')'
        ops = {ast.Add: '+', ast.Sub: '-', ast.Mult: '*', ast.Mod: '%'}
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return '(' + visit(node.left) + ' ' + ops[type(node.op)] + ' ' + visit(node.right) + ')'
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and not node.keywords:
            method = node.func.attr
            if len(node.args) == {'clamp': 2, 'min': 1, 'max': 1, 'saturating_add': 1,
                                  'saturating_sub': 1, 'saturating_mul': 1}.get(method):
                return visit(node.func.value) + '.' + method + '(' + ', '.join(map(visit, node.args)) + ')'
        raise ValueError("Expected a simple integer expression")
    return visit(ast.parse(text, mode='eval').body)


def run(cmd, cwd, env=None, timeout=120):
    return subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True).stdout


def evaluate(work, *, benchmark=True):
    timings = []
    env = dict(os.environ, RUST_TEST_NOCAPTURE="1")
    # Temporary clones have a private Git directory. Keep Cargo products outside
    # the source tree so any new untracked source can be detected separately.
    if (work / '.git').is_dir():
        env['CARGO_TARGET_DIR'] = str(work / '.git' / 'local-ai-target')
    for step in ['check', 'test']:
        cmd = ['cargo', step, '--workspace', '--all-targets', '--locked', '--offline', '--quiet']
        if step == 'check':
            cmd.append('--message-format=short')
        try:
            output = run(cmd, work, env)
            if step == 'test':
                count = sum(map(int, re.findall(r'test result: ok\. (\d+) passed', output)))
                if not count:
                    raise ValueError('No behavioral tests ran')
                if not benchmark:
                    return {"tests": count}
                for _ in range(3):
                    start = time.monotonic()
                    run(cmd, work, env)
                    timings.append(round(1000 * (time.monotonic() - start), 2))
        except subprocess.CalledProcessError as e:
            lines = [s.strip() for s in e.stdout.splitlines()
                     if ': error' in s or 'assertion' in s or 'left:' in s or 'right:' in s]
            if not lines:
                raise RuntimeError(e.stdout[-600:]) from e
            return {'failed': step, 'detail': ' '.join(lines)[:350]}
    return {'tests': count, 'warm_suite_ms': timings, 'median_ms': statistics.median(timings)}


@contextmanager
def workspace(root):
    """Check one exact clean Git snapshot. Run only with trusted Cargo projects."""
    if run(['git', 'status', '--porcelain'], root).strip():
        raise ValueError('Use a clean committed project')
    head = run(['git', 'rev-parse', 'HEAD'], root).strip()
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        work = home / 'project'
        run(['git','clone','--quiet','--no-local','--no-checkout',str(root),str(work)],home)
        run(['git','checkout','--quiet','--detach',head],work)
        yield home, work, head


@contextmanager
def memory():
    cache = Path.home()/'.local/state/local-ai/repairs'
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(cache/'verified.sqlite')) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS fixes (key TEXT PRIMARY KEY, code TEXT NOT NULL)")
        yield db


def propose(worker, home, work, file, line, prompt, prefix, suffix):
    """Submit a single job in the temporary queue and extract only the chosen line."""
    env = dict(os.environ, HOME=str(home))
    jid = run([worker, 'add', file, f'{line}:{line}', prompt], work, env).strip()
    run([worker, 'once'], work, env, 140)
    job = home/'.local/state/local-ai/jobs'/f'{int(jid)}.review'
    candidate = (job/'after.rs').read_text()
    if not candidate.startswith(prefix) or not candidate.endswith(suffix):
        raise ValueError("Worker edited outside its target")
    return candidate[len(prefix):len(candidate)-len(suffix)]


def repair(root, file, line, names, task, worker):
    if not re.fullmatch(r'src/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.rs', file):
        raise ValueError('Expected a Rust source path')
    with workspace(root) as (home, work, head):
        src = work / file
        if src.resolve() != src or not src.is_file():
            raise ValueError('Expected a regular file')
        original = src.read_text()
        lines = original.splitlines(keepends=True)
        if not 1 <= line <= len(lines):
            raise ValueError('Line out of bounds')
        old = lines[line-1]
        indent = old[:len(old)-len(old.lstrip())]
        baseline = evaluate(work)
        history = [baseline]
        key = hashlib.sha256(json.dumps([str(root.resolve()), file, line, original, names, task]).encode()).hexdigest()
        with memory() as db:
            row = db.execute("SELECT code FROM fixes WHERE key=?", (key,)).fetchone()
        requests = 0
        for attempt in range(-1 if row else 0, 2):
            src.write_text(original)
            prefix = ''.join(lines[:line-1])
            suffix = ''.join(lines[line:])
            if attempt == -1:
                raw = row[0]
            else:
                requests += 1
                feedback = history[-1].get("detail") or history[-1].get("failed", "Baseline tests passed.")
                mismatch = re.search(r"left: (-?\d+) right: (-?\d+)", feedback)
                if mismatch:
                    feedback = f"Test failed. Left value = {mismatch[1]}. Right value = {mismatch[2]}. {task}"
                prompt = (f'Replace only the expression. Return a single Rust expression without semicolon. '
                          f'Integer inputs: {names}. Use + - * % min max clamp or saturating arithmetic. '
                          f'{task} Feedback: {feedback}').encode()[:990].decode(errors='ignore')
                raw = propose(worker, home, work, file, line, prompt, prefix, suffix)
            try:
                code = expression(raw, names)
            except (ValueError, SyntaxError):
                history.append({'failed':'expression format'})
                continue
            src.write_text(prefix + indent + code + '\n' + suffix)
            result = evaluate(work)
            history.append(dict(result, expression=code, source="memory" if attempt == -1 else "model"))
            if 'failed' not in result:
                patch = run(['git','diff','--',file],work)
                if not patch or src.read_text()!=prefix+indent+code+'\n'+suffix:
                    raise ValueError('Unexpected source change')
                if attempt >= 0:
                    with memory() as db:
                        db.execute("INSERT OR REPLACE INTO fixes VALUES (?,?)", (key, raw.strip()))
                return dict(commit=head, history=history, patch=patch, worker_jobs=requests)
        return dict(commit=head, history=history, patch=None, worker_jobs=requests)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('file')
    parser.add_argument('line', type=int)
    parser.add_argument('inputs', help='comma-separated integer variable names')
    parser.add_argument('task')
    parser.add_argument('--worker', default=str(Path.home()/'.local/state/local-ai/repair-package/bin/local-worker'))
    args = parser.parse_args()
    report = repair(Path.cwd(), args.file, args.line, args.inputs.split(','), args.task, args.worker)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report['patch'] else 1)
