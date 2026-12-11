from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, size=""):
    cls = f"icon icon-{size}" if size else "icon"
    return format_html('<svg class="{}" aria-hidden="true"><use href="#i-{}"></use></svg>', cls, name)


@register.filter
def startswith(value, prefix):
    return str(value).startswith(prefix)
