from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve
from accounts.views import home_redirect_view


def _serve_media(request, path):
    return serve(request, path, document_root=settings.MEDIA_ROOT)


urlpatterns = [
    path('', home_redirect_view, name='home'),
    path('auth/', include('accounts.urls')),
    path('student/', include('students.urls')),
    path('exam/', include('examinations.urls')),
    path('administrator/', include('administrators.urls')),
    path('superadmin/', admin.site.urls),
    re_path(r'^media/(?P<path>.*)$', _serve_media),
]
