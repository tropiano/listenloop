from django.contrib import admin
from django.urls import include, path

from accounts import staff_views
from marketplace import views

urlpatterns = [
    path("", views.home, name="home"),
    path("admin/tools/import/", staff_views.import_sheet, name="staff_import"),
    path("admin/tools/invites/", staff_views.invite_links, name="staff_invites"),
    path("admin/tools/listeners/", staff_views.listener_stats, name="staff_listener_stats"),
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
    path("author/", include("marketplace.urls_author")),
    path("listen/", include("marketplace.urls_listener")),
    path("proofs/<int:pk>/", views.proof_image, name="proof_image"),
    path("proofs/<int:pk>/payment/", views.proof_image, {"kind": "payment"}, name="payment_proof_image"),
    path("proofs/<int:pk>/reply/", views.proof_image, {"kind": "reply"}, name="reply_image"),
]

admin.site.site_header = "ListenLoop admin"
admin.site.site_title = "ListenLoop admin"
