"""End-to-end tests on a throwaway vault. Run: python3 -m unittest discover tests"""
import json
import os
import shutil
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

    def test_provenance_marks_weave_links_inferred_and_hand_links_extracted(self):
        self.links([{"a": "Spectral Bias", "b": "Neural Tangent Kernel", "relation": "uses",
                     "quote_a": "The eigenvalues of the neural tangent kernel set the rate",
                     "quote_b": "training follows the neural tangent kernel", "reason": "r"}])
        out = self.run_weave("query", "node", "Spectral Bias")
        self.assertIn("uses: Neural Tangent Kernel [inferred]", out)
        self.assertIn("related: Index\n", out)
        self.assertIn("path confidence: INFERRED", self.run_weave("query", "path", "Spectral Bias", "Neural Tangent Kernel"))
        self.run_weave("graph")
        edges = json.loads((self.state / "cache" / "graph.json").read_text())["edges"]
        conf = {(e["source"], e["type"]): e["confidence"] for e in edges}
        self.assertEqual(conf[("Spectral Bias", "uses")], "inferred")
        self.assertEqual(conf[("Spectral Bias", "related")], "extracted")

    def test_apply_refuses_key_that_holds_a_plain_value(self):
        p = self.root / "research/Spectral Bias.md"
        p.write_text(p.read_text().replace("created: 2026-01-01", "created: 2026-01-01\nuses: pen and paper"))
        out = self.links([{"a": "Spectral Bias", "b": "Neural Tangent Kernel", "relation": "uses",
                           "quote_a": "The eigenvalues of the neural tangent kernel set the rate",
                           "quote_b": "training follows the neural tangent kernel", "reason": "r"}])
        self.assertIn("already has a plain uses: value", out)
        self.assertNotIn("[[Neural Tangent Kernel]]", p.read_text())

    def test_concepts_join_notes_at_a_shared_node(self):
        self.assertIn("Spectral Bias.md", self.run_weave("concepts"))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "concepts-new.json").write_text(json.dumps([
            {"note": "Spectral Bias", "concepts": [
                {"name": "NTK eigenvalues", "quote": "The eigenvalues of the neural tangent kernel set the rate"},
                {"name": "made up", "quote": "this sentence is not in the note at all"}]},
            {"note": "Neural Tangent Kernel", "concepts": [
                {"name": "ntk Eigenvalues", "quote": "The eigenvalues of the neural tangent kernel set the convergence"}]},
            {"note": "Cooking", "concepts": []}]))
        out = self.run_weave("apply")
        self.assertIn("concepts for 3 notes", out)
        self.assertIn("quote not in note", out)
        node = self.run_weave("query", "node", "NTK eigenvalues")
        self.assertIn("covered-by: Neural Tangent Kernel [inferred]; Spectral Bias [inferred]", node)
        self.assertIn("0 notes to name concepts for", self.run_weave("concepts"))
        p = self.root / "projects/Cooking.md"
        p.write_text(p.read_text() + "Add salt at the end.\n")
        self.assertIn("projects/Cooking.md", self.run_weave("concepts"))

    @unittest.skipUnless(shutil.which("pdftotext"), "needs pdftotext (poppler)")
    def test_pdf_is_a_read_only_node_notes_can_be_drawn_from(self):
        (self.root / "papers").mkdir()
        pdf = self.root / "papers" / "ntk-paper.pdf"
        pdf.write_bytes(tiny_pdf("Infinite width networks train like kernel regression with the NTK"))
        cfg = self.root / ".claude" / "weave.toml"
        cfg.write_text(cfg.read_text() + 'pdfs = ["papers"]\n')
        self.assertIn("ntk-paper.pdf", self.run_weave("query", "search", "kernel regression infinite width", "-k", "1"))
        out = self.links([
            {"a": "Neural Tangent Kernel", "b": "ntk-paper.pdf", "relation": "drawn-from",
             "quote_a": "In the infinite width limit, training follows the neural tangent kernel",
             "quote_b": "Infinite width networks train like kernel regression", "reason": "source"},
            {"a": "ntk-paper.pdf", "b": "Spectral Bias", "relation": "uses",
             "quote_a": "Infinite width networks train like kernel regression",
             "quote_b": "The eigenvalues of the neural tangent kernel set the rate", "reason": "x"}])
        self.assertIn("a is a PDF", out)
        self.assertIn('drawn-from:\n  - "[[ntk-paper.pdf]]"', self.note("research/Neural Tangent Kernel.md"))
        self.assertIn("basis-for: Neural Tangent Kernel [inferred]", self.run_weave("query", "node", "ntk-paper.pdf"))
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))

    def test_nudge_hook_reminds_once_and_not_after_a_query(self):
        hook = SCRIPT.parent / "nudge.sh"
        env = {**os.environ, "XDG_RUNTIME_DIR": str(self.root)}

        def call(sid, tool, inp):
            r = subprocess.run(["bash", str(hook)], input=json.dumps({"session_id": sid, "tool_name": tool, "tool_input": inp}),
                               env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout
        self.assertIn("weave.py query search", call("s1", "Grep", {"pattern": "x"}))
        self.assertEqual(call("s1", "Grep", {"pattern": "y"}), "")
        self.assertEqual(call("s2", "Grep", {"pattern": "x", "path": ".claude/skills"}), "")
        call("s2", "Bash", {"command": "python3 weave.py query node X"})
        self.assertEqual(call("s2", "Bash", {"command": "grep -r foo ."}), "")
        self.assertIn("additionalContext", call("s3", "Bash", {"command": "cd x && rg foo"}))

    def test_edges_do_not_depend_on_file_order(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import weave
        mk = lambda t: {"fm": weave.split_fm(t)[0], "text": t}
        a, b = mk('---\nuses:\n  - "[[B]]"\n---\nsee [[B]]\n'), mk("back to [[A]]\n")
        self.assertEqual(sorted(weave.edges({"A": a, "B": b})), [("A", "uses", "B")])
        self.assertEqual(sorted(weave.edges({"B": b, "A": a})), [("A", "uses", "B")])

    def test_second_apply_same_day_keeps_first_archive(self):
        self.links([{"a": "Cooking", "b": "Spectral Bias", "relation": "none"}])
        self.links([{"a": "Cooking", "b": "Neural Tangent Kernel", "relation": "none"}])
        done = sorted(p.name for p in self.state.glob("links.*.done.json"))
        self.assertEqual(len(done), 2, done)

    def test_dropped_deadline_keeps_its_node_but_leaves_the_report(self):
        import datetime as dt
        soon = (dt.date.today() + dt.timedelta(days=5)).isoformat()
        (self.root / "memory.md").write_text("# Memory\nGeophysics app due soon. Switched to ICME instead.\n")
        def entity(state, quote):
            self.state.mkdir(parents=True, exist_ok=True)
            (self.state / "entities.json").write_text(json.dumps([{"kind": "deadline", "name": "Geophysics App",
                "due": soon, "state": state, "summary": "s", "quote": quote, "source": "memory.md"}]))
            self.run_weave("apply")
            self.run_weave("report")
            return (self.state / "Weave Report.md").read_text()
        self.assertIn("## Deadlines", entity("open", "Geophysics app due soon."))
        self.assertNotIn("## Deadlines", entity("dropped", "Switched to ICME instead."))
        self.assertIn("state: dropped", self.note("entities/Deadlines/Geophysics App.md"))

    def test_link_to_note_without_frontmatter_adds_it_and_undo_restores(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import weave
        plain = "# Plain\nno frontmatter here\n"
        added = weave.add_to_list(plain, "related", "B")
        self.assertEqual(added, '---\nrelated:\n  - "[[B]]"\n---\n' + plain)
        self.assertEqual(weave.remove_from_list(added, "related", "B"), plain)
        self.assertEqual(weave.remove_from_list(plain, "related", "B"), plain)


def tiny_pdf(text):
    """A one-page PDF with one line of text, xref offsets computed so pdftotext reads it."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"]
    stream = f"BT /F1 10 Tf 20 700 Td ({text}) Tj ET".encode()
    objs += [b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream), b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)


if __name__ == "__main__":
    unittest.main()
