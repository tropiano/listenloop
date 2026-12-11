from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def sort_link(key, label, current):
    """Column header link: first click sorts descending, second ascending."""
    desc = f"-{key}"
    target = key if current == desc else desc
    arrow = " ↓" if current == desc else (" ↑" if current == key else "")
    return format_html('<a href="?sort={}">{}{}</a>', target, label, arrow)
