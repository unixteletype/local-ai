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


RESTOCK_GOAL = ("Clamp stock counts to 0 through 500 inclusive, and "
                "increase replenishment by 5 using saturating addition, and "
                "enforce package sizes between 2 and 12 inclusive.")
RESTOCK_TARGETS = ["src/stock.rs:stock", "src/replenish.rs:replenish", "src/pack.rs:pack"]


def fixture(root, case="orders"):
    if case not in ("orders", "restock"):
        raise ValueError("Unknown demo case")
    run(["git", "init", "-q"], root)
    (root/"src").mkdir()
    (root/"Cargo.toml").write_text('[package]\nname="orders"\nversion="0.1.0"\nedition="2024"\n')
    if case == "orders":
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
        functions = [("discount", "pct", "pct.max(0)"), ("quantity", "units", "units.max(0)")]
    else:
        (root/"src/lib.rs").write_text("""pub mod stock;
pub mod replenish;
pub mod pack;

#[test]
fn stock_bounds() {
    for count in [i32::MIN, -1, 0, 1, 499, 500, 501, i32::MAX] {
        assert_eq!(stock::stock(count), count.clamp(0, 500));
    }
}
#[test]
fn restock_amount() {
    for amount in [i32::MIN, -5, 0, 1, i32::MAX - 5, i32::MAX - 1, i32::MAX] {
        assert_eq!(replenish::replenish(amount), amount.saturating_add(5));
    }
}
#[test]
fn package_bounds() {
    for size in [i32::MIN, 0, 1, 2, 3, 11, 12, 13, i32::MAX] {
        assert_eq!(pack::pack(size), size.clamp(2, 12));
    }
}
""")
        functions = [("stock", "count", "count.max(0)"),
                     ("replenish", "amount", "amount"), ("pack", "size", "size.max(0)")]
    for name, var, body in functions:
        (root/f"src/{name}.rs").write_text(
            f"pub fn {name}({var}: i32) -> i32 {{\n    {body}\n}}\n")
    run(["cargo", "generate-lockfile", "--offline"], root)
    run(["git", "add", "src", "Cargo.toml", "Cargo.lock"], root)
    run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "Order tests"], root)


def demo(bin_dir, case="orders"):
    goal, targets = (GOAL, TARGETS) if case == "orders" else (RESTOCK_GOAL, RESTOCK_TARGETS)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        fixture(root, case)
        roles = Roles(bin_dir)
        with patch.object(Path, "home", return_value=root/".git"/"demo"):
            for phase in ("cold", "repeat"):
                start = time.monotonic()
                result = coordinate(root, goal, targets, roles)
                print(json.dumps(dict(phase=phase, seconds=round(time.monotonic()-start, 3),
                                      **result)), flush=True)
                if not result["patch"] or len(result["controls"]) != len(targets):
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
    parser.add_argument("--case", choices=("orders", "restock"), default="orders")
    args = parser.parse_args()
    demo(args.bin_dir, args.case)
