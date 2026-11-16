import unittest


class ShowcaseHorizonTests(unittest.TestCase):
    def test_showcase_uses_three_minute_brew_horizon(self):
        from pour_over.__main__ import SHOWCASE_T_END_S

        self.assertEqual(SHOWCASE_T_END_S, 180.0)


if __name__ == "__main__":
    unittest.main()
