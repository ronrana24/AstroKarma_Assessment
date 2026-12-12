from decimal import Decimal

from django.contrib.auth.models import User
from rest_framework.authtoken.models import Token

from billing.models import ConsultationSession, Profile, Wallet


def make_user(username, role=Profile.ROLE_USER, rate=Decimal("50.00"), balance=Decimal("0.00")):
    user = User.objects.create_user(username=username, password="pass1234")
    user.profile.role = role
    user.profile.per_minute_rate = rate
    user.profile.save()
    wallet = user.wallet
    wallet.balance = balance
    wallet.save()
    return user


def token_for(user):
    token, _ = Token.objects.get_or_create(user=user)
    return token.key


def auth_header(user):
    return {"HTTP_AUTHORIZATION": f"Token {token_for(user)}"}
