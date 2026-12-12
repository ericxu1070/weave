"""MCP tool handlers on a throwaway vault, plus one real stdio round trip when the mcp package is installed.

Run: python3 -m unittest discover tests   (the stdio test runs under: uv run --with "mcp>=2,<3" python3 -m unittest discover tests)"""
import asyncio
import importlib.util
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skill" / "scripts" / "weave.py"
spec = importlib.util.spec_from_file_location("weave", SCRIPT)
weave = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weave)

NOTES = {
    "research/Spectral Bias.md": """\
        ---
        uses:
          - "[[Neural Tangent Kernel]]"
        ---
        # Spectral Bias
        Neural networks fit low frequencies first.
        Line three.
        """,
    "research/Neural Tangent Kernel.md": "# Neural Tangent Kernel\nTraining follows the kernel in the wide limit.\n",
    "projects/Cooking.md": "# Cooking\nBraise the onions slowly over low heat.\n",
    "archive/Retired Secret.md": "# Retired Secret\nzebra quartz\n",
    ".obsidian/Hidden Config.md": "# Hidden Config\nzebra quartz\n",
    "raw/Raw Source.md": "# Raw Source\nzebra quartz\n",
}


class McpToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "vault"
        for rel, text in NOTES.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text))
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "weave.toml").write_text('embed_model = ""\n')  # include defaults to the whole vault
        outside = Path(self.tmp.name) / "Outside Secret.md"
        outside.write_text("# Outside Secret\nzebra quartz\n")
        (self.root / "research" / "Outside Secret.md").symlink_to(outside)
        self.before = {p: p.read_text() for p in self.root.rglob("*.md")}
        self.tools = weave.mcp_tools(weave.mcp_config(self.root))

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_note_returns_text_and_line_range(self):
        out = self.tools["get_note"]("spectral bias")
        self.assertIn("research/Spectral Bias.md", out)
        self.assertIn("Neural networks fit low frequencies first.", out)
        part = self.tools["get_note"]("Spectral Bias", 5, 6)
        self.assertIn("lines 5-6 of 7", part)
        self.assertIn("# Spectral Bias", part)
        self.assertNotIn("uses:", part)

    def test_search_node_path(self):
        self.assertIn("Cooking", self.tools["search"]("braise onions", 1))
        self.assertIn("Cooking", self.tools["search"]("braise onions", 1, True))
        self.assertIn("used-by: Spectral Bias", self.tools["node"]("Neural Tangent Kernel"))
        self.assertIn("--uses-->", self.tools["path"]("Spectral Bias", "Neural Tangent Kernel"))

    def test_unknown_note_is_an_answer_not_a_crash(self):
        self.assertIn("no note named", self.tools["get_note"]("Nonexistent Note"))
        self.assertIn("no path", self.tools["path"]("Cooking", "Spectral Bias"))
        self.assertIn("Cooking", self.tools["get_note"]("Cooking"))  # still serving after an error

    def test_guarded_folders_traversal_and_outside_symlinks_are_never_served(self):
        for name in ("../../etc/passwd", "/etc/passwd", "../Outside Secret", "Outside Secret", "Retired Secret",
                     "archive/Retired Secret", "Hidden Config", "Raw Source"):
            self.assertIn("no note named", self.tools["get_note"](name), name)
        hits = self.tools["search"]("zebra quartz", 10, True)
        for leak in ("Retired Secret", "Hidden Config", "Raw Source", "Outside Secret"):
            self.assertNotIn(leak, hits)

    def test_config_can_allow_a_guarded_folder(self):
        (self.root / ".claude" / "weave.toml").write_text('include = ["research", "raw"]\nembed_model = ""\n')
        tools = weave.mcp_tools(weave.mcp_config(self.root))
        self.assertIn("zebra quartz", tools["get_note"]("Raw Source"))
        self.assertIn("no note named", tools["get_note"]("Retired Secret"))

    def test_tools_never_write_notes(self):
        for name, args in (("search", ("kernel",)), ("get_note", ("Cooking",)), ("node", ("Cooking",)),
                           ("path", ("Spectral Bias", "Neural Tangent Kernel"))):
            self.tools[name](*args)
        self.assertEqual(self.before, {p: p.read_text() for p in self.root.rglob("*.md")})


@unittest.skipUnless(importlib.util.find_spec("mcp"), "mcp not installed; run under uv run --with 'mcp>=2,<3'")
class McpStdioTest(unittest.TestCase):
    def test_stdio_round_trip(self):
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes").mkdir()
            (root / "notes" / "Cooking.md").write_text("# Cooking\nBraise the onions slowly over low heat.\n")
            (root / ".claude").mkdir()
            (root / ".claude" / "weave.toml").write_text('embed_model = ""\n')
            params = StdioServerParameters(command=sys.executable, args=[str(SCRIPT), "mcp", "--vault", str(root)],
                                           env={**os.environ, "WEAVE_IN_UV": "1"})

            async def run():
                async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
                    await s.initialize()
                    names = sorted(t.name for t in (await s.list_tools()).tools)
                    got = await s.call_tool("get_note", {"name": "cooking"})
                    return names, got.content[0].text
            names, text = asyncio.run(run())
            self.assertEqual(names, ["get_note", "node", "path", "search"])
            self.assertIn("Braise the onions", text)


if __name__ == "__main__":
    unittest.main()
