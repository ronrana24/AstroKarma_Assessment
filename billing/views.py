import uuid

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import ConsultationSession, Profile, RechargeTransaction
from .serializers import (
    AssignSessionSerializer,
    ConsultationSessionSerializer,
    RechargeCallbackSerializer,
    RechargeInitiateSerializer,
    RechargeTransactionSerializer,
    RegisterSerializer,
    SessionCreateSerializer,
    WalletSerializer,
)


class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {"user_id": user.id, "role": user.profile.role, "token": token.key},
            status=status.HTTP_201_CREATED,
        )


class WalletView(APIView):
    def get(self, request):
        wallet = services.get_or_create_wallet(request.user)
        return Response(WalletSerializer(wallet).data)


class RechargeInitiateView(APIView):
    def post(self, request):
        serializer = RechargeInitiateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reference = serializer.validated_data.get("reference") or uuid.uuid4().hex
        try:
            recharge = services.initiate_recharge(
                request.user, serializer.validated_data["amount"], reference
            )
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            RechargeTransactionSerializer(recharge).data, status=status.HTTP_201_CREATED
        )


class RechargeCallbackView(APIView):
    """Simulates the payment gateway's webhook. Not authenticated as a user on
    purpose - a real gateway calls back with its own signature, not our token."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RechargeCallbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            recharge = services.complete_recharge_callback(
                serializer.validated_data["reference"],
                success=serializer.validated_data["status"] == RechargeTransaction.STATUS_SUCCESS,
            )
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(RechargeTransactionSerializer(recharge).data)


def _session_or_404(pk):
    return get_object_or_404(ConsultationSession, pk=pk)


def _is_participant(user, session):
    return user.id in (session.user_id, session.provider_id)


class SessionListCreateView(APIView):
    def get(self, request):
        sessions = ConsultationSession.objects.filter(user=request.user) | (
            ConsultationSession.objects.filter(provider=request.user)
        )
        sessions = sessions.order_by("-created_at")
        return Response(ConsultationSessionSerializer(sessions, many=True).data)

    def post(self, request):
        serializer = SessionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session = services.create_session(
            request.user, provider=serializer.validated_data["provider_id"]
        )
        return Response(
            ConsultationSessionSerializer(session).data, status=status.HTTP_201_CREATED
        )


class SessionDetailView(APIView):
    def get(self, request, pk):
        session = _session_or_404(pk)
        if not _is_participant(request.user, session):
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(ConsultationSessionSerializer(session).data)


class SessionAssignView(APIView):
    def post(self, request, pk):
        session = _session_or_404(pk)
        if request.user.id != session.user_id:
            return Response(
                {"detail": "Only the session's user can assign a provider"},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = AssignSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            session = services.assign_session(session, serializer.validated_data["provider_id"])
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ConsultationSessionSerializer(session).data)


class SessionAcceptView(APIView):
    def post(self, request, pk):
        session = _session_or_404(pk)
        if request.user.id != session.provider_id:
            return Response(
                {"detail": "Only the assigned provider can accept this session"},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            session = services.accept_session(session)
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ConsultationSessionSerializer(session).data)


class SessionStartView(APIView):
    def post(self, request, pk):
        session = _session_or_404(pk)
        if request.user.id != session.user_id:
            return Response(
                {"detail": "Only the session's user can start it"},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            session = services.start_session(session)
        except services.InsufficientBalance as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ConsultationSessionSerializer(session).data)


class SessionBillView(APIView):
    def post(self, request, pk):
        session = _session_or_404(pk)
        if not _is_participant(request.user, session):
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            session = services.bill_session(session)
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ConsultationSessionSerializer(session).data)


class SessionEndView(APIView):
    def post(self, request, pk):
        session = _session_or_404(pk)
        if request.user.id == session.user_id:
            ended_by = ConsultationSession.ENDED_BY_USER
        elif request.user.id == session.provider_id:
            ended_by = ConsultationSession.ENDED_BY_PROVIDER
        else:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            session = services.end_session(session, ended_by=ended_by)
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ConsultationSessionSerializer(session).data)
