from django import template
from django.conf import settings
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def home_image(filename):
    if not settings.SUPABASE_URL:
        return static(f"images/home/{filename}")

    bucket = settings.SUPABASE_ASSETS_BUCKET
    return f"{settings.SUPABASE_URL}/storage/v1/object/public/{bucket}/home/{filename}"


@register.simple_tag
def home_photo_sources(name, small_width, large_width):
    small = f"{name}-{small_width}.webp"
    large = f"{name}-{large_width}.webp"
    src = home_image(small)
    srcset = f"{src} {small_width}w, {home_image(large)} {large_width}w"
    local_src = static(f"images/home/{small}")
    local_large_src = static(f"images/home/{large}")
    local_srcset = f"{local_src} {small_width}w, {local_large_src} {large_width}w"
    return format_html(
        'src="{}" srcset="{}" data-fallback-src="{}" data-fallback-srcset="{}"',
        src, srcset, local_src, local_srcset,
    )
