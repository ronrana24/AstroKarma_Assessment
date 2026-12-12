from decimal import Decimal

from rest_framework import status
from rest_framework.test import APITestCase

from billing.models import ConsultationSession, Profile
from .helpers import auth_header, make_user


class SessionStateMachineTests(APITestCase):
    def setUp(self):
        self.user = make_user("bob", balance=Decimal("1000.00"))
        self.provider = make_user(
            "dr_smith", role=Profile.ROLE_PROVIDER, rate=Decimal("50.00")
        )

    def _create_and_assign(self):
        resp = self.client.post("/api/sessions/", {}, **auth_header(self.user))
        session_id = resp.data["id"]
        self.client.post(
            f"/api/sessions/{session_id}/assign/",
            {"provider_id": self.provider.id},
            **auth_header(self.user),
        )
        return session_id

    def test_full_happy_path_transitions(self):
        session_id = self._create_and_assign()

        session = ConsultationSession.objects.get(pk=session_id)
        self.assertEqual(session.status, ConsultationSession.STATUS_ASSIGNED)

        resp = self.client.post(
            f"/api/sessions/{session_id}/accept/", **auth_header(self.provider)
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], ConsultationSession.STATUS_ACCEPTED)

        resp = self.client.post(f"/api/sessions/{session_id}/start/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], ConsultationSession.STATUS_IN_PROGRESS)
        self.assertEqual(Decimal(resp.data["per_minute_cost"]), Decimal("50.00"))

        resp = self.client.post(f"/api/sessions/{session_id}/end/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], ConsultationSession.STATUS_COMPLETED)
        self.assertEqual(resp.data["ended_by"], ConsultationSession.ENDED_BY_USER)

    def test_create_with_provider_skips_straight_to_assigned(self):
        resp = self.client.post(
            "/api/sessions/", {"provider_id": self.provider.id}, **auth_header(self.user)
        )
        self.assertEqual(resp.data["status"], ConsultationSession.STATUS_ASSIGNED)

    def test_invalid_transition_end_before_start_returns_400(self):
        """Required test scenario #4: invalid state transition."""
        session_id = self._create_and_assign()
        resp = self.client.post(f"/api/sessions/{session_id}/end/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("detail", resp.data)

    def test_invalid_transition_start_before_accept_returns_400(self):
        session_id = self._create_and_assign()
        resp = self.client.post(f"/api/sessions/{session_id}/start/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_transition_accept_twice_returns_400(self):
        session_id = self._create_and_assign()
        self.client.post(f"/api/sessions/{session_id}/accept/", **auth_header(self.provider))
        resp = self.client.post(
            f"/api/sessions/{session_id}/accept/", **auth_header(self.provider)
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_only_assigned_provider_can_accept(self):
        session_id = self._create_and_assign()
        other_provider = make_user(
            "dr_other", role=Profile.ROLE_PROVIDER, rate=Decimal("30.00")
        )
        resp = self.client.post(
            f"/api/sessions/{session_id}/accept/", **auth_header(other_provider)
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_user_cannot_have_two_sessions_in_progress(self):
        session_id_1 = self._create_and_assign()
        self.client.post(f"/api/sessions/{session_id_1}/accept/", **auth_header(self.provider))
        self.client.post(f"/api/sessions/{session_id_1}/start/", **auth_header(self.user))

        resp = self.client.post(
            "/api/sessions/", {"provider_id": self.provider.id}, **auth_header(self.user)
        )
        session_id_2 = resp.data["id"]
        self.client.post(f"/api/sessions/{session_id_2}/accept/", **auth_header(self.provider))
        resp = self.client.post(f"/api/sessions/{session_id_2}/start/", **auth_header(self.user))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
