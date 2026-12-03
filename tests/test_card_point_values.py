"""Tests for get_card_point_value rank normalization and unparseable values (B12)."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

try:
    import cv2
    import numpy

    from auto_bot import JOKER_ID, get_card_point_value

    HAVE_DEPS = True
except ImportError:
    HAVE_DEPS = False
    get_card_point_value = None
    JOKER_ID = 99


class TestGetCardPointValue(unittest.TestCase):
    def setUp(self):
        if not HAVE_DEPS:
            self.skipTest("numpy / cv2 / ddddocr not installed")

    def test_joker_returns_zero(self):
        card = SimpleNamespace(card_id=JOKER_ID, rank="JOKER")
        self.assertEqual(get_card_point_value(card), 0)

    def test_numeric_ranks(self):
        for num in range(2, 11):
            card = SimpleNamespace(card_id=1, rank=str(num))
            self.assertEqual(get_card_point_value(card), num)

    def test_face_cards_and_aces(self):
        mapping = {
            "J": 11,
            "JACK": 11,
            "Q": 12,
            "QUEEN": 12,
            "K": 13,
            "KING": 13,
            "A": 14,
            "ACE": 14,
            "1": 14,
        }
        for rank_str, expected in mapping.items():
            card = SimpleNamespace(card_id=1, rank=rank_str)
            self.assertEqual(get_card_point_value(card), expected)

    def test_dotted_rank_strings(self):
        card = SimpleNamespace(card_id=1, rank="Rank.ACE")
        self.assertEqual(get_card_point_value(card), 14)
        card2 = SimpleNamespace(card_id=1, rank="Card.TEN")
        self.assertEqual(get_card_point_value(card2), 10)

    def test_unparseable_rank_returns_none(self):
        for invalid in ["UNKNOWN", "??", "XYZ", "", "99"]:
            card = SimpleNamespace(card_id=99, rank=invalid)
            self.assertIsNone(get_card_point_value(card))


class TestPokerEngine(unittest.TestCase):
    def test_verify_engine(self):
        try:
            import poker_core

            poker_core.verify_engine()
        except ImportError:
            self.skipTest("poker_core / numba not installed in this environment")


class TestGameDateReset(unittest.TestCase):
    def test_eastern_rollover_boundaries(self):
        if not HAVE_DEPS:
            self.skipTest("auto_bot dependencies not installed")
        import datetime

        from auto_bot import format_session_timestamp, get_game_date

        # Summer EDT (UTC-4): 20:00 UTC == 16:00 EDT == 05:00 JST next day
        # 19:59:59 UTC (15:59:59 EDT / 04:59:59 JST) -> belongs to 2026-10-03 JST game day
        t1 = datetime.datetime(2026, 10, 3, 19, 59, 59, tzinfo=datetime.UTC)
        self.assertEqual(get_game_date(t1), "2026-10-03")

        # 20:00:00 UTC (16:00:00 EDT / 05:00:00 JST) -> new JST game day 2026-10-04
        t2 = datetime.datetime(2026, 10, 3, 20, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual(get_game_date(t2), "2026-10-04")

        # Winter EST (UTC-5): 20:00 UTC == 15:00 EST == 05:00 JST next day (DST-independent)
        # 19:59:59 UTC (14:59:59 EST / 04:59:59 JST) -> belongs to 2026-01-15 JST game day
        t3 = datetime.datetime(2026, 1, 15, 19, 59, 59, tzinfo=datetime.UTC)
        self.assertEqual(get_game_date(t3), "2026-01-15")

        # 20:00:00 UTC (15:00:00 EST / 05:00:00 JST) -> new JST game day 2026-01-16
        t4 = datetime.datetime(2026, 1, 15, 20, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual(get_game_date(t4), "2026-01-16")

        # Explicit 3:00 PM EST (-05:00) boundary check
        est = datetime.timezone(datetime.timedelta(hours=-5))
        t5 = datetime.datetime(2026, 12, 2, 15, 0, 0, tzinfo=est)
        self.assertEqual(get_game_date(t5), "2026-12-03")

        # Session header formats local time alongside JST reference
        formatted = format_session_timestamp(t5)
        self.assertEqual(formatted, "2026-12-02 15:00:00 (JST: 2026-12-03 05:00:00)")

    def test_auto_play_loop_start_bet_date_handling(self):
        import contextlib
        import io
        from unittest.mock import patch

        import auto_bot

        with (
            patch.object(auto_bot, "capture_game_window") as mock_cap,
            patch.object(auto_bot, "detect_game_state") as mock_state,
            patch.object(auto_bot, "find_and_click_icon", return_value=False),
            patch.object(auto_bot, "load_config", return_value={"debug_logging": False}),
            patch.object(auto_bot, "load_daily_data", return_value=(0, 0)),
            patch.object(auto_bot, "save_daily_data"),
            patch.object(auto_bot, "clear_pending_cashout"),
            patch.object(auto_bot, "save_pending_cashout"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            mock_cap.return_value = (
                numpy.zeros((100, 100, 3), dtype=numpy.uint8),
                0,
                0,
            )

            def fake_state(img, *args, **kwargs):
                auto_bot.bot_running = False
                return "START_BET"

            mock_state.side_effect = fake_state
            auto_bot.bot_running = True
            try:
                auto_bot.auto_play_loop()
            except UnboundLocalError:
                self.fail("auto_play_loop raised UnboundLocalError on current_game_date")
            finally:
                auto_bot.bot_running = False
                auto_bot._debug_logging_enabled = None


class TestCurrentlyHeldIndices(unittest.TestCase):
    def test_held_indices_detection(self):
        import auto_bot

        # Not 5 cards returns empty set
        self.assertEqual(auto_bot.get_currently_held_indices([]), set())
        self.assertEqual(auto_bot.get_currently_held_indices([(0, 341, 100, 150)] * 4), set())

        # No cards held (all baseline y around 341)
        rects_none = [(100 * i, 341, 120, 200) for i in range(5)]
        self.assertEqual(auto_bot.get_currently_held_indices(rects_none, 1080), set())

        # Cards 0 and 2 held (shifted down y around 380 vs baseline 341)
        rects_partial = [
            (0, 380, 120, 200),
            (100, 341, 120, 200),
            (200, 382, 120, 200),
            (300, 340, 120, 200),
            (400, 341, 120, 200),
        ]
        self.assertEqual(auto_bot.get_currently_held_indices(rects_partial, 1080), {0, 2})

        # All 5 cards held (all shifted down y around 380)
        rects_all = [(100 * i, 380, 120, 200) for i in range(5)]
        self.assertEqual(auto_bot.get_currently_held_indices(rects_all, 1080), {0, 1, 2, 3, 4})

        # Frame with lock icon stamped under cards 1 and 3
        h_frame, w_frame = 500, 800
        mock_img = numpy.zeros((h_frame, w_frame, 3), dtype=numpy.uint8)
        rects_flat = [(150 * i, 200, 120, 180) for i in range(5)]
        lock_tpl = auto_bot.get_template(auto_bot.TPL_CARD_LOCK)
        if lock_tpl is not None:
            tw = max(10, round(120 * 0.11))
            th = max(10, round(tw * (lock_tpl.shape[0] / max(1, lock_tpl.shape[1]))))
            scaled_lock = cv2.resize(lock_tpl, (tw, th))
            for held_idx in (1, 3):
                rx, ry, _rw, rh = rects_flat[held_idx]
                by0 = ry + int(0.75 * rh)
                bx0 = rx + 10
                mock_img[by0 : by0 + th, bx0 : bx0 + tw] = cv2.cvtColor(scaled_lock, cv2.COLOR_GRAY2BGR)

            self.assertEqual(
                auto_bot.get_currently_held_indices(rects_flat, h_frame, img=mock_img),
                {1, 3},
            )


if __name__ == "__main__":
    unittest.main()
