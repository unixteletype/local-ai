"""Test local planning, a complete patch and reuse on a disposable Cargo checkout."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import patch

from coordinator import Roles, coordinate
from project_repair import run


GOAL = ("Clamp discount percentages to 0 through 100 inclusive, "
        "and enforce order quantities between 1 and 25 inclusive.")
TARGETS = ["src/discount.rs:discount", "src/quantity.rs:quantity"]


def fixture(root):
    run(["git", "init", "-q"], root)
    (root/"src").mkdir()
    (root/"Cargo.toml").write_text('[package]\nname="orders"\nversion="0.1.0"\nedition="2024"\n')
    (root/"src/lib.rs").write_text("""pub mod discount;
pub mod quantity;

#[test]
fn order_bounds() {
    for pct in -5..=105 {
        for units in -5..=30 {
            let total = (100 - discount::discount(pct)) * quantity::quantity(units);
            assert_eq!(total, (100 - pct.clamp(0, 100)) * units.clamp(1, 25));
        }
    }
}
""")
    for name, var in [("discount", "pct"), ("quantity", "units")]:
        (root/f"src/{name}.rs").write_text(
            f"pub fn {name}({var}: i32) -> i32 {{\n    {var}.max(0)\n}}\n")
    run(["cargo", "generate-lockfile", "--offline"], root)
    run(["git", "add", "src", "Cargo.toml", "Cargo.lock"], root)
    run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "Order tests"], root)


def demo(bin_dir):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        fixture(root)
        roles = Roles(bin_dir)
        with patch.object(Path, "home", return_value=root/".git"/"demo"):
            for phase in ("cold", "repeat"):
                start = time.monotonic()
                result = coordinate(root, GOAL, TARGETS, roles)
                print(json.dumps(dict(phase=phase, seconds=round(time.monotonic()-start, 3),
                                      **result)), flush=True)
                if not result["patch"] or len(result["controls"]) != 2:
                    raise RuntimeError("Missing complete proposal")
                if phase == "repeat" and (result["planner_calls"] or result["worker_jobs"]):
                    raise RuntimeError("Unexpected regeneration")
                subprocess.run(["git", "apply", "--check", "-"], input=result["patch"],
                               cwd=root, text=True, check=True)
                if run(["git", "status", "--porcelain"], root):
                    raise RuntimeError("Original checkout was modified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bin_dir", type=Path, help="Directory containing ask-fast and local-worker")
    demo(parser.parse_args().bin_dir)
