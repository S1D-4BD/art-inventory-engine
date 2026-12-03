import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import build_inventory
import inventory_engine
from inventory import db, similarity, state, teams


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.work = {
            "artwork_id": "work-1",
            "artist_id": "artist-1",
            "artist_name": "Artist",
            "title": "Inventory work",
            "embedding": "[1, 0]",
            "medium_lower_level": ["oil"],
            "medium_higher_level": ["painting"],
            "medium": "Oil",
            "size_height": 10,
            "size_width": 10,
            "image_url": "",
        }
        self.lot = {
            **self.work,
            "artwork_id": "sold-1",
            "transaction_id": "sale-1",
            "title": "Sold work",
            "auction_date": "2026-01-01",
            "auction_house_name": "Example",
            "currency": "USD",
            "hammer_price_usd": 20000,
            "premium_price_usd": None,
            "high_estimate_usd": 10000,
            "link": "",
        }

    def test_similarity_with_missing_optional_data(self):
        match = similarity.similarity(self.lot, self.work)
        self.assertEqual(match["score"], 100)
        self.assertEqual(match["medium"], 1)
        self.assertEqual(match["size"], 1)
        self.assertIsNone(similarity.similarity({**self.lot, "embedding": None}, self.work))
        match = similarity.similarity({**self.lot, "size_height": None}, self.work)
        self.assertEqual(match["score"], 100)
        self.assertIsNone(match["size"])

    def test_shared_database_fetch(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{"id": 1}]
        self.assertEqual(db.fetch(connection, "SELECT 1"), [{"id": 1}])
        cursor.execute.assert_called_once_with("SELECT 1", {})
        self.assertIs(build_inventory.fetch, db.fetch)
        self.assertIs(inventory_engine.fetch, db.fetch)

    def test_teams_card_and_delivery_retry(self):
        lot = {**self.lot, "hammer_usd": 20000, "hammer_is_estimated": False}
        card = teams.teams_card(lot, self.work, {"inv_id": "INV-1"}, {
            "score": 100, "image": 1, "medium": 1, "size": 1,
        })
        body = card["attachments"][0]["content"]["body"]
        self.assertIn("Match 100/100", body[0]["text"])
        self.assertEqual(teams.money(20000), "$20,000")
        responses = [MagicMock(status_code=429, text="retry"), MagicMock(status_code=200)]
        with patch.object(teams.requests, "post", side_effect=responses) as post, \
                patch.object(teams.time, "sleep") as sleep:
            self.assertEqual(teams.post_to_teams("webhook", card), (True, ""))
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "alerts.json")
            self.assertEqual(state.load_state(path), {"sent": {}})
            key = state.alert_key(self.lot, {"inv_id": "INV-1"})
            history = {"sent": {key: "2026-01-01"}}
            state.save_state(path, history)
            self.assertEqual(state.load_state(path), history)

    def test_engine_dry_run_and_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory_path = root / "inventory.csv"
            with inventory_path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=["artwork_id", "inv_id", "confidence"])
                writer.writeheader()
                writer.writerow({"artwork_id": "work-1", "inv_id": "INV-1", "confidence": "confirmed_match"})
            history_path = root / "state.json"
            report_path = root / "report.csv"
            args = ["inventory_engine.py", "--database-url", "test", "--inventory", str(inventory_path),
                    "--state", str(history_path), "--report", str(report_path), "--since", "2026-01-01",
                    "--until", "2026-01-01"]

            def run(extra_args):
                with patch("sys.argv", args + extra_args), \
                        patch.object(inventory_engine, "connect") as connect, \
                        patch.object(inventory_engine, "fetch", side_effect=[[self.work], [self.lot]]), \
                        patch.object(inventory_engine, "post_to_teams", return_value=(True, "")) as post, \
                        redirect_stdout(io.StringIO()):
                    connect.return_value.__enter__.return_value = MagicMock()
                    result = inventory_engine.main()
                return result, post.call_count

            self.assertEqual(run(["--dry-run"]), (0, 0))
            self.assertFalse(history_path.exists())
            with report_path.open(encoding="utf-8", newline="") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["score"], "100.0")
            self.assertEqual(run(["--teams-webhook", "test"]), (0, 1))
            self.assertEqual(run(["--teams-webhook", "test"]), (0, 0))

    def test_builder_preserves_team_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "inventory.csv"
            previous = {column: "" for column in build_inventory.COLUMNS}
            previous.update(inv_id="INV-1", artwork_id="chosen", confidence="team_validated")
            item = {"inv_id": "INV-1", "artist": "Artist", "title": "Work", "status": ""}
            args = ["build_inventory.py", "--database-url", "test", "--output", str(output)]
            with patch("sys.argv", args), \
                    patch.object(build_inventory, "read_inventory", return_value=[item]), \
                    patch.object(build_inventory, "read_existing", return_value={"INV-1": previous}), \
                    patch.object(build_inventory, "connect") as connect, \
                    patch.object(build_inventory, "fetch", side_effect=[[], []]), \
                    redirect_stdout(io.StringIO()):
                connect.return_value.__enter__.return_value = MagicMock()
                self.assertEqual(build_inventory.main(), 0)
            with output.open(encoding="utf-8-sig", newline="") as file:
                row = next(csv.DictReader(file))
            self.assertEqual(row["artwork_id"], "chosen")
            self.assertEqual(row["confidence"], "team_validated")

    def test_default_data_paths(self):
        args = ["build_inventory.py", "--database-url", "test"]
        with patch("sys.argv", args), \
                patch.object(build_inventory, "read_inventory", return_value=[]) as read_inventory, \
                patch.object(build_inventory, "read_existing", side_effect=RuntimeError("stop")) as read_existing:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                build_inventory.main()
        read_inventory.assert_called_once_with("data/IA_Inventory.xlsx")
        read_existing.assert_called_once_with("data/inventory_map.csv")

        args = ["inventory_engine.py", "--database-url", "test", "--dry-run"]
        with patch("sys.argv", args), \
                patch.object(inventory_engine, "read_inventory_map", side_effect=RuntimeError("stop")) as read_map:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                inventory_engine.main()
        read_map.assert_called_once_with("data/inventory_map.csv")


if __name__ == "__main__":
    unittest.main()
