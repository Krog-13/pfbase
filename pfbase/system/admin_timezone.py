"""Use the admin display timezone only for Django admin requests."""
from django.conf import settings
from django.urls import Resolver404, resolve
from django.utils import timezone


class AdminTimezoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            match = resolve(request.path_info, urlconf=getattr(request, 'urlconf', None))
        except Resolver404:
            return self.get_response(request)
        if 'admin' in match.namespaces:
            with timezone.override(settings.ADMIN_TIME_ZONE):
                return self.get_response(request)
        return self.get_response(request)
