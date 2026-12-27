from django.db.models import F, Q


def required_verified_documents(documents, policy):
    documents = documents.filter(verification_status="VERIFIED")
    if not policy.require_independent_document_verifier:
        return documents
    return documents.filter(
        uploaded_by__isnull=False, verified_by__isnull=False,
    ).filter(Q(version=1) | Q(last_file_author__isnull=False)).exclude(verified_by=F("uploaded_by")).filter(
        Q(last_file_author__isnull=True) | ~Q(verified_by=F("last_file_author")),
    )


def independent_verifier(doc, verifier_id):
    return bool(doc.uploaded_by_id and verifier_id and (doc.version == 1 or doc.last_file_author_id)
                and verifier_id not in (doc.uploaded_by_id, doc.last_file_author_id))
