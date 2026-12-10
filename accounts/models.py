from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    """One account per person, logging in with email. Each account is either an author or a listener."""

    class Role(models.TextChoices):
        AUTHOR = "author", "Author"
        LISTENER = "listener", "Listener"

    username = None
    email = models.EmailField("email address", unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.LISTENER)
    display_name = models.CharField(max_length=80, blank=True)
    paypal_email = models.EmailField(
        "PayPal email",
        blank=True,
        help_text="Listeners only. Shown to an author once you submit proof for a book with a reward.",
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    def __str__(self):
        return self.display_name or self.email

    @property
    def has_placeholder_email(self):
        return self.email.endswith(".invalid")

    @property
    def is_author(self):
        return self.role == self.Role.AUTHOR

    @property
    def is_listener(self):
        return self.role == self.Role.LISTENER


class Author(User):
    """Admin view of author accounts."""

    class Meta:
        proxy = True


class Listener(User):
    """Admin view of listener accounts, with completed-listen counts."""

    class Meta:
        proxy = True
