"""AC-MKT-009B-10: the operator guide documents the refresh command and settings."""
from dataclasses import fields
from pathlib import Path
import unittest

from kurafolio.market.refresh_config import RefreshSettings

ROOT = Path(__file__).resolve().parents[1]


class MarketDocsTests(unittest.TestCase):
    def test_ac_mkt_009b_10_operator_guide_names_command_flags_and_defaults(self):
        """AC-MKT-009B-10: refresh-market, flags, migrate-market and every setting default."""
        text = (ROOT / 'docs/market-data.md').read_text(encoding='utf-8')
        for token in ('refresh-market', '--market-file', '--market-config',
                      '--refresh-config', '--once', 'migrate-market'):
            self.assertIn(token, text)
        defaults = RefreshSettings()
        for field in fields(RefreshSettings):
            value = getattr(defaults, field.name)
            literal = 'true' if value is True else str(value)
            self.assertIn(field.name, text)
            self.assertIn(literal, text)
            self.assertRegex(text, RF'`{field.name}`.*?{literal}')


if __name__ == '__main__':
    unittest.main()
