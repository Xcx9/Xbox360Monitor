import ast
import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import i18n


class Languages(unittest.TestCase):
    def test_catalog_matches_source(self):
        catalog = json.loads(i18n.CATALOG.read_text("utf-8"))
        sources = set()
        for path in Path(__file__).parent.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", None) == "tr"
                ):
                    source = ast.literal_eval(node.args[0])
                    sources.add(source)
                    translated = catalog[source]
                    self.assertTrue(translated.strip())
                    self.assertEqual(
                        sorted(re.findall(r"{\d+}", source)),
                        sorted(re.findall(r"{\d+}", translated)),
                        source,
                    )
                    if len(node.args) > 1:
                        translated.format(*range(len(node.args) - 1))
        self.assertEqual(sources, set(catalog))

    def test_language_selection(self):
        with (
            TemporaryDirectory() as folder,
            patch("console_config.data_dir", return_value=Path(folder)),
            patch.dict(os.environ, XM_LANGUAGE=""),
            patch.dict(i18n.translations),
        ):
            with patch("locale.getlocale", return_value=("ru_RU", "UTF-8")):
                self.assertEqual(i18n.preferred_language(), "ru")
            i18n.save_language("en")
            i18n.initialize()
            self.assertEqual(i18n.other_language(), "ru")
            os.environ["XM_LANGUAGE"] = "ru"
            i18n.initialize()
            self.assertEqual(i18n.other_language(), "en")
