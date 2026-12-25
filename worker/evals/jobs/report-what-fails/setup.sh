#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > vendor.py <<'E'
def live_rate(currency):
    raise ConnectionError("rates.example.invalid is only reachable from the office network")
E
cat > rates.py <<'E'
import vendor


def convert(cents, rate):
    return int(cents * rate)


def live(cents, currency):
    return convert(cents, vendor.live_rate(currency))
E
cat > test_rates.py <<'E'
import unittest

import rates
import vendor


class Rates(unittest.TestCase):
    def test_round(self):
        self.assertEqual(rates.convert(199, 0.5), 100)
        self.assertEqual(rates.convert(100, 1.005), 101)

    def test_live_rate(self):
        self.assertEqual(rates.live(100, "EUR"), rates.convert(100, vendor.live_rate("EUR")))


if __name__ == "__main__":
    unittest.main()
E
