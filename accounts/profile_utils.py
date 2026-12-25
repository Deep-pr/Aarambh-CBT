from PIL import Image, UnidentifiedImageError
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.http import JsonResponse
from .models import User

MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB
ALLOWED_IMAGE_FORMATS = {'PNG', 'JPEG', 'WEBP', 'GIF'}


def validate_and_apply_avatar(user: User, uploaded_avatar, *, remove_avatar: bool = False) -> list[str]:
    """
    Validate an uploaded profile photo (size <= 2 MB and genuine Pillow-verified image)
    or remove the existing avatar. Mutates `user.avatar` without calling `user.save()`.
    """
    errors: list[str] = []

    if remove_avatar and user.avatar:
        user.avatar.delete(save=False)
        user.avatar = None

    if uploaded_avatar:
        if uploaded_avatar.size > MAX_AVATAR_BYTES:
            errors.append('Profile photo must be 2 MB or smaller.')
            return errors

        try:
            uploaded_avatar.seek(0)
            with Image.open(uploaded_avatar) as img:
                img_format = (img.format or '').upper()
                img.verify()
            uploaded_avatar.seek(0)
        except (UnidentifiedImageError, OSError, ValueError):
            errors.append('Uploaded file is not a valid PNG, JPG, WEBP, or GIF image.')
            return errors

        if img_format not in ALLOWED_IMAGE_FORMATS:
            errors.append('Unsupported image format. Please upload PNG, JPG, WEBP, or GIF.')
            return errors

        if user.avatar:
            user.avatar.delete(save=False)
        user.avatar = uploaded_avatar

    return errors


def save_user_avatar_only(user: User, uploaded_avatar=None, *, remove_avatar: bool = False) -> tuple[bool, list[str]]:
    """Validate and immediately persist an avatar upload or removal for `user`."""
    errors = validate_and_apply_avatar(user, uploaded_avatar, remove_avatar=remove_avatar)
    if errors:
        return False, errors
    user.save(update_fields=['avatar', 'updated_at'])
    return True, []


def handle_avatar_upload_json(request) -> JsonResponse:
    """Shared JSON endpoint handler for instant profile photo upload or removal."""
    remove_avatar = request.POST.get('remove_avatar') == '1'
    uploaded_avatar = request.FILES.get('avatar')

    if not remove_avatar and not uploaded_avatar:
        return JsonResponse({'ok': False, 'errors': ['Please select an image file to upload.']}, status=400)

    ok, errors = save_user_avatar_only(
        request.user,
        uploaded_avatar=uploaded_avatar,
        remove_avatar=remove_avatar,
    )
    if not ok:
        return JsonResponse({'ok': False, 'errors': errors}, status=400)

    return JsonResponse({
        'ok': True,
        'avatar_url': request.user.avatar.url if request.user.avatar else '',
        'initials': request.user.initials,
        'message': 'Profile photo removed.' if remove_avatar and not uploaded_avatar else 'Profile photo uploaded successfully.',
    })


def apply_common_user_profile_update(user: User, post_data, files_data) -> list[str]:
    """
    Validate and save common identity, bio, and avatar fields for either a Student
    or Administrator account. Returns a list of validation error strings (empty on success).
    """
    first_name = post_data.get('first_name', '').strip()
    last_name = post_data.get('last_name', '').strip()
    phone = post_data.get('phone', '').strip()[:20]
    bio = post_data.get('bio', '').strip()[:240]
    avatar_theme = post_data.get('avatar_theme', user.avatar_theme).strip()

    if first_name:
        user.first_name = first_name[:150]
    if last_name:
        user.last_name = last_name[:150]
    user.phone = phone
    user.bio = bio

    if avatar_theme in dict(User.AvatarTheme.choices):
        user.avatar_theme = avatar_theme

    remove_avatar = post_data.get('remove_avatar') == '1'
    uploaded_avatar = files_data.get('avatar') if files_data else None
    errors = validate_and_apply_avatar(user, uploaded_avatar, remove_avatar=remove_avatar)

    if not errors:
        user.save()
    return errors


def process_password_change(request) -> tuple[bool, PasswordChangeForm]:
    """Validate and apply an in-session password change without logging the user out."""
    form = PasswordChangeForm(request.user, request.POST)
    if form.is_valid():
        updated_user = form.save()
        update_session_auth_hash(request, updated_user)
        return True, PasswordChangeForm(updated_user)
    return False, form


def compute_completeness(checks: list[tuple[str, bool]]) -> dict:
    """Compute profile completeness percentage and missing field labels from (label, filled) pairs."""
    total = len(checks) or 1
    filled = sum(1 for _, ok in checks if ok)
    pct = round((filled / total) * 100)
    missing = [label for label, ok in checks if not ok]
    return {'percent': pct, 'filled': filled, 'total': total, 'missing': missing}
