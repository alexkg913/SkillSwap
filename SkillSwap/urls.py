"""
URL configuration for SkillSwap project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin

from django.conf import settings
from django.conf.urls.static import static
from django.templatetags.static import static as static_url
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django.views.static import serve

urlpatterns = [
    # Browsers and crawlers ask for /favicon.ico directly, whatever <link> says.
    # Not permanent, so a future icon change isn't stuck in browser caches.
    path('favicon.ico', RedirectView.as_view(
        url=static_url('home/icons/favicon.ico'), permanent=False)),
    path('admin/', admin.site.urls),
    path('', include('home.urls')),
    path('login/', include("login.urls")),
    path('user_profile/', include("user_profile.urls")),

    path('messaging/', include('messaging.urls')),
    path('events/', include('events.urls')),
    path('tutoring/', include('tutoring.urls')),
    path('canvas/', include('canvas.urls')),

]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
elif settings.SKILLSWAP_SERVE_MEDIA:
    # static() is a no-op without DEBUG, so production needs an explicit route.
    # serve() rejects paths that escape MEDIA_ROOT.
    urlpatterns += [
        re_path(
            r"^%s(?P<path>.*)$" % settings.MEDIA_URL.lstrip("/"),
            serve,
            {"document_root": settings.MEDIA_ROOT},
        ),
    ]
