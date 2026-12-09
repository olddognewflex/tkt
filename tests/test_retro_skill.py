"""TKT-127: the `retro` skill and the two skills that hand off to it.

`retro` reviews a session (plus the ticket's record when given a key) and
proposes ranked environment fixes. It ships as the canonical skill and two
condensed copies (Copilot, Gemini); a harness reading only its copy must still
get the load-bearing rules: it proposes only, and reviewer rules live in the
consumer-owned `docs/CODING_STANDARDS.md`. `self-review` reads that file in
every copy, and `automated-sdlc` offers `retro` after a troubled run.

Break-It dimensions covered: drift across copies (every self-review copy,
discovered, with a floor so discovery cannot pass vacuously), portability
(no backend names in the skill or its copies), and frontmatter shape (name
and `model_tier`, which `tkt cfg route retro` falls back to). Offline.

    python3 -m unittest tests.test_retro_skill
"""
import os
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CANONICAL = "skills/retro/SKILL.md"
COPIES = (
    ".github/prompts/retro.prompt.md",
    ".gemini/commands/retro.toml",
)

STANDARDS = "docs/CODING_STANDARDS.md"

# AGENTS.md "Core portability rules": skill text never names a backend.
BACKENDS = re.compile(r"\b(acli|jira|linear|tempo|graphql)\b", re.I)
PROPOSE_ONLY = re.compile(r"\bproposes? only\b", re.I)

# The floor: these exist today. Discovery may find more, never fewer. Walks
# the tree rather than `git ls-files` so a copy not yet committed counts.
KNOWN_SELF_REVIEW = {
    "skills/self-review/SKILL.md",
    ".agents/workflows/self-review.md",
    ".augment/commands/self-review.md",
    ".clinerules/workflows/self-review.md",
    ".continue/prompts/self-review.prompt",
    ".cursor/commands/self-review.md",
    ".cursor/skills/self-review/SKILL.md",
    ".gemini/commands/self-review.toml",
    ".github/prompts/self-review.prompt.md",
    ".opencode/commands/self-review.md",
    ".windsurf/workflows/self-review.md",
}
AUTOMATED_SDLC = (
    "skills/automated-sdlc/SKILL.md",
    ".github/prompts/automated-sdlc.prompt.md",
    ".gemini/commands/automated-sdlc.toml",
)
SURFACES = ("skills", ".agents", ".augment", ".clinerules", ".continue",
            ".cursor", ".gemini", ".github", ".opencode", ".windsurf")


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def prompt_text(rel: str) -> str:
    """The text a harness sees: a TOML command's parsed `prompt`, else the file."""
    if rel.endswith(".toml"):
        return tomllib.loads(read(rel))["prompt"]
    return read(rel)


def frontmatter(text: str) -> dict:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise AssertionError("no frontmatter")
    out = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            out[key.strip()] = value.strip().strip("'\"")
    return out


def self_review_copies() -> set:
    found = set()
    for top in SURFACES:
        for path in (ROOT / top).rglob("*"):
            if not path.is_file():
                continue
            if path.name.split(".")[0] == "self-review" or \
                    (path.name == "SKILL.md" and path.parent.name == "self-review"):
                found.add(path.relative_to(ROOT).as_posix())
    return found


class RetroSkill(unittest.TestCase):

    def test_skill_and_copies_exist(self):
        for rel in (CANONICAL,) + COPIES:
            with self.subTest(path=rel):
                self.assertTrue((ROOT / rel).is_file(), f"{rel} missing")

    def test_frontmatter_names_retro_at_deep_tier(self):
        fm = frontmatter(read(CANONICAL))
        self.assertEqual(fm.get("name"), "retro")
        self.assertEqual(fm.get("model_tier"), "deep")
        self.assertTrue(fm.get("description"))

    def test_copies_parse_and_describe_themselves(self):
        self.assertTrue(frontmatter(read(COPIES[0])).get("description"))
        doc = tomllib.loads(read(COPIES[1]))
        self.assertTrue(doc.get("description"))
        self.assertTrue(doc.get("prompt"))

    def test_no_backend_names(self):
        for rel in (CANONICAL,) + COPIES:
            with self.subTest(path=rel):
                self.assertEqual(BACKENDS.findall(read(rel)), [])

    def test_every_copy_keeps_the_load_bearing_rules(self):
        for rel in COPIES:
            with self.subTest(path=rel):
                text = prompt_text(rel)
                self.assertRegex(text, PROPOSE_ONLY)
                self.assertIn(STANDARDS, text)
                # Rules never go where every session loads them.
                self.assertIn("pointers only", text)
                self.assertIn("pack-managed", text)
                # Each accepted item is applied or filed; skips are allowed.
                self.assertIn("tkt create", text)
                self.assertRegex(text, r"(?i)apply now")
                # The ticket comment is conditional on a key.
                self.assertRegex(text, r"With `\$KEY` only")

    def test_every_copy_declares_its_key_input(self):
        input_line = re.compile(r"^\W*Input:.*`\$KEY`", re.MULTILINE)
        for rel in COPIES:
            with self.subTest(path=rel):
                text = prompt_text(rel)
                m = input_line.search(text)
                self.assertIsNotNone(m, "no Input line declaring $KEY")
                self.assertGreaterEqual(text.index("$KEY"), m.start(),
                                        "$KEY used before the Input line")


class HandOffs(unittest.TestCase):

    def test_self_review_discovery_floor(self):
        self.assertEqual(KNOWN_SELF_REVIEW - self_review_copies(), set())

    def test_every_self_review_copy_reads_the_standards_file(self):
        for rel in sorted(self_review_copies()):
            with self.subTest(path=rel):
                self.assertIn(STANDARDS, prompt_text(rel))

    def test_automated_sdlc_offers_retro(self):
        for rel in AUTOMATED_SDLC:
            with self.subTest(path=rel):
                text = prompt_text(rel)
                self.assertIsNotNone(
                    re.search(r"`retro`|\*\*retro\*\*", text),
                    "no offer of retro")
                # Offer only: never started without the user asking.
                self.assertIsNotNone(
                    re.search(r"(?i)never\s+run\s+it\s+unasked", text),
                    "no 'never run it unasked'")


if __name__ == "__main__":
    unittest.main()
