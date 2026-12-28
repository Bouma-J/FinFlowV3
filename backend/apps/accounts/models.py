"""
Utilisateurs, rôles et délégations de pouvoirs.

RBAC : on s'appuie sur les groupes et permissions natifs de Django
(un « rôle » = un `Group`). Les délégations permettent de transférer
temporairement les pouvoirs d'un valideur à un autre.
"""
import uuid
from datetime import timedelta

from django.contrib.auth.models import AbstractUser, UserManager as DjangoUserManager
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, validate_email
from django.db import models, router, transaction
from django.utils import timezone


class SensitiveChange(models.Model):
    class Kind(models.TextChoices):
        ROLE = "ROLE", "Droits du rôle"
        CONNECTOR = "CONNECTOR", "Connexion bancaire"
        ASSIGNMENT = "ASSIGNMENT", "Affectation d’un rôle sensible"
        ACCESS_REVIEW = "ACCESS_REVIEW", "Revue périodique des habilitations"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT)
    kind = models.CharField(max_length=14, choices=Kind.choices)
    target = models.CharField(max_length=64, blank=True)
    subject = models.CharField(max_length=180)
    summary = models.JSONField(default=dict)
    sealed_request = models.TextField(editable=False)
    requested_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True)
    status = models.CharField(max_length=10, default="PENDING")
    reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at", "-id"]
        permissions = [("approve_sensitivechange", "Peut viser une modification financière sensible")]
        indexes = [models.Index(fields=["tenant", "kind", "status"])]

from .capabilities import CAPABILITY_PERMISSIONS


class DataScope(models.TextChoices):
    OWN = "OWN", "Ses propres dossiers"
    AGENCY = "AGENCY", "Son agence"
    TENANT = "TENANT", "Toute la filiale"


class MfaMethod(models.TextChoices):
    TOTP = "TOTP", "Application d’authentification"
    EMAIL = "EMAIL", "E-mail"


def validate_mfa_delivery(method, email):
    if method == MfaMethod.EMAIL:
        try:
            validate_email(email or "")
        except ValidationError as exc:
            raise ValidationError({"email": "Une adresse e-mail valide est obligatoire pour recevoir les codes MFA."}) from exc


class UserManager(DjangoUserManager):
    """Superuser CLI = administrateur Groupe (is_group_level=True)."""

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_group_level", True)
        extra_fields.setdefault("tenant", None)
        extra_fields.setdefault("agency", None)
        return super().create_superuser(
            username, email=email, password=password, **extra_fields
        )


