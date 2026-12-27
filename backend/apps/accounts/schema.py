from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme


class FinFlowJWTScheme(SimpleJWTScheme):
    target_class = "apps.accounts.jwt_authentication.FinFlowJWTAuthentication"
