from uuid import uuid4

from django.utils import timezone
from rest_framework import serializers


class SigningMandateSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=200)
    position = serializers.CharField(max_length=150)
    reference = serializers.CharField(max_length=200)
    valid_from = serializers.DateField()
    valid_until = serializers.DateField(required=False, allow_null=True)
    mode = serializers.ChoiceField(choices=("INDIVIDUAL", "JOINT"))

    def validate(self, attrs):
        if attrs.get("valid_until") and attrs["valid_until"] < attrs["valid_from"]:
            raise serializers.ValidationError("La fin du pouvoir précède sa prise d’effet.")
        return attrs


def validate_mandates(rows, existing):
    if not isinstance(rows, list) or len(rows) > 100:
        raise serializers.ValidationError("Une liste de 100 mandats au maximum est attendue.")
    serializer = SigningMandateSerializer(data=rows, many=True)
    serializer.is_valid(raise_exception=True)
    previous = {row["id"]: row for row in existing}
    seen_ids, identities, result = set(), set(), []
    for item in serializer.validated_data:
        key = str(item.get("id") or "")
        if key and (key not in previous or key in seen_ids):
            raise serializers.ValidationError("Un mandat est inconnu ou répété sur cette fiche.")
        seen_ids.add(key)
        row = {**item, "id": key, "valid_from": item["valid_from"].isoformat(),
               "valid_until": item["valid_until"].isoformat() if item.get("valid_until") else None}
        identity = (row["name"].casefold(), row["reference"].casefold())
        if identity in identities:
            raise serializers.ValidationError("Une personne figure deux fois pour le même pouvoir.")
        identities.add(identity)
        # Une demande de génération déjà en file ne doit pas utiliser un pouvoir modifié.
        if previous.get(key) != row:
            row["id"] = str(uuid4())
        result.append(row)
    return result


def current_mandates(party, *, as_of=None):
    if party is None or not party.is_legal_entity:
        return []
    today = (as_of or timezone.localdate()).isoformat()
    return [row for row in party.signing_mandates if row["valid_from"] <= today
            and (not row["valid_until"] or row["valid_until"] >= today)]


def selected_mandates(party, selected_ids, *, field="signatory_ids", as_of=None):
    if not selected_ids:
        return []
    mandates = party.signing_mandates if party is not None and party.is_legal_entity else []
    by_id = {row["id"]: row for row in mandates}
    keys = [str(value) for value in selected_ids]
    if len(keys) != len(set(keys)) or any(key not in by_id for key in keys):
        raise serializers.ValidationError({field: "La sélection contient un mandat inconnu, modifié ou répété pour cette partie à l’acte."})
    selected = [by_id[key] for key in keys]
    current = current_mandates(party, as_of=as_of)
    if not set(keys) <= {row["id"] for row in current}:
        when = "date de signature" if as_of is not None else "date de génération"
        raise serializers.ValidationError({field: f"Un pouvoir sélectionné n’est pas valide à la {when}."})
    first = selected[0]
    if first["mode"] == "INDIVIDUAL" and len(selected) == 1:
        return selected
    joint = {row["id"] for row in current if row["mode"] == "JOINT" and row["reference"].casefold() == first["reference"].casefold()}
    if len(selected) < 2 or set(keys) != joint:
        raise serializers.ValidationError({field: "Choisissez un mandat individuel ou tous les cosignataires du même pouvoir conjoint."})
    return selected
