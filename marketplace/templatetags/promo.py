from urllib.parse import parse_qs, urlparse

from django import template

register = template.Library()


def _is_link(value):
    return str(value).startswith(("https://", "http://"))


@register.filter
def promo_link(value):
    """The redeem URL if the promo code was stored as a link, else ''."""
    return value if _is_link(value) else ""


@register.filter
def promo_label(value):
    """Short form for display: the ?code= of a redeem link, or the code itself."""
    if _is_link(value):
        codes = parse_qs(urlparse(value).query).get("code")
        if codes:
            return codes[0]
    return value
