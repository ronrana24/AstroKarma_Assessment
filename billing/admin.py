from django.contrib import admin

from .models import (
    ConsultationSession,
    Profile,
    RechargeTransaction,
    SessionBillingRecord,
    Wallet,
)

admin.site.register(Profile)
admin.site.register(Wallet)
admin.site.register(RechargeTransaction)
admin.site.register(ConsultationSession)
admin.site.register(SessionBillingRecord)
