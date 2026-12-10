from django.urls import path

from . import views

urlpatterns = [
    path("", views.author_dashboard, name="author_dashboard"),
    path("books/new/", views.book_create, name="author_book_new"),
    path("books/<int:pk>/", views.book_detail, name="author_book"),
    path("books/<int:pk>/edit/", views.book_edit, name="author_book_edit"),
    path("codes/<int:pk>/delete/", views.code_delete, name="author_code_delete"),
    path("spotify-lookup/", views.spotify_lookup, name="spotify_lookup"),
    path("listens/", views.author_listens, name="author_listens"),
    path("listens/<int:pk>/", views.author_listen, name="author_listen"),
]
