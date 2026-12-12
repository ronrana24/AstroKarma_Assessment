from decimal import Decimal

from django.contrib.auth.models import User
from rest_framework import serializers

from .models import ConsultationSession, Profile, RechargeTransaction, Wallet


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True)
    role = serializers.ChoiceField(choices=Profile.ROLE_CHOICES, default=Profile.ROLE_USER)
    per_minute_rate = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, default=None
    )

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data["username"], password=validated_data["password"]
        )
        profile = user.profile
        profile.role = validated_data["role"]
        if validated_data.get("per_minute_rate") is not None:
            profile.per_minute_rate = validated_data["per_minute_rate"]
        profile.save()
        return user


class WalletSerializer(serializers.ModelSerializer):
    class Meta:
        model = Wallet
        fields = ["balance"]
        read_only_fields = fields


class RechargeInitiateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    reference = serializers.CharField(required=False)

    def validate_reference(self, value):
        return value or None


class RechargeTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = RechargeTransaction
        fields = ["id", "amount", "reference", "status", "created_at", "updated_at"]
        read_only_fields = fields


class RechargeCallbackSerializer(serializers.Serializer):
    reference = serializers.CharField()
    status = serializers.ChoiceField(
        choices=[RechargeTransaction.STATUS_SUCCESS, RechargeTransaction.STATUS_FAILED]
    )


class ConsultationSessionSerializer(serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")
    provider = serializers.ReadOnlyField(source="provider.username")

    class Meta:
        model = ConsultationSession
        fields = [
            "id",
            "user",
            "provider",
            "status",
            "per_minute_cost",
            "created_at",
            "started_at",
            "ended_at",
            "billed_minutes",
            "billed_amount",
            "ended_by",
            "end_reason",
        ]
        read_only_fields = fields


class SessionCreateSerializer(serializers.Serializer):
    provider_id = serializers.IntegerField(required=False, default=None)

    def validate_provider_id(self, value):
        if value is None:
            return None
        try:
            provider = User.objects.get(pk=value, profile__role=Profile.ROLE_PROVIDER)
        except User.DoesNotExist:
            raise serializers.ValidationError("No such provider")
        return provider


class AssignSessionSerializer(serializers.Serializer):
    provider_id = serializers.IntegerField()

    def validate_provider_id(self, value):
        try:
            return User.objects.get(pk=value, profile__role=Profile.ROLE_PROVIDER)
        except User.DoesNotExist:
            raise serializers.ValidationError("No such provider")
