"""Tests sin red: `python3 -m unittest discover tests`."""

import tempfile
import unittest
from datetime import datetime, timezone

from febo import smc
from febo.broker import PaperFutures
from febo.config import Settings
from febo.data import Candle, resample
from febo.state import Blackboard

M15 = 900_000


def series(closes, start=0, vol=10.0):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        out.append(Candle(start + i * M15, o, max(o, c) + 0.5, min(o, c) - 0.5, c, vol))
        prev = c
    return out


class TestSMC(unittest.TestCase):
    def test_swings_and_bos(self):
        c = series([10, 11, 12, 13, 12, 11, 12, 13, 14, 15])
        sw = smc.swings(c, 2)
        self.assertIn("H", [s.kind for s in sw])
        st = smc.structure(c, 2)
        self.assertEqual(st.trend, 1)
        self.assertEqual(st.breaks[-1].kind, "BOS")

    def test_choch(self):
        c = series([10, 12, 14, 16, 14, 13, 15, 16, 17, 15, 13, 11, 9, 8])
        st = smc.structure(c, 2)
        self.assertEqual(st.breaks[-1].dir, -1)
        self.assertEqual(st.breaks[-1].kind, "CHoCH")

    def test_fvg_and_inverse(self):
        c = [Candle(0, 10, 11, 9, 10.5, 1), Candle(M15, 10.5, 15, 10.4, 14.8, 1), Candle(2 * M15, 14.8, 16, 13, 15.5, 1)]
        gaps = smc.fvgs(c)
        self.assertEqual((gaps[0].kind, gaps[0].dir, gaps[0].lo, gaps[0].hi), ("FVG", 1, 11, 13))
        c.append(Candle(3 * M15, 15.5, 15.6, 10, 10.2, 1))  # cierra debajo del FVG -> iFVG bajista
        g = smc.fvgs(c)[0]
        self.assertEqual((g.kind, g.dir), ("iFVG", -1))

    def test_killzones_argentina(self):
        # 10:00 UTC = 07:00 ART -> Londres; 16:00 UTC = 13:00 ART -> NY Open; 03:00 UTC = 00:00 ART -> ninguna
        self.assertEqual(smc.killzone(datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)), "Londres")
        self.assertEqual(smc.killzone(datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)), "NY Open")
        self.assertEqual(smc.killzone(datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)), "Asia")
        self.assertIsNone(smc.killzone(datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)))

    def test_options_eve(self):
        # primer viernes de enero 2027 = 1/1 -> víspera jueves 31/12/2026
        self.assertTrue(smc.options_eve(datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)))
        self.assertFalse(smc.options_eve(datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)))

    def test_smt(self):
        eth = series([10] * 18 + [9.9, 9.8, 9.9, 9.8, 9.7, 9.8])
        btc = series([100] * 18 + [101, 103, 104, 103, 102, 103])
        self.assertEqual(smc.smt(eth, btc)[0], "bear")

    def test_resample(self):
        c = series([float(i) for i in range(8)])
        h = resample(c, "1h")
        self.assertEqual(len(h), 2)
        self.assertEqual(h[0].o, c[0].o)
        self.assertEqual(h[1].c, c[7].c)


class TestBroker(unittest.TestCase):
    def setUp(self):
        self.s = Settings()
        self.b = PaperFutures(Blackboard(tempfile.mkdtemp()), self.s)

    def _order(self, **kw):
        su = {"id": "S-1", "direction": "Short", "side": -1, "entry": 100.0, "sl": 102.0, "tp1": 98.0, "tp2": 95.0,
              "rr": 2.5, "grade": "A", "entry_zone": [99.5, 100.5], "killzone": "Londres", "funding_label": "neutral",
              "smt": "N/A", "zone": "OB 1H", "confirmation": "CHoCH 15M", **kw}
        self.b.place(su, 1.0, 0)

    def test_short_tp1_then_tp2(self):
        self._order()
        self.b.on_candle(Candle(0, 99.0, 100.2, 98.9, 99.5, 1), None)      # llena en 100
        self.assertIsNotNone(self.b.acct["position"])
        self.b.on_candle(Candle(M15, 99.5, 99.6, 97.9, 98.2, 1), None)     # TP1: cierra 50%, SL a entrada
        p = self.b.acct["position"]
        self.assertTrue(p["tp1_done"])
        self.assertEqual(p["sl"], 100.0)
        self.b.on_candle(Candle(2 * M15, 98.2, 98.3, 94.9, 95.1, 1), None)  # TP2
        self.assertIsNone(self.b.acct["position"])
        row = self.b.board.journal_rows()[-1]
        self.assertTrue(row["cierre"].startswith("TP completo"))
        self.assertGreater(float(row["pnl_usd"]), 0)

    def test_short_stop(self):
        self._order()
        self.b.on_candle(Candle(0, 99.0, 100.2, 98.9, 99.5, 1), None)
        self.b.on_candle(Candle(M15, 99.5, 102.5, 99.4, 101.0, 1), None)
        self.assertIsNone(self.b.acct["position"])
        self.assertEqual(self.b.board.journal_rows()[-1]["cierre"], "SL")
        self.assertLess(self.b.acct["equity"], self.s.risk.starting_equity)

    def test_invalidation_close_beyond_zone(self):
        self._order()
        self.b.on_candle(Candle(0, 99.0, 100.2, 98.9, 99.5, 1), None)
        self.b.on_candle(Candle(M15, 99.5, 101.0, 99.4, 100.8, 1), None)  # cierra arriba de 100.5, sin tocar SL
        self.assertEqual(self.b.board.journal_rows()[-1]["cierre"], "Invalidación (cierre 15M fuera de la zona)")

    def test_order_expires(self):
        self._order()
        for i in range(self.s.strategy.entry_expiry_15m):
            self.b.on_candle(Candle(i * M15, 99.0, 99.5, 98.9, 99.2, 1), None)
        self.assertIsNone(self.b.acct["order"])

    def test_funding_short_receives_positive(self):
        self._order()
        self.b.on_candle(Candle(0, 99.0, 100.2, 98.9, 99.5, 1), None)
        eq = self.b.acct["equity"]
        self.b.on_candle(Candle(M15, 99.5, 99.8, 99.3, 99.5, 1), 0.001)
        self.assertGreater(self.b.acct["equity"], eq)


if __name__ == "__main__":
    unittest.main()
