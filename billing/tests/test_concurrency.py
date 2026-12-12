from decimal import Decimal

from django.db import IntegrityError
from django.test import TestCase

from billing.models import ConsultationSession, Profile
from billing import services
from .helpers import make_user


class ConcurrentStartTests(TestCase):
    """SQLite has no real row-level locking, so a genuine multi-threaded race
    is flaky here (it deadlocks on 'database is locked' rather than cleanly
    losing) and isn't a meaningful test of app logic on this backend. What
    *is* testable, and is the actual backstop services.start_session relies
    on: the one_in_progress_session_per_user DB constraint rejects a second
    in_progress row for the same user even if application-level checks are
    bypassed - which is exactly the window two concurrent requests could hit
    in production (e.g. on PostgreSQL)."""

    def test_db_constraint_rejects_second_in_progress_session_for_same_user(self):
        user = make_user("racer", balance=Decimal("1000.00"))
        provider = make_user(
            "racer_provider", role=Profile.ROLE_PROVIDER, rate=Decimal("10.00")
        )

        first = services.create_session(user, provider=provider)
        first = services.accept_session(first)
        first = services.start_session(first)
        self.assertEqual(first.status, ConsultationSession.STATUS_IN_PROGRESS)

        second = services.create_session(user, provider=provider)
        second.status = ConsultationSession.STATUS_IN_PROGRESS
        with self.assertRaises(IntegrityError):
            second.save()

    def test_concurrent_start_is_rejected_as_invalid_transition(self):
        """services.start_session translates that same DB conflict into the
        ordinary InvalidTransition -> HTTP 400 a client would see, rather than
        letting an IntegrityError bubble up as a 500."""
        user = make_user("racer2", balance=Decimal("1000.00"))
        provider = make_user(
            "racer2_provider", role=Profile.ROLE_PROVIDER, rate=Decimal("10.00")
        )

        first = services.create_session(user, provider=provider)
        first = services.accept_session(first)
        services.start_session(first)

        second = services.create_session(user, provider=provider)
        second = services.accept_session(second)

        # Simulate the race: force this session's in-process copy to believe
        # the "no other in_progress session" check passed (as it could, since
        # that check's select_for_update has nothing to lock until a row
        # exists) and go straight to the save the DB constraint must catch.
        second.status = ConsultationSession.STATUS_ACCEPTED
        with self.assertRaises(services.InvalidTransition):
            services.start_session(second)

        in_progress_count = ConsultationSession.objects.filter(
            user=user, status=ConsultationSession.STATUS_IN_PROGRESS
        ).count()
        self.assertEqual(in_progress_count, 1)
