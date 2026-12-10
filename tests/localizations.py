#!/usr/bin/env python3
"""Verify that the interface and guided help ship together in every locale."""

import json
import os
from pathlib import Path
import plistlib
import re


project = Path(__file__).resolve().parents[1]
resources = Path(os.environ.get(
    "DIRSCHL_LOCALIZATION_RESOURCES", project / "Resources" / "Localizations"
))
languages = {"ar", "de", "en", "es", "fr", "hi", "ja", "ko", "zh-Hans"}
topics = {"start", "destination", "connection", "database", "scope", "check",
          "backup", "batch", "files", "restore", "schedule", "groups", "compare",
          "trash", "security", "keys", "transfer"}
restore_symbols = {"security", "local", "online", "transfer", "save", "delete"}
placeholder = re.compile(r"\{\d+\}")

with (project / "Info.plist").open("rb") as stream:
    assert set(plistlib.load(stream)["CFBundleLocalizations"]) == languages

english = json.loads((resources / "en.lproj" / "Interface.json").read_text())
for path in (project / "Sources").glob("*.swift"):
    source = path.read_text()
    keys = {json.loads(match) for match in re.findall(r'\blocalized\(("(?:[^"\\]|\\.)*")', source)}
    assert keys <= english.keys(), (path.name, keys - english.keys())

for language in languages:
    folder = resources / (language + ".lproj")
    help_topics = json.loads((folder / "Help.json").read_text())
    assert set(help_topics) == topics, language
    for topic, article in help_topics.items():
        assert article["introduction"] and article["note"] and len(article["steps"]) >= 2, (language, topic)
        assert all(article["steps"]), (language, topic)
    restore = help_topics["restore"]
    assert set(restore["symbols"]) == restore_symbols and all(restore["symbols"].values()), language
    assert "database.sql" in restore["note"], language
    if language == "de":
        continue  # German interface copy supplies the lookup keys and fallback.
    catalog = json.loads((folder / "Interface.json").read_text())
    assert catalog.keys() == english.keys(), language
    for key, translation in catalog.items():
        assert translation.strip(), (language, key)
        expected = set(placeholder.findall(english[key]))
        assert set(placeholder.findall(translation)) == expected, (language, key)

print(f"{len(languages)} Sprachen, {len(english)} Oberflächentexte und {len(topics)} Hilfethemen pro Sprache geprüft.")
