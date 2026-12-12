from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver


class Profile(models.Model):
    """Extends the built-in User with the USER/PROVIDER role this assignment needs.

    A real system would likely fold this into a custom User model; a side table is
    enough here and keeps django.contrib.auth untouched.
    """

    ROLE_USER = "USER"
    ROLE_PROVIDER = "PROVIDER"
    ROLE_CHOICES = [(ROLE_USER, "User"), (ROLE_PROVIDER, "Provider")]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_USER)
    # Only meaningful for PROVIDER profiles: the rate they currently charge.
    per_minute_rate = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("50.00")
    )

    def __str__(self):
        return f"{self.user.username} ({self.role})"


class Wallet(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wallet"
    )
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        constraints = [
            models.CheckConstraint(
                check=models.Q(balance__gte=0), name="wallet_balance_non_negative"
            )
        ]

    def __str__(self):
        return f"Wallet({self.user.username}) = {self.balance}"


class RechargeTransaction(models.Model):
    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recharges"
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    # Idempotency key for the mock payment callback. Unique so two callbacks for
    # the same provider-side transaction can never both be processed as "new".
    reference = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Recharge({self.reference}, {self.status})"


class ConsultationSession(models.Model):
    STATUS_UNASSIGNED = "unassigned"
    STATUS_ASSIGNED = "assigned"
    STATUS_ACCEPTED = "accepted_by_provider"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_UNASSIGNED, "Unassigned"),
        (STATUS_ASSIGNED, "Assigned"),
        (STATUS_ACCEPTED, "Accepted by provider"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    # Forward-only transitions this state machine allows. Terminal states map to
    # an empty set. Enforced centrally in services.transition(), never ad hoc in
    # a view, so there is exactly one place that decides what is a legal move.
    ALLOWED_TRANSITIONS = {
        STATUS_UNASSIGNED: {STATUS_ASSIGNED, STATUS_CANCELLED},
        STATUS_ASSIGNED: {STATUS_ACCEPTED, STATUS_CANCELLED},
        STATUS_ACCEPTED: {STATUS_IN_PROGRESS, STATUS_CANCELLED},
        STATUS_IN_PROGRESS: {STATUS_COMPLETED},
        STATUS_COMPLETED: set(),
        STATUS_CANCELLED: set(),
    }

    ENDED_BY_USER = "user"
    ENDED_BY_PROVIDER = "provider"
    ENDED_BY_SYSTEM = "system"
    ENDED_BY_CHOICES = [
        (ENDED_BY_USER, "User"),
        (ENDED_BY_PROVIDER, "Provider"),
        (ENDED_BY_SYSTEM, "System"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sessions_as_user"
    )
    provider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sessions_as_provider",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default=STATUS_UNASSIGNED
    )

    # Set once, when the session transitions into in_progress, by copying the
    # provider's current rate. Never changed afterwards ("fixed once it starts").
    per_minute_cost = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    # Running billing state, updated only inside services.bill_session().
    billed_minutes = models.PositiveIntegerField(default=0)
    billed_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    ended_by = models.CharField(
        max_length=16, choices=ENDED_BY_CHOICES, null=True, blank=True
    )
    end_reason = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        constraints = [
            # A user can have at most one session actually in_progress at a time.
            # Partial unique index: only enforced among in_progress rows.
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(status="in_progress"),
                name="one_in_progress_session_per_user",
            )
        ]

    def __str__(self):
        return f"Session({self.pk}, {self.status})"


class SessionBillingRecord(models.Model):
    """One row per billed minute. The unique constraint is the hard backstop
    against double-charging a minute if two billing calls ever race."""

    session = models.ForeignKey(
        ConsultationSession, on_delete=models.CASCADE, related_name="billing_records"
    )
    minute_number = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "minute_number"], name="unique_minute_per_session"
            )
        ]

    def __str__(self):
        return f"Billing(session={self.session_id}, minute={self.minute_number})"


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile_and_wallet(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)
        Wallet.objects.get_or_create(user=instance)
