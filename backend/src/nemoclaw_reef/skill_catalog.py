"""Curated catalog of Hermes skills exposed to the agent builder UI.

Every slug here is a skill bundled in NemoClaw's ``hermes-sandbox`` image
(``/sandbox/.hermes/skills/<category>/<slug>/SKILL.md``), so it works with no
network access. When an agent is prepared in a sandbox, its chosen skills are
copied into its own Hermes profile (see ``integrations/hermes_cli``); the
agent's ``skills`` tool then lists and loads exactly those.

``needs_setup`` marks skills whose instructions rely on something outside the
sandbox (API keys, extra CLIs, network egress that must be approved).
"""

from __future__ import annotations


SKILL_CATALOG: list[dict[str, str | bool]] = [
    {"slug": "plan", "name": "Plan",
     "description": "Write a markdown plan before doing the work.", "needs_setup": False},
    {"slug": "test-driven-development", "name": "Test-Driven Development",
     "description": "RED-GREEN-REFACTOR: write the test first, then the code.", "needs_setup": False},
    {"slug": "systematic-debugging", "name": "Systematic Debugging",
     "description": "Four-phase root-cause debugging before fixing.", "needs_setup": False},
    {"slug": "codebase-inspection", "name": "Codebase Inspection",
     "description": "Measure a codebase: lines of code, languages, ratios.", "needs_setup": False},
    {"slug": "requesting-code-review", "name": "Code Review",
     "description": "Pre-commit review: quality gates and a security scan.", "needs_setup": False},
    {"slug": "grounded-citations", "name": "Grounded Citations",
     "description": "Ground answers in cited, verifiable sources.", "needs_setup": False},
    {"slug": "humanizer", "name": "Humanizer",
     "description": "Rewrite text so it reads like a person wrote it.", "needs_setup": False},
    {"slug": "meeting-action-items", "name": "Meeting Action Items",
     "description": "Turn notes into owners, decisions and next steps.", "needs_setup": False},
    {"slug": "document-to-action-items", "name": "Document to Action Items",
     "description": "Extract actionable items from a document.", "needs_setup": False},
    {"slug": "xlsx", "name": "Spreadsheets",
     "description": "Create, read and edit Excel workbooks and CSVs.", "needs_setup": False},
    {"slug": "ascii-art", "name": "ASCII Art",
     "description": "Banners and diagrams in plain text.", "needs_setup": False},
    {"slug": "architecture-diagram", "name": "Architecture Diagram",
     "description": "Dark-themed SVG architecture diagrams as HTML.", "needs_setup": False},
    {"slug": "sketch", "name": "Sketch",
     "description": "Throwaway HTML mockups to compare design variants.", "needs_setup": False},
    {"slug": "arxiv", "name": "arXiv",
     "description": "Search arXiv papers (needs an approved egress rule).", "needs_setup": True},
    {"slug": "huggingface-hub", "name": "Hugging Face Hub",
     "description": "Search and download models/datasets (needs egress).", "needs_setup": True},
]