class User(AbstractUser):
    """Utilisateur rattaché à une filiale, ou de niveau Groupe."""

    objects = UserManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
        verbose_name="filiale",
        help_text="Vide pour un utilisateur de niveau Groupe.",
    )
    agency = models.ForeignKey(
        "tenants.Agency",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="primary_users",
        verbose_name="agence principale",
        help_text="Agence par défaut pour la création des dossiers.",
    )
    agencies = models.ManyToManyField(
        "tenants.Agency",
        blank=True,
        related_name="members",
        verbose_name="agences",
        help_text="Agences auxquelles l'utilisateur a accès.",
    )
    data_scope = models.CharField(
        "périmètre de données",
        max_length=10,
        choices=DataScope.choices,
        default=DataScope.AGENCY,
    )
    is_group_level = models.BooleanField(
        "utilisateur Groupe",
        default=False,
        help_text="Accès transverse de consolidation Groupe.",
    )
    employee_id = models.CharField("matricule", max_length=50, blank=True)
    cbs_id = models.CharField(
        "identifiant CBS (idGestionnaire)",
        max_length=64,
        blank=True,
        help_text="Identifiant Perfect / CBS du gestionnaire (optionnel).",
    )
    phone = models.CharField("téléphone", max_length=50, blank=True)
    idle_timeout_minutes = models.PositiveSmallIntegerField(
        "délai de déconnexion après inactivité (minutes)", default=2,
        validators=[MinValueValidator(1), MaxValueValidator(1440)],
    )
    mfa_required = models.BooleanField("MFA obligatoire", default=False)
    mfa_method = models.CharField("méthode MFA", max_length=5, choices=MfaMethod.choices, default=MfaMethod.TOTP)
    mfa_enabled = models.BooleanField("MFA activé", default=False)
    mfa_reenrollment_pending = models.BooleanField("nouvelle confirmation MFA requise", default=False, editable=False)
    mfa_session_version = models.PositiveIntegerField(default=0, editable=False)
    mfa_secret_encrypted = models.CharField(
        "secret TOTP",
        max_length=256,
        blank=True,
        help_text="Secret TOTP chiffré au repos (vide si MFA inactif).",
    )
    must_change_password = models.BooleanField(
        "doit changer le mot de passe",
        default=False,
        help_text=(
            "Si vrai, l'utilisateur doit définir un nouveau mot de passe "
            "après connexion (création ou régénération admin)."
        ),
    )

    class Meta:
        verbose_name = "utilisateur"
        verbose_name_plural = "utilisateurs"
        permissions = CAPABILITY_PERMISSIONS
        constraints = [
            models.CheckConstraint(
                condition=models.Q(idle_timeout_minutes__range=(1, 1440)),
                name="accounts_user_idle_timeout_range",
            ),
            models.CheckConstraint(
                condition=models.Q(mfa_method=MfaMethod.TOTP) | (models.Q(mfa_method=MfaMethod.EMAIL) & ~models.Q(email="")),
                name="accounts_user_valid_mfa_delivery",
            ),
        ]

    def __str__(self):
        return self.get_full_name() or self.username

    _policy_inputs = ("mfa_required", "mfa_method", "email", "idle_timeout_minutes")
    _mfa_state = ("mfa_enabled", "mfa_reenrollment_pending", "mfa_secret_encrypted", "mfa_session_version")

    @classmethod
    def from_db(cls, db, field_names, values):
        user = super().from_db(db, field_names, values)
        user._loaded_policy_inputs = {name: user.__dict__[name] for name in cls._policy_inputs if name in field_names}
        return user

    def refresh_from_db(self, using=None, fields=None, from_queryset=None):
        super().refresh_from_db(using=using, fields=fields, from_queryset=from_queryset)
        snapshot = self.__dict__.setdefault("_loaded_policy_inputs", {})
        snapshot.update({name: self.__dict__[name] for name in self._policy_inputs
                         if name in self.__dict__ and (fields is None or name in fields)})

    @property
    def mfa_secret(self):
        from apps.common.secret_crypto import decrypt_str

        return decrypt_str(self.mfa_secret_encrypted)

    @mfa_secret.setter
    def mfa_secret(self, value):
        from apps.common.secret_crypto import encrypt_str

        self.mfa_secret_encrypted = encrypt_str(value)

    def clean(self):
        validate_mfa_delivery(self.mfa_method, self.email)
        if self.data_scope not in DataScope.values:
            raise ValidationError({"data_scope": "Le périmètre du compte est inconnu."})
        if not self.is_group_level and self.tenant_id is None:
            raise ValidationError(
                "Un utilisateur filiale doit être rattaché à une filiale."
            )
        if self.is_group_level and self.tenant_id is not None:
            raise ValidationError(
                "Un utilisateur Groupe ne doit pas être rattaché à une filiale."
            )
        # Admin filiale (périmètre TENANT) : agence optionnelle.
        if (
            not self.is_group_level
            and self.agency_id is None
            and self.data_scope != DataScope.TENANT
        ):
            raise ValidationError(
                "Un utilisateur filiale doit être rattaché à une agence."
            )
        if self.agency_id and self.tenant_id:
            if self.agency.tenant_id != self.tenant_id:
                raise ValidationError(
                    "L'agence principale doit appartenir à la filiale de l'utilisateur."
                )

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        inputs = set(self._policy_inputs) if fields is None else set(self._policy_inputs).intersection(fields)
        if self._state.adding:
            validate_mfa_delivery(self.mfa_method, self.email)
        if not self._state.adding and inputs:
            database = kwargs.get("using") or router.db_for_write(type(self), instance=self)
            with transaction.atomic(using=database):
                policy = User.objects.using(database).select_for_update().values(
                    *self._policy_inputs, *self._mfa_state,
                ).get(pk=self.pk)
                if fields is None:
                    # Un formulaire ouvert avant un changement ne rétablit pas l'ancien facteur.
                    for name in self._mfa_state:
                        setattr(self, name, policy[name])
                    snapshot = getattr(self, "_loaded_policy_inputs", {})
                    for name in inputs:
                        if name not in self.__dict__ or (name in snapshot and self.__dict__[name] == snapshot[name]):
                            setattr(self, name, policy[name])
                effective = {name: getattr(self, name) if name in inputs else policy[name] for name in self._policy_inputs}
                validate_mfa_delivery(effective["mfa_method"], effective["email"])
                factor_changed = effective["mfa_method"] != policy["mfa_method"] or (
                    effective["mfa_method"] == MfaMethod.EMAIL and effective["email"] != policy["email"]
                )
                if factor_changed:
                    self.mfa_enabled = False
                    self.mfa_reenrollment_pending = policy["mfa_enabled"] or policy["mfa_reenrollment_pending"]
                    self.mfa_secret_encrypted = ""
                    self.mfa_session_version = policy["mfa_session_version"] + 1
                    if fields is not None:
                        kwargs["update_fields"] = set(fields) | set(self._mfa_state)
                elif effective["mfa_required"] != policy["mfa_required"] and not policy["mfa_enabled"]:
                    self.mfa_secret_encrypted = ""
                    self.mfa_session_version = policy["mfa_session_version"]
                    if effective["mfa_required"]:
                        self.mfa_session_version += 1
                    if fields is not None:
                        kwargs["update_fields"] = set(fields) | {"mfa_secret_encrypted", "mfa_session_version"}
                super().save(*args, **kwargs)
                if effective["idle_timeout_minutes"] != policy["idle_timeout_minutes"]:
                    LoginSession.objects.using(database).filter(user=self, expires_at__gt=timezone.now()).update(
                        expires_at=models.F("last_activity_at") + timedelta(minutes=effective["idle_timeout_minutes"]),
                    )
        else:
            super().save(*args, **kwargs)
        if inputs:
            snapshot = self.__dict__.setdefault("_loaded_policy_inputs", {})
            snapshot.update({name: getattr(self, name) for name in inputs})
        if self.agency_id and not self.agencies.filter(pk=self.agency_id).exists():
            self.agencies.add(self.agency)


