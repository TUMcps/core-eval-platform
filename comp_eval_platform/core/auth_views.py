"""Session-based auth + competition info for the frontend shell.

Session cookies + CSRF (not JWT), matching the VNN frontend's axios client. The
first account created becomes an enabled admin; later ones are disabled until an
admin enables them, unless the ``auto_enable_users`` setting enables them on signup.
"""
from dataclasses import asdict

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import Role, User
from .password_links import user_from_link

#: Shortest password accepted when a user chooses a new one from a reset link.
MIN_PASSWORD_LENGTH = 8


def _user_data(u):
    from .models import RuntimeSettings

    return {
        "id": str(u.id), "email": u.email, "name": u.name, "role": u.role, "enabled": u.enabled,
        "is_admin": u.is_admin, "is_organizer": u.is_organizer,
        "aws_eni": u.aws_eni or "", "aws_mac": u.aws_mac or "",
        # Include per-user remote Docker worker settings in the frontend session data
        "worker_service_url": u.worker_service_url or "", "worker_service_port": u.worker_service_port,
        "execution_backend": RuntimeSettings.get().execution_backend,
    }


@api_view(["POST"])
@permission_classes([AllowAny])
def signup(request):
    email = (request.data.get("email") or "").strip()
    name = (request.data.get("name") or "").strip()
    password = request.data.get("password") or ""
    if not email or not password:
        return Response({"detail": "email and password are required"}, status=400)
    if User.objects.filter(email=email).exists():
        return Response({"detail": "an account with this email already exists"}, status=400)
    from .models import RuntimeSettings

    first = not User.objects.exists()
    user = User.objects.create_user(
        email=email, password=password, name=name,
        role=Role.ADMIN if first else Role.USER,
        enabled=first or RuntimeSettings.get().auto_enable_users,
    )
    return Response(_user_data(user), status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def login_view(request):
    email = (request.data.get("email") or "").strip()
    password = request.data.get("password") or ""
    user = authenticate(request, username=email, password=password)
    if user is None:
        return Response({"detail": "invalid email or password"}, status=400)
    if not user.enabled:
        return Response({"detail": "account is awaiting admin approval"}, status=403)
    from .models import RuntimeSettings

    if not (user.is_admin or RuntimeSettings.get().allow_non_admin_login):
        return Response({"detail": "logins are currently limited to admins"}, status=403)
    login(request, user)
    return Response(_user_data(user))


@api_view(["POST"])
@permission_classes([AllowAny])
def password_reset_confirm(request):
    """Set a new password from a one-time link (see ``reset_user_passwords``).

    Every bad link gives the same answer, so the endpoint does not say which part was wrong.
    The link stays valid after a rejected password, and stops working once a password is set.
    """
    user = user_from_link(request.data.get("uid"), request.data.get("token"))
    if user is None:
        return Response({"detail": "this link is invalid or has expired"}, status=400)
    password = request.data.get("password")
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        return Response({"detail": f"the password must have at least {MIN_PASSWORD_LENGTH} characters"}, status=400)
    try:
        validate_password(password, user)
    except ValidationError as exc:
        return Response({"detail": " ".join(exc.messages)}, status=400)
    user.set_password(password)
    user.save(update_fields=["password"])
    return Response(status=204)


@api_view(["POST"])
@permission_classes([AllowAny])
def logout_view(request):
    logout(request)
    return Response(status=204)


@ensure_csrf_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def me(request):
    """Current user (or null). Also sets the CSRF cookie the client echoes back."""
    if request.user.is_authenticated:
        return Response(_user_data(request.user))
    return Response(None)


@api_view(["PATCH"])
@permission_classes([AllowAny])
def update_profile(request):
    """Let the signed-in user edit their own display name and email."""
    if not request.user.is_authenticated:
        return Response({"detail": "not authenticated"}, status=401)
    fields = []
    if "name" in request.data:
        request.user.name = (request.data.get("name") or "").strip()
        fields.append("name")
    if "email" in request.data:
        email = (request.data.get("email") or "").strip()
        if not email:
            return Response({"detail": "email is required"}, status=400)
        if User.objects.filter(email__iexact=email).exclude(pk=request.user.pk).exists():
            return Response({"detail": "an account with this email already exists"}, status=400)
        request.user.email = email
        fields.append("email")
        
    # The worker address decides where submissions run and where the platform sends its
    # worker token, so only admins may change it.
    if ("worker_service_url" in request.data or "worker_service_port" in request.data) and not request.user.is_admin:
        return Response({"detail": "only admins can change the worker service"}, status=403)
    if "worker_service_url" in request.data:
        request.user.worker_service_url = (request.data.get("worker_service_url") or "").strip() or None
        fields.append("worker_service_url")
        
    # Validate and save the remote Docker worker service port
    if "worker_service_port" in request.data:
        raw_port = request.data.get("worker_service_port")
        if raw_port in (None, "", 0):
            request.user.worker_service_port = None
        else:
            try:
                port = int(raw_port)
            except (TypeError, ValueError):
                return Response({"detail": "worker service port must be a number"}, status=400)
            
            # Ensure the provided port is within the valid network port range
            if not (1 <= port <= 65535):
                return Response({"detail": "worker service port must be between 1 and 65535"}, status=400)
            request.user.worker_service_port = port
        fields.append("worker_service_port")
        
    if fields:
        request.user.save(update_fields=fields)
    return Response(_user_data(request.user))


#: What the admin Settings page edits. terminate_at_end and terminate_on_failure are kept
#: for the VNN import but have no effect, so they are not offered.
_SETTINGS_FIELDS = [
    "scheduler_enabled", "execution_backend", "max_parallel_nodes",
    "allow_non_admin_login", "auto_enable_users", "users_can_submit_tools",
    "users_can_submit_benchmarks", "allow_full_evaluation", "enforce_timeouts", "submission_timeout", "benchmark_timeout",
]


@api_view(["GET", "PATCH"])
@permission_classes([AllowAny])
def settings_view(request):
    """Read/patch the RuntimeSettings singleton (admin only)."""
    from .models import RuntimeSettings

    if not (request.user.is_authenticated and request.user.is_admin):
        return Response({"detail": "admin only"}, status=403)
    s = RuntimeSettings.get()
    if request.method == "PATCH":
        for f in _SETTINGS_FIELDS:
            if f in request.data:
                setattr(s, f, request.data[f])
        s.save()
    return Response({f: getattr(s, f) for f in _SETTINGS_FIELDS})


@api_view(["GET"])
@permission_classes([AllowAny])
def competition_info(request):
    """Active variant + its presentation hints, so the shell renders variant-specific
    form fields / result columns / score columns."""
    from comp_eval_platform.competitions import get_competition

    comp = get_competition()
    data = {"name": comp.name, "display_name": comp.display_name or comp.name, "presentation": None}
    try:
        pres = comp.presentation()
        data["presentation"] = {
            "result_columns": pres.result_columns,
            "submission_fields": pres.submission_fields,
            "score_columns": pres.score_columns,
            "branding": {
                "primary_color": pres.branding.primary_color,
                "hero_image": pres.branding.hero_image,
                "hero_max_width": pres.branding.hero_max_width,
                "favicon": pres.branding.favicon,
                "navbar_gradient": pres.branding.navbar_gradient,
                "accent_color": pres.branding.accent_color,
            },
            "landing": {
                "tagline": pres.landing.tagline,
                "links": pres.landing.links,
                "contacts": pres.landing.contacts,
                "related": pres.landing.related,
            },
            "guides": {name: asdict(g) for name, g in pres.guides.items()},
        }
    except NotImplementedError:
        pass
    return Response(data)


@api_view(["GET"])
@permission_classes([AllowAny])
def competition_asset(request, name):
    """Serve a branding asset file (favicon, hero image) shipped by the active variant."""
    from comp_eval_platform.competitions import get_competition

    path = get_competition().asset_path(name)
    if not path:
        raise Http404(name)
    return FileResponse(open(path, "rb"))