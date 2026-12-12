from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from billing.models import ConsultationSession, Profile, SessionBillingRecord, Wallet
from .helpers import auth_header, make_user


def backdate(session_id, minutes):
    """Rewinds started_at so `minutes` full minutes appear to have elapsed,
    without the test actually sleeping."""
    ConsultationSession.objects.filter(pk=session_id).update(
        started_at=timezone.now() - timedelta(minutes=minutes, seconds=5)
    )


class BillingTests(APITestCase):
    def setUp(self):
        self.provider = make_user(
            "dr_jones", role=Profile.ROLE_PROVIDER, rate=Decimal("50.00")
        )

    def _start_session(self, user):
        resp = self.client.post(
            "/api/sessions/", {"provider_id": self.provider.id}, **auth_header(user)
        )
        session_id = resp.data["id"]
        self.client.post(f"/api/sessions/{session_id}/accept/", **auth_header(self.provider))
        start_resp = self.client.post(
            f"/api/sessions/{session_id}/start/", **auth_header(user)
        )
        return session_id, start_resp

    def test_insufficient_balance_blocks_session_start(self):
        """Required test scenario #1: a user with less than 5 minutes' worth of
        balance cannot start a session (rate=50 -> minimum is 250)."""
        user = make_user("under_funded", balance=Decimal("100.00"))
        session_id, start_resp = self._start_session(user)
        self.assertEqual(start_resp.status_code, status.HTTP_400_BAD_REQUEST)

        session = ConsultationSession.objects.get(pk=session_id)
        self.assertEqual(session.status, ConsultationSession.STATUS_ACCEPTED)

    def test_happy_path_billing_two_minutes_debits_wallet_correctly(self):
        """Required test scenario #2: recharge -> create -> accept -> start ->
        bill for 2 minutes -> end -> wallet debited correctly."""
        user = make_user("happy_path", balance=Decimal("0.00"))

        recharge_resp = self.client.post(
            "/api/wallet/recharge/", {"amount": "1000.00"}, **auth_header(user)
        )
        reference = recharge_resp.data["reference"]
        self.client.post(
            "/api/wallet/recharge/callback/", {"reference": reference, "status": "success"}
        )

        session_id, start_resp = self._start_session(user)
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)

        backdate(session_id, minutes=2)
        bill_resp = self.client.post(f"/api/sessions/{session_id}/bill/", **auth_header(user))
        self.assertEqual(bill_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_resp.data["billed_minutes"], 2)
        self.assertEqual(Decimal(bill_resp.data["billed_amount"]), Decimal("100.00"))

        end_resp = self.client.post(f"/api/sessions/{session_id}/end/", **auth_header(user))
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["status"], ConsultationSession.STATUS_COMPLETED)
        self.assertEqual(end_resp.data["billed_minutes"], 2)

        wallet = Wallet.objects.get(user=user)
        self.assertEqual(wallet.balance, Decimal("900.00"))

    def test_balance_runs_out_mid_session_ends_automatically(self):
        """Required test scenario #3: balance runs out during an active
        session. rate=50, balance=250 (exactly the 5-minute minimum) is enough
        to bill 5 minutes but not a 6th."""
        user = make_user("runs_out", balance=Decimal("250.00"))
        session_id, start_resp = self._start_session(user)
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)

        backdate(session_id, minutes=6)
        bill_resp = self.client.post(f"/api/sessions/{session_id}/bill/", **auth_header(user))
        self.assertEqual(bill_resp.status_code, status.HTTP_200_OK)

        session = ConsultationSession.objects.get(pk=session_id)
        self.assertEqual(session.status, ConsultationSession.STATUS_COMPLETED)
        self.assertEqual(session.ended_by, ConsultationSession.ENDED_BY_SYSTEM)
        self.assertEqual(session.end_reason, "Insufficient Balance")
        self.assertEqual(session.billed_minutes, 5)

        wallet = Wallet.objects.get(user=user)
        self.assertEqual(wallet.balance, Decimal("0.00"))
        self.assertGreaterEqual(wallet.balance, Decimal("0.00"))

    def test_duplicate_billing_does_not_double_charge(self):
        """Required test scenario #6: triggering billing twice for the same
        billable minute must not charge the user twice."""
        user = make_user("double_bill", balance=Decimal("1000.00"))
        session_id, _ = self._start_session(user)

        backdate(session_id, minutes=1)
        first = self.client.post(f"/api/sessions/{session_id}/bill/", **auth_header(user))
        second = self.client.post(f"/api/sessions/{session_id}/bill/", **auth_header(user))

        self.assertEqual(first.data["billed_minutes"], 1)
        self.assertEqual(second.data["billed_minutes"], 1)
        self.assertEqual(Decimal(second.data["billed_amount"]), Decimal("50.00"))

        wallet = Wallet.objects.get(user=user)
        self.assertEqual(wallet.balance, Decimal("950.00"))
        self.assertEqual(
            SessionBillingRecord.objects.filter(session_id=session_id).count(), 1
        )

    def test_billing_on_a_session_not_in_progress_is_400(self):
        user = make_user("not_started", balance=Decimal("1000.00"))
        resp = self.client.post(
            "/api/sessions/", {"provider_id": self.provider.id}, **auth_header(user)
        )
        session_id = resp.data["id"]
        bill_resp = self.client.post(f"/api/sessions/{session_id}/bill/", **auth_header(user))
        self.assertEqual(bill_resp.status_code, status.HTTP_400_BAD_REQUEST)
