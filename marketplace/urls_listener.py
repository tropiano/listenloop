from django.urls import path

from . import views

urlpatterns = [
    path("", views.browse, name="browse"),
    path("books/<int:pk>/pickup/", views.pickup, name="pickup"),
    path("mine/", views.my_listens, name="my_listens"),
    path("mine/<int:pk>/", views.listener_listen, name="listener_listen"),
    path("mine/<int:pk>/confirm/", views.confirm_payment, name="confirm_payment"),
    path("mine/<int:pk>/cancel/", views.cancel_listen, name="cancel_listen"),
]