class LoginSession(models.Model):
    """Session commune à la paire de jetons et à ses renouvellements."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    last_activity_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=("user", "expires_at"), name="accounts_login_idle_idx")]


class Delegation(models.Model):
    """Délégation temporaire de pouvoirs entre deux utilisateurs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    delegator = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="delegations_given",
        verbose_name="délégant",
    )
    delegate = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="delegations_received",
        verbose_name="délégataire",
    )
    reason = models.CharField("motif", max_length=255, blank=True)
    max_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    approval_required = models.BooleanField(default=False)
    product = models.ForeignKey("catalog.CreditProduct", null=True, blank=True, on_delete=models.PROTECT)
    agency = models.ForeignKey("tenants.Agency", null=True, blank=True, on_delete=models.PROTECT)
    step_kind = models.CharField(max_length=20, blank=True, choices=[("CONSULTATIVE", "Consultative"), ("DECISIONAL", "Décisionnelle")])
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_delegations")
    approved_at = models.DateTimeField(null=True, blank=True)
    start_date = models.DateField("début")
    end_date = models.DateField("fin")
    is_active = models.BooleanField("active", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "délégation de pouvoirs"
        verbose_name_plural = "délégations de pouvoirs"
        ordering = ["-start_date"]

    def __str__(self):
        return f"{self.delegator} → {self.delegate}"

    class Status(models.TextChoices):
        REVOKED = "REVOKED", "Révoquée"
        EXPIRED = "EXPIRED", "Expirée"
        INACTIVE_ACCOUNT = "INACTIVE_ACCOUNT", "Compte inactif"
        PENDING = "PENDING", "Approbation requise"
        SCHEDULED = "SCHEDULED", "Planifiée"
        ACTIVE = "ACTIVE", "En cours"

    @property
    def status(self):
        today = timezone.now().date()
        if not self.is_active:
            return self.Status.REVOKED
        if self.end_date < today:
            return self.Status.EXPIRED
        if not self.delegator.is_active or not self.delegate.is_active:
            return self.Status.INACTIVE_ACCOUNT
        if self.approval_required and not self.approved_by_id:
            return self.Status.PENDING
        if self.start_date > today:
            return self.Status.SCHEDULED
        return self.Status.ACTIVE

    @property
    def is_currently_valid(self):
        return self.status == self.Status.ACTIVE


class TenantRole(models.Model):
    """Rôle métier rattaché à une filiale (lié à un Group Django technique)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="roles",
        verbose_name="filiale",
    )
    name = models.CharField("nom du rôle", max_length=150)
    pack_code = models.CharField("code du profil standard", max_length=50, blank=True, editable=False)
    group = models.OneToOneField(
        "auth.Group",
        on_delete=models.CASCADE,
        related_name="tenant_role",
        verbose_name="groupe Django",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "rôle filiale"
        verbose_name_plural = "rôles filiale"
        ordering = ["tenant", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="unique_role_name_per_tenant",
            ),
            models.UniqueConstraint(fields=["tenant", "pack_code"], condition=~models.Q(pack_code=""), name="unique_role_pack_per_tenant"),
        ]

    def __str__(self):
        return f"{self.tenant.code} — {self.name}"


class EmailMfaChallenge(models.Model):
    """Un seul code en cours par compte et par opération."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=10)
    destination = models.EmailField()
    session_version = models.PositiveIntegerField()
    code_hash = models.CharField(max_length=128)
    sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "purpose"], name="accounts_mfa_email_operation"),
        ]
