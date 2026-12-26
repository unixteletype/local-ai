"""Exercise local generation, verified reuse and rejection after test changes."""
import argparse
import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from project_repair import repair, run


def evaluate_memory(worker):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        run(['git', 'init', '-q'], root)
        (root/'src').mkdir()
        (root/'Cargo.toml').write_text('[package]\nname="limits"\nversion="0.1.0"\nedition="2024"\n')
        (root/'src/bounds.rs').write_text('pub fn f(x:i32)->i32 {\n    x.max(0)\n}\n')
        (root/"src/lib.rs").touch()
        run(['cargo','generate-lockfile','--offline'], root)
        for phase, limit in [('cold',100), ('repeat',100), ('changed',50)]:
            if phase != 'repeat':
                (root/'src/lib.rs').write_text('mod bounds;\n#[test] fn ends(){for x in -1000..=1000 {assert_eq!(bounds::f(x),x.clamp(0,'+str(limit)+'));}}\n')
                run(['git','add','.'], root)
                run(['git','-c','user.name=Fixture','-c','user.email=test@example.invalid',
                     'commit','-qm','Test limits'], root)
            start = time.monotonic()
            with patch.object(Path, 'home', return_value=root / '.git' / 'evaluation'):
                report = repair(root, 'src/bounds.rs', 2, ['x'],
                                'Clamp x from zero to the upper limit indicated by the failing test right value.',
                                worker if phase != 'repeat' else '/missing-worker')
            print(json.dumps(dict(phase=phase, seconds=round(time.monotonic()-start,3),
                                  jobs=report['worker_jobs'], history=report['history'])),flush=True)
            if not report['patch'] or run(['git','status','--porcelain'],root):
                raise RuntimeError('Missing proposal or modified fixture')
            if phase == 'changed' and report['history'][1].get('failed') != 'test':
                raise RuntimeError('Stale fix was not rejected')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker')
    evaluate_memory(parser.parse_args().worker)
