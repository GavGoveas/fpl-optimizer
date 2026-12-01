import unittest
from src.optimizer.transfers import TransferOptimizer

class TestOptimizer(unittest.TestCase):

    def setUp(self):
        squad = [
            {"id": 1, "position": "MID", "price": 7.0, "expected_points": 4.0},
            {"id": 2, "position": "FWD", "price": 8.0, "expected_points": 5.0},
        ]
        players = [
            {"id": 3, "position": "MID", "price": 7.0, "expected_points": 7.0},
            {"id": 4, "position": "FWD", "price": 8.0, "expected_points": 6.0},
        ]
        self.optimizer = TransferOptimizer(squad, players, free_transfers=1)

    def test_single_transfer_recommendation(self):
        recommendation = self.optimizer.recommend_single_transfer()
        self.assertIsNotNone(recommendation)
        self.assertIn('player_out', recommendation)
        self.assertIn('player_in', recommendation)

    def test_multiple_transfer_recommendation(self):
        recommendation = self.optimizer.recommend_multiple_transfers()
        self.assertIsNotNone(recommendation)
        self.assertIsInstance(recommendation, list)
        self.assertGreater(len(recommendation), 0)

    def test_transfer_hit_analysis(self):
        hit_analysis = self.optimizer.analyze_transfer_hits()
        self.assertIsInstance(hit_analysis, dict)
        self.assertEqual(hit_analysis['hit_count'], 0)
        self.assertEqual(hit_analysis['hit_cost'], 0)
        self.assertEqual(hit_analysis['gross_gain'], 3)
        self.assertFalse(hit_analysis['should_take_hits'])

    def test_transfer_count_uses_profitable_free_transfer(self):
        optimizer = TransferOptimizer(
            squad=[{"id": 1, "position": "MID", "price": 7, "expected_points": 4}],
            players=[{"id": 2, "position": "MID", "price": 7, "expected_points": 7}],
            free_transfers=1,
        )

        analysis = optimizer.analyze_transfer_hits()

        self.assertEqual(analysis['transfer_count'], 1)
        self.assertEqual(analysis['hit_count'], 0)

    def test_necessary_plan_can_justify_hits_after_hit_cost(self):
        optimizer = TransferOptimizer(
            squad=[
                {"id": 1, "position": "MID", "price": 7, "expected_points": 2},
                {"id": 2, "position": "FWD", "price": 8, "expected_points": 2},
            ],
            players=[
                {"id": 3, "position": "MID", "price": 7, "expected_points": 10},
                {"id": 4, "position": "FWD", "price": 8, "expected_points": 9},
            ],
            free_transfers=1,
        )

        analysis = optimizer.analyze_transfer_hits()

        self.assertTrue(analysis["transfer_necessary"])
        self.assertTrue(analysis["should_take_hits"])
        self.assertEqual(analysis["hit_count"], 1)

    def test_selling_price_splits_only_the_capital_gain(self):
        self.assertEqual(TransferOptimizer.calculate_selling_price(5.0, 5.3), 5.1)
        self.assertEqual(TransferOptimizer.calculate_selling_price(5.3, 5.0), 5.0)

    def test_transfer_affordability_uses_purchase_price_adjusted_sale_value(self):
        optimizer = TransferOptimizer(
            squad=[{"id": 1, "position": "MID", "price": 5.3, "purchase_price": 5.0, "expected_points": 2}],
            players=[{"id": 2, "position": "MID", "price": 5.1, "expected_points": 8}],
            bank=0,
        )

        assert optimizer.recommend_single_transfer() is not None

    def test_transfer_affordability_prefers_official_selling_price(self):
        optimizer = TransferOptimizer(
            squad=[{"id": 1, "position": "MID", "price": 5.3, "selling_price": 5.1, "expected_points": 2}],
            players=[{"id": 2, "position": "MID", "price": 5.2, "expected_points": 8}],
            bank=0,
        )

        assert optimizer.recommend_single_transfer() is None

    def test_transfer_uses_supplied_team_and_transfer_limits(self):
        squad = [
            {"id": 1, "position": "MID", "team": 1, "price": 5, "expected_points": 1},
            {"id": 2, "position": "DEF", "team": 2, "price": 5, "expected_points": 1},
            {"id": 3, "position": "DEF", "team": 2, "price": 5, "expected_points": 1},
            {"id": 4, "position": "DEF", "team": 2, "price": 5, "expected_points": 1},
        ]
        players = [
            {"id": 5, "position": "MID", "team": 2, "price": 5, "expected_points": 10},
            {"id": 6, "position": "DEF", "team": 3, "price": 5, "expected_points": 9},
        ]
        optimizer = TransferOptimizer(
            squad,
            players,
            team_limit=4,
            transfer_limit=1,
        )

        assert optimizer.recommend_single_transfer()["player_in"]["id"] == 5
        assert len(optimizer.recommend_multiple_transfers()) == 1

if __name__ == '__main__':
    unittest.main()