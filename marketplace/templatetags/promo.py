from urllib.parse import parse_qs, quote, urlparse

from django import template

register = template.Library()


def _is_link(value):
    return str(value).startswith(("https://", "http://"))


REDEEM_URL = "https://authors-direct.com/spotify/?code="


@register.filter
def promo_link(value):
    """The redeem URL: the code itself if it was stored as a link, else the Authors Direct page for it."""
    if not value:
        return ""
    return value if _is_link(value) else REDEEM_URL + quote(str(value).strip(), safe="")


@register.filter
def promo_label(value):
    """Short form for display: the ?code= of a redeem link, or the code itself."""
    if _is_link(value):
        codes = parse_qs(urlparse(value).query).get("code")
        if codes:
            return codes[0]
    return value
