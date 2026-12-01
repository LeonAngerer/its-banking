from django.test import SimpleTestCase
from django.contrib.auth.hashers import check_password

from businessPartner.models import BankCard


class BankCardModelTests(SimpleTestCase):
    def test_pin_is_hashed_and_can_be_verified(self):
        card = BankCard()
        card.set_pin("0246")
        self.assertNotEqual(card.pin_hash, "0246")
        self.assertTrue(check_password("0246", card.pin_hash))
        self.assertTrue(card.check_pin("0246"))
        self.assertFalse(card.check_pin("1111"))

    def test_pin_must_be_four_digits(self):
        for invalid_pin in ("123", "12345", "12a4", ""):
            with self.subTest(pin=invalid_pin), self.assertRaises(ValueError):
                BankCard().set_pin(invalid_pin)

    def test_customer_cannot_unlock_card_by_changing_pin(self):
        card = BankCard(is_locked=True, failed_pin_attempts=3)
        with self.assertRaises(ValueError):
            card.set_pin("0246")
        card.reset_lock()
        card.set_pin("0246")
        self.assertFalse(card.is_locked)
        self.assertEqual(card.failed_pin_attempts, 0)
