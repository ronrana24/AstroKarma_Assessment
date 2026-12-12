from decimal import Decimal

from rest_framework import status
from rest_framework.test import APITestCase

from billing.models import RechargeTransaction, Wallet
from .helpers import auth_header, make_user


class RechargeTests(APITestCase):
    def setUp(self):
        self.user = make_user("alice")

    def test_recharge_initiate_and_callback_credits_wallet(self):
        resp = self.client.post(
            "/api/wallet/recharge/", {"amount": "500.00"}, **auth_header(self.user)
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        reference = resp.data["reference"]
        self.assertEqual(resp.data["status"], RechargeTransaction.STATUS_PENDING)

        callback = self.client.post(
            "/api/wallet/recharge/callback/", {"reference": reference, "status": "success"}
        )
        self.assertEqual(callback.status_code, status.HTTP_200_OK)
        self.assertEqual(callback.data["status"], RechargeTransaction.STATUS_SUCCESS)

        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("500.00"))

    def test_duplicate_recharge_callback_credits_wallet_only_once(self):
        """Required test scenario #5: duplicate recharge callback."""
        resp = self.client.post(
            "/api/wallet/recharge/", {"amount": "200.00"}, **auth_header(self.user)
        )
        reference = resp.data["reference"]

        for _ in range(3):
            callback = self.client.post(
                "/api/wallet/recharge/callback/", {"reference": reference, "status": "success"}
            )
            self.assertEqual(callback.status_code, status.HTTP_200_OK)

        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("200.00"))

    def test_failed_callback_does_not_credit_wallet(self):
        resp = self.client.post(
            "/api/wallet/recharge/", {"amount": "100.00"}, **auth_header(self.user)
        )
        reference = resp.data["reference"]

        self.client.post(
            "/api/wallet/recharge/callback/", {"reference": reference, "status": "failed"}
        )
        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("0.00"))

    def test_callback_for_unknown_reference_is_400(self):
        resp = self.client.post(
            "/api/wallet/recharge/callback/", {"reference": "does-not-exist", "status": "success"}
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_wallet_view_returns_balance(self):
        resp = self.client.get("/api/wallet/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(resp.data["balance"]), Decimal("0.00"))
