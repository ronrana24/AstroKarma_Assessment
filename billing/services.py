"""Business logic for wallets, recharges, and the session state machine/billing.

Kept out of views.py on purpose: views only translate HTTP <-> these calls, so
the rules here (minimum balance, idempotency, one-minute-at-a-time billing) are
testable without touching DRF at all.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (
    ConsultationSession,
    RechargeTransaction,
    SessionBillingRecord,
    Wallet,
)

MIN_BALANCE_MINUTES = 5


class InvalidTransition(Exception):
    """Raised for any illegal state move or rule violation. Views turn this into
    HTTP 400 with the message as the error detail."""


class InsufficientBalance(Exception):
    """A session cannot start because the wallet does not cover the minimum."""


def get_or_create_wallet(user):
    wallet, _ = Wallet.objects.get_or_create(user=user)
    return wallet


# ---------------------------------------------------------------------------
# Recharge
# ---------------------------------------------------------------------------


def initiate_recharge(user, amount, reference):
    if amount <= 0:
        raise InvalidTransition("Recharge amount must be positive")
    recharge, created = RechargeTransaction.objects.get_or_create(
        reference=reference,
        defaults={"user": user, "amount": amount, "status": RechargeTransaction.STATUS_PENDING},
    )
    if not created and recharge.user_id != user.id:
        raise InvalidTransition("Reference already used by another user")
    return recharge


def complete_recharge_callback(reference, success=True):
    """Mock payment-gateway webhook. Idempotent: replaying the same successful
    callback credits the wallet exactly once, because only the first call finds
    the transaction still 'pending' and flips it to 'success' inside the lock;
    every replay after that sees 'success' already and is a no-op."""
    with transaction.atomic():
        try:
            recharge = RechargeTransaction.objects.select_for_update().get(reference=reference)
        except RechargeTransaction.DoesNotExist:
            raise InvalidTransition(f"No recharge transaction with reference '{reference}'")

        if recharge.status != RechargeTransaction.STATUS_PENDING:
            # Already processed (success or failed) - replay is a no-op.
            return recharge

        if not success:
            recharge.status = RechargeTransaction.STATUS_FAILED
            recharge.save(update_fields=["status", "updated_at"])
            return recharge

        wallet = Wallet.objects.select_for_update().get(user=recharge.user)
        wallet.balance += recharge.amount
        wallet.save(update_fields=["balance"])

        recharge.status = RechargeTransaction.STATUS_SUCCESS
        recharge.save(update_fields=["status", "updated_at"])
        return recharge


# ---------------------------------------------------------------------------
# Session state machine
# ---------------------------------------------------------------------------


def _assert_transition(session, target):
    allowed = ConsultationSession.ALLOWED_TRANSITIONS.get(session.status, set())
    if target not in allowed:
        raise InvalidTransition(
            f"Cannot move session from '{session.status}' to '{target}'"
        )


def create_session(user, provider=None):
    session = ConsultationSession.objects.create(user=user, provider=provider)
    if provider is not None:
        # Creating with a provider already named is "assign" done in one step.
        session.status = ConsultationSession.STATUS_ASSIGNED
        session.save(update_fields=["status"])
    return session


def assign_session(session, provider):
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        _assert_transition(session, ConsultationSession.STATUS_ASSIGNED)
        session.provider = provider
        session.status = ConsultationSession.STATUS_ASSIGNED
        session.save(update_fields=["provider", "status"])
    return session


def accept_session(session):
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        _assert_transition(session, ConsultationSession.STATUS_ACCEPTED)
        session.status = ConsultationSession.STATUS_ACCEPTED
        session.save(update_fields=["status"])
    return session


def start_session(session):
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        _assert_transition(session, ConsultationSession.STATUS_IN_PROGRESS)

        if (
            ConsultationSession.objects.select_for_update()
            .filter(user=session.user, status=ConsultationSession.STATUS_IN_PROGRESS)
            .exclude(pk=session.pk)
            .exists()
        ):
            raise InvalidTransition("User already has a session in progress")

        rate = session.provider.profile.per_minute_rate
        wallet = Wallet.objects.select_for_update().get(user=session.user)
        minimum_required = rate * MIN_BALANCE_MINUTES
        if wallet.balance < minimum_required:
            raise InsufficientBalance(
                f"Wallet balance {wallet.balance} is below the minimum "
                f"{minimum_required} required to start (rate {rate} x "
                f"{MIN_BALANCE_MINUTES} minutes)"
            )

        session.per_minute_cost = rate
        session.status = ConsultationSession.STATUS_IN_PROGRESS
        session.started_at = timezone.now()
        try:
            with transaction.atomic():
                session.save(update_fields=["per_minute_cost", "status", "started_at"])
        except IntegrityError:
            # Backstop for the one_in_progress_session_per_user constraint: two
            # concurrent start() calls for the same user's two sessions could
            # both pass the exists() check above before either commits: the
            # select_for_update rows they each checked are "no in_progress rows
            # yet", so there is nothing to lock against. The DB constraint is
            # what actually decides the race; this turns its IntegrityError
            # into the same 400 a normal double-start would get.
            raise InvalidTransition("User already has a session in progress")
    return session


def cancel_session(session):
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        _assert_transition(session, ConsultationSession.STATUS_CANCELLED)
        session.status = ConsultationSession.STATUS_CANCELLED
        session.ended_at = timezone.now()
        session.save(update_fields=["status", "ended_at"])
    return session


def _charge_elapsed_minutes_locked(session, wallet, as_of):
    """Must run inside a transaction with `session` and `wallet` already
    select_for_update()'d. Bills every full minute elapsed that has not yet
    been billed, one at a time, stopping (and auto-completing the session) the
    moment the wallet can't cover the next one. Returns the (possibly now
    completed) session."""
    elapsed_minutes = int((as_of - session.started_at).total_seconds() // 60)
    next_minute = session.billed_minutes + 1

    while next_minute <= elapsed_minutes:
        if wallet.balance < session.per_minute_cost:
            # Persist whatever minutes were already charged in this same loop
            # before giving up on the next one - otherwise those deductions
            # exist only in memory and are lost when we return early.
            wallet.save(update_fields=["balance"])
            session.status = ConsultationSession.STATUS_COMPLETED
            session.ended_by = ConsultationSession.ENDED_BY_SYSTEM
            session.end_reason = "Insufficient Balance"
            session.ended_at = as_of
            session.save(
                update_fields=[
                    "billed_minutes",
                    "billed_amount",
                    "status",
                    "ended_by",
                    "end_reason",
                    "ended_at",
                ]
            )
            return session

        # get_or_create (not a plain create) makes this safe even if a retried
        # request ever reached this point twice for the same minute.
        _, created = SessionBillingRecord.objects.get_or_create(
            session=session,
            minute_number=next_minute,
            defaults={"amount": session.per_minute_cost},
        )
        if created:
            wallet.balance -= session.per_minute_cost
            session.billed_amount += session.per_minute_cost
        session.billed_minutes = next_minute
        next_minute += 1

    wallet.save(update_fields=["balance"])
    session.save(update_fields=["billed_minutes", "billed_amount"])
    return session


def bill_session(session, as_of=None):
    """Public billing operation: 'triggered periodically during an active
    session'. Safe to call any number of times - minutes already billed are
    never re-charged, and calling it with no new elapsed minute is a no-op."""
    as_of = as_of or timezone.now()
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        if session.status != ConsultationSession.STATUS_IN_PROGRESS:
            raise InvalidTransition("Session is not in progress")
        wallet = Wallet.objects.select_for_update().get(user=session.user)
        return _charge_elapsed_minutes_locked(session, wallet, as_of)


def end_session(session, ended_by, as_of=None):
    """User or provider ends the session. Runs one last billing pass first (for
    any full minute that elapsed but was never explicitly billed) and only then
    marks it completed - unless that final billing pass itself discovers the
    balance ran out, in which case the system has already ended it and this
    call simply reports that outcome."""
    assert ended_by in (ConsultationSession.ENDED_BY_USER, ConsultationSession.ENDED_BY_PROVIDER)
    as_of = as_of or timezone.now()
    with transaction.atomic():
        session = ConsultationSession.objects.select_for_update().get(pk=session.pk)
        if session.status != ConsultationSession.STATUS_IN_PROGRESS:
            raise InvalidTransition("Session is not in progress")

        wallet = Wallet.objects.select_for_update().get(user=session.user)
        session = _charge_elapsed_minutes_locked(session, wallet, as_of)

        if session.status == ConsultationSession.STATUS_IN_PROGRESS:
            session.status = ConsultationSession.STATUS_COMPLETED
            session.ended_by = ended_by
            session.ended_at = as_of
            session.save(update_fields=["status", "ended_by", "ended_at"])
    return session
