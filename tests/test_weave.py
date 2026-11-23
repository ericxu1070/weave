"""End-to-end tests on a throwaway vault. Run: python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skill" / "scripts" / "weave.py"

NOTES = {
    "research/Spectral Bias.md": """\
        ---
        created: 2026-01-01
        related:
          - "[[Index]]"
        ---
        # Spectral Bias
        Neural networks fit low frequencies first, so fine-scale turbulence is learned last.
        The eigenvalues of the neural tangent kernel set the rate for each frequency.
        The measured skill score for the emulator was 0.51 in the first benchmark.
        """,
    "research/Neural Tangent Kernel.md": """\
        ---
        created: 2026-02-01
        ---
        # Neural Tangent Kernel
        In the infinite width limit, training follows the neural tangent kernel.
        The eigenvalues of the neural tangent kernel set the convergence rate per mode.
        The corrected skill score for the emulator is 0.42 after the bug fix.
        """,
    "research/Index.md": "# Index\n[[Spectral Bias]] and [[Cooking]]\n",
    "projects/Cooking.md": "# Cooking\nBraise the onions slowly over low heat until golden brown.\n",
    "entities/People/Jane Doe.md": "---\nkind: person\nrole: faculty\n---\n# Jane Doe\n",
}


class WeaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel, text in NOTES.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text))
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "weave.toml").write_text(
            'include = ["research", "projects", "entities"]\nembed_model = ""\nmax_links = 5\nevidence = ["memory.md"]\n')
        (self.root / "memory.md").write_text("# Memory\n")
        self.state = self.root / "logs" / "weave"

    def tearDown(self):
        self.tmp.cleanup()

    def run_weave(self, *args):
        env = {**os.environ, "WEAVE_IN_UV": "1"}
        r = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def note(self, rel):
        return (self.root / rel).read_text()

    def links(self, items):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "links.json").write_text(json.dumps(items))
        return self.run_weave("apply")

    def test_candidates_find_the_related_pair_not_the_unrelated_one(self):
        out = self.run_weave("candidates", "-n", "5")
        self.assertIn("Neural Tangent Kernel", out)
        self.assertNotIn("Cooking.md", out)

    def test_apply_writes_verified_link_and_rejects_bad_quote(self):
        out = self.links([
            {"a": "Spectral Bias", "b": "Neural Tangent Kernel", "relation": "uses",
             "quote_a": "The eigenvalues of the neural tangent kernel set the rate",
             "quote_b": "training follows the neural tangent kernel", "reason": "NTK eigenvalues"},
            {"a": "Cooking", "b": "Neural Tangent Kernel", "relation": "uses",
             "quote_a": "this sentence is not in the note at all",
             "quote_b": "training follows the neural tangent kernel", "reason": "x"},
        ])
        self.assertIn("quote_a not in note", out)
        self.assertIn('uses:\n  - "[[Neural Tangent Kernel]]"', self.note("research/Spectral Bias.md"))
        self.assertNotIn("uses:", self.note("projects/Cooking.md"))

    def test_contradiction_marks_stale_note_and_undo_reverts_both(self):
        self.links([{"a": "Neural Tangent Kernel", "b": "Spectral Bias", "relation": "contradicts", "stale": "Spectral Bias",
                     "quote_a": "The corrected skill score for the emulator is 0.42",
                     "quote_b": "The measured skill score for the emulator was 0.51", "reason": "0.42 vs 0.51"}])
        self.assertIn('superseded-by:\n  - "[[Neural Tangent Kernel]]"', self.note("research/Spectral Bias.md"))
        report = self.run_weave("report")
        self.assertIn("[[Spectral Bias]] is the older claim", report)
        wid = next(json.loads(l)["id"] for l in (self.state / "ledger.jsonl").read_text().splitlines()
                   if json.loads(l)["kind"] == "link")
        self.run_weave("undo", wid)
        self.assertNotIn("superseded-by", self.note("research/Spectral Bias.md"))
        self.assertNotIn("contradicts", self.note("research/Neural Tangent Kernel.md"))

    def test_query_node_shows_inverse_and_path_skips_nothing_needed(self):
        self.links([{"a": "Spectral Bias", "b": "Neural Tangent Kernel", "relation": "uses",
                     "quote_a": "The eigenvalues of the neural tangent kernel set the rate",
                     "quote_b": "training follows the neural tangent kernel", "reason": "r"}])
        out = self.run_weave("query", "node", "neural tangent")
        self.assertIn("used-by: Spectral Bias", out)
        self.assertIn("--uses-->", self.run_weave("query", "path", "Spectral Bias", "Neural Tangent Kernel"))
        self.assertIn("Cooking", self.run_weave("query", "search", "braise onions", "-k", "1"))

    def test_stats_counts_links_removed_by_hand(self):
        self.links([{"a": "Spectral Bias", "b": "Neural Tangent Kernel", "relation": "uses",
                     "quote_a": "The eigenvalues of the neural tangent kernel set the rate",
                     "quote_b": "training follows the neural tangent kernel", "reason": "r"}])
        p = self.root / "research/Spectral Bias.md"
        p.write_text(p.read_text().replace('uses:\n  - "[[Neural Tangent Kernel]]"\n', ""))
        out = self.run_weave("stats")
        self.assertRegex(out, r"uses\s+1\s+0\s+0\s+1")

    def test_graph_export_writes_json_and_html(self):
        self.run_weave("graph")
        data = json.loads((self.state / "cache" / "graph.json").read_text())
        self.assertEqual(len(data["nodes"]), 5)
        html = (self.state / "cache" / "graph.html").read_text()
        self.assertNotIn("/*DATA*/null", html)
        self.assertIn("--tint:", html)


if __name__ == "__main__":
    unittest.main()
