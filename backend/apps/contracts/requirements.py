"""Sélection des actes obligatoires et de la version de rendu applicable."""
from copy import copy
import hashlib
import json

from .models import ContractCategory, ContractTemplate, ContractTemplateRevision


def template_spec(template):
    fields = ("name", "code", "category", "description", "engine", "extra_fields", "required_variables",
              "applies_to", "product_id", "amount_min", "amount_max", "ordering")
    values = {key: getattr(template, key) for key in fields}
    values["file"] = template.file.name or ""
    return json.loads(json.dumps(values, default=str))


def version_key(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def live_required_templates(application):
    templates = ContractTemplate.all_tenants.filter(
        tenant_id=application.tenant_id, is_active=True, is_required=True,
    ).exclude(category=ContractCategory.SURETY).select_related("product")
    return [template for template in templates if template.applies_to_application(application)]


def freeze_requirements(application):
    ids = []
    for template in live_required_templates(application):
        spec = template_spec(template)
        revision, _ = ContractTemplateRevision.objects.get_or_create(
            template=template, digest=version_key(spec), defaults={"spec": spec},
        )
        ids.append(revision.pk)
    return ids


def frozen_templates(application):
    ids = (application.approval_snapshot or {}).get("required_contract_revisions")
    if ids is None:
        return None
    result = {}
    for revision in ContractTemplateRevision.objects.filter(pk__in=ids, template__tenant_id=application.tenant_id).select_related("template"):
        template = copy(revision.template)
        for field, value in revision.spec.items():
            setattr(template, field, value)
        template.is_required = template.is_active = True
        template.approved_digest = revision.digest
        result[template.pk] = template
    return result


def template_for_application(application, template):
    frozen = frozen_templates(application)
    if frozen is None:
        return template
    if template.pk in frozen:
        return frozen[template.pk]
    template.is_required = False
    return template
