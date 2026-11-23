"""
Patient Portal & LINE OA URL Configuration.
"""

from django.urls import path
from . import views
from . import views_onboarding
from . import views_assistant
from patients.views_portal import (
    portal_login_view,
    portal_logout_view,
    portal_dashboard_view,
    portal_report_detail_view,
    portal_create_line_token_view
)
from patients.views_line import (
    line_webhook_view,
    line_account_binding_callback_view
)
from patients.views_liff import (
    liff_binding_page_view,
    liff_request_otp_api,
    liff_verify_otp_api,
    liff_request_staff_assisted_api,
    liff_register_api,
)

app_name = 'portal_patient'

urlpatterns = [
    # Patient Onboarding Flow (Phase 2 & Master Blueprint)
    path('onboarding/', views_onboarding.onboarding_wizard_view, name='onboarding'),
    path('api/onboarding/lookup/', views_onboarding.onboarding_lookup_api, name='onboarding_lookup_api'),
    path('api/onboarding/claim/', views_onboarding.onboarding_claim_account_api, name='onboarding_claim_account_api'),
    path('api/onboarding/new-patient/', views_onboarding.onboarding_new_patient_api, name='onboarding_new_patient_api'),

    # Primary Patient Dashboard
    path('', views.patient_dashboard, name='dashboard'),
    path('dashboard/', views.patient_dashboard, name='dashboard'),


    # Patient Experience & AI Intake Routes (Prevent 404s)
    path('ai-intake/', views.patient_ai_intake, name='patient_ai_intake'),
    # ผู้ช่วย AI แบบแชท (ตอบจากฐานความรู้ของ TSPI)
    path('assistant/', views_assistant.assistant_page_view, name='assistant'),
    path('api/assistant/threads/', views_assistant.assistant_threads_api, name='assistant_threads_api'),
    path('api/assistant/threads/new/', views_assistant.assistant_new_thread_api, name='assistant_new_thread_api'),
    path('api/assistant/threads/<int:thread_id>/', views_assistant.assistant_thread_messages_api, name='assistant_thread_api'),
    path('api/assistant/threads/<int:thread_id>/send/', views_assistant.assistant_send_api, name='assistant_send_api'),
    path('api/assistant/threads/<int:thread_id>/rename/', views_assistant.assistant_rename_api, name='assistant_rename_api'),
    path('api/assistant/threads/<int:thread_id>/delete/', views_assistant.assistant_delete_api, name='assistant_delete_api'),
    path('api/assistant/threads/<int:thread_id>/submit/', views_assistant.assistant_submit_api, name='assistant_submit_api'),
    path('api/assistant/threads/<int:thread_id>/care/', views_assistant.assistant_care_api, name='assistant_care_api'),
    path('api/assistant/media/<int:message_id>/<str:media_id>/', views_assistant.assistant_media_view, name='assistant_media'),
    path('api/ai-intake/chat/', views.patient_ai_intake_chat_api, name='ai_intake_chat_api'),
    path('api/ai-intake/fallback/', views.patient_ai_intake_fallback_api, name='ai_intake_fallback_api'),
    path('checkin/', views.patient_checkin, name='patient_checkin'),

    path('checkin/<str:session_id>/', views.patient_checkin, name='patient_checkin_session'),
    path('axes-result/', views.patient_axes_result, name='patient_axes_result'),
    path('digital-twin/', views.patient_digital_twin, name='patient_digital_twin'),
    path('history/', views.patient_history, name='patient_history'),
    path('download/', views.patient_download, name='patient_download'),
    path('rewards/', views.patient_rewards, name='patient_rewards'),
    path('settings/', views.patient_settings, name='patient_settings'),
    path('consent/', views.patient_consent, name='patient_consent'),

    # Mobile-First Wellness Portal Views
    path('portal/', portal_dashboard_view, name='portal_dashboard'),
    path('login/', portal_login_view, name='portal_login'),
    path('logout/', portal_logout_view, name='portal_logout'),

    # Clinical Reports & Appointments
    path('reports/<int:pk>/', portal_report_detail_view, name='portal_report_detail'),
    path('appointments/', views.patient_appointments, name='portal_appointments'),

    # LINE Integration & Webhook (Pillars 8, 14)
    path('webhook/', line_webhook_view, name='line_webhook'),
    path('line/webhook/', line_webhook_view, name='line_webhook_alias'),
    path('line/bind/', portal_create_line_token_view, name='portal_line_binding'),
    path('line/confirm/', line_account_binding_callback_view, name='line_binding_confirm'),

    # Level 2 LIFF 2-Step Identity & Caregiver Hub (Pillars 1, 14)
    path('line/liff/', liff_binding_page_view, name='liff_binding_page'),
    path('line/liff/request-otp/', liff_request_otp_api, name='liff_request_otp_api'),
    path('line/liff/verify-otp/', liff_verify_otp_api, name='liff_verify_otp_api'),
    path('line/liff/request-staff-assisted/', liff_request_staff_assisted_api, name='liff_request_staff_assisted_api'),
    path('line/liff/register/', liff_register_api, name='liff_register_api'),
]
