"""NFR-06: updates are visible to other staff within 5 seconds during a 50-transaction peak."""
import time
import unittest

from support import DAY, RestaurantTestCase

LIMIT_SECONDS = 5.0


class NFR06ResponseTime(RestaurantTestCase):
    def test_fifty_transaction_peak_stays_under_five_seconds_in_95_percent_of_cases(self):
        latencies = []
        for i in range(50):
            table = f"T{i % 6 + 1}"
            server = self.staff.sam if i % 2 else self.staff.dana
            start = time.perf_counter()
            # The server enters the order and payment...
            order_id = self.serve(table, server)
            total = self.app.orders.bill(server, order_id).total_cents
            txn = self.app.payments.record_payment(server, order_id, total, "card").transaction
            self.app.floor.set_status(server, table, "needs_reset")
            # ...and the receptionist and manager see it.
            board = {t.table_id: t.status.value for t in self.app.floor.board(self.staff.host)}
            seen = [t.id for t in self.app.payments.list(self.staff.gm, DAY)]
            latencies.append(time.perf_counter() - start)
            self.assertEqual(board[table], "needs_reset")
            self.assertIn(txn.id, seen)
            self.app.floor.set_status(self.staff.host, table, "open")
        within = sum(1 for s in latencies if s < LIMIT_SECONDS)
        self.assertGreaterEqual(within / len(latencies), 0.95, f"slowest: {max(latencies):.3f}s")


if __name__ == "__main__":
    unittest.main()
