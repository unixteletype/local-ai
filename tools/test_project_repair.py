import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from project_repair import evaluate, expression


class ProjectTests(unittest.TestCase):
    def test_scope(self):
        self.assertEqual(expression("x.clamp(0,100)", ["x"]), "x.clamp(0, 100)")
        for text in ["x.exit()", "unknown", "x; return 0", "x.clamp(0)", "x + f()", "x**3"]:
            with self.assertRaises((ValueError, SyntaxError)):
                expression(text, ["x"])

    def test_multifile(self):
        with TemporaryDirectory() as d:
            p = Path(d)
            (p / "src").mkdir()
            (p / "Cargo.toml").write_text('[package]\nname="limits"\nversion="0.1.0"\nedition="2024"\n')
            (p / "Cargo.lock").write_text('version = 4\n[[package]]\nname="limits"\nversion="0.1.0"\n')
            (p / "src/lib.rs").write_text("mod bounds;\n#[test] fn ends(){for x in -1000..=1000 {assert_eq!(bounds::f(x), x.clamp(0,100));}}\n")
            for code, stage in [("x.clamp(0..=100)", "check"), ("x.max(0)", "test"), ("x.clamp(0,100)", None)]:
                (p / "src/bounds.rs").write_text("pub fn f(x:i32)->i32 { " + code + " }\n")
                self.assertEqual(evaluate(p).get("failed"), stage)
