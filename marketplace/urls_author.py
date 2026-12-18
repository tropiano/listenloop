from django.urls import path

from . import views

urlpatterns = [
    path("", views.author_dashboard, name="author_dashboard"),
    path("books/new/", views.book_create, name="author_book_new"),
    path("books/<int:pk>/", views.book_detail, name="author_book"),
    path("books/<int:pk>/edit/", views.book_edit, name="author_book_edit"),
    path("books/<int:pk>/delete/", views.book_delete, name="author_book_delete"),
    path("stats/", views.author_stats, name="author_stats"),
    path("codes/<int:pk>/delete/", views.code_delete, name="author_code_delete"),
    path("codes/<int:pk>/reward/", views.code_reward, name="author_code_reward"),
    path("spotify-lookup/", views.spotify_lookup, name="spotify_lookup"),
    path("listens/", views.author_listens, name="author_listens"),
    path("listens/<int:pk>/", views.author_listen, name="author_listen"),
]
