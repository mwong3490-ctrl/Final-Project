"""REQ-06 and REQ-07: live table status and the receptionist-to-server handoff."""
import unittest

from cashtrack import InvalidTransition, TableStatus, ValidationError

from support import DAY, RestaurantTestCase


class REQ06TableStatus(RestaurantTestCase):
    def status(self, table):
        return next(t.status for t in self.app.floor.board(self.staff.host) if t.table_id == table)

    def test_server_status_change_is_on_the_receptionists_board_immediately(self):
        order_id = self.serve("T1")
        self.assertEqual(self.status("T1"), TableStatus.SEATED)
        self.app.payments.record_payment(self.staff.sam, order_id, 1750, "card")
        self.app.floor.set_status(self.staff.sam, "T1", "needs_reset")
        self.assertEqual(self.status("T1"), TableStatus.NEEDS_RESET)
        self.app.floor.set_status(self.staff.sam, "T1", "open")
        self.assertEqual(self.status("T1"), TableStatus.OPEN)

    def test_cannot_seat_an_occupied_table(self):
        self.serve("T1")
        with self.assertRaises(ValidationError) as ctx:
            self.app.floor.seat_party(self.staff.host, "T1", "dana", party_name="Next", party_size=2)
        self.assertEqual(ctx.exception.issues[0].code, "table_not_open")

    def test_cannot_skip_the_reset_step(self):
        self.serve("T1")
        with self.assertRaises(InvalidTransition):
            self.app.floor.set_status(self.staff.sam, "T1", "open")

    def test_releasing_a_table_with_an_unpaid_check_warns(self):
        self.serve("T1")
        with self.assertRaises(ValidationError) as ctx:
            self.app.floor.set_status(self.staff.sam, "T1", "needs_reset")
        self.assertEqual(ctx.exception.issues[0].code, "unpaid_check")
        self.app.floor.set_status(self.staff.sam, "T1", "needs_reset", acknowledge_warnings=True)
        entry = self.app.reports.audit_trail(self.staff.gm, "table", "T1", "table_status_changed")[-1]
        self.assertEqual(entry.after["acknowledged"], ["unpaid_check"])

    def test_waitlist_party_is_seated_from_its_entry(self):
        wid = self.app.floor.add_to_waitlist(self.staff.host, "Garcia", 3, "phone", contact="555-0100")
        self.app.floor.seat_party(self.staff.host, "T2", "dana", waitlist_id=wid)
        self.assertEqual(self.app.floor.waitlist(self.staff.host), [])
        handoff = self.app.floor.handoffs(self.staff.host, DAY)[0]
        self.assertEqual((handoff.party_name, handoff.channel.value), ("Garcia", "phone"))


class REQ07Handoff(RestaurantTestCase):
    def test_twenty_seated_parties_each_have_a_complete_handoff_record(self):
        for i in range(20):
            self.clock.advance(minutes=4)
            server = self.staff.sam if i % 2 else self.staff.dana
            self.serve_and_pay(f"T{i % 6 + 1}", server=server, party=f"Party {i}")
        handoffs = self.app.floor.handoffs(self.staff.gm, DAY)
        self.assertEqual(len(handoffs), 20)
        for i, h in enumerate(handoffs):
            self.assertEqual(h.party_name, f"Party {i}")
            self.assertEqual(h.receptionist, "Riley Host")
            self.assertEqual(h.server, "Sam Server" if i % 2 else "Dana Server")
            self.assertTrue(h.seated_at and h.table_id)


if __name__ == "__main__":
    unittest.main()
