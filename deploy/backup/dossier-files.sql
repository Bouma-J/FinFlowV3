-- Les chemins proviennent des relations avec la base effectivement restaurée.
SELECT coalesce(json_agg(link), '[]'::json) FROM (
    SELECT 'GED' AS kind, a.id AS dossier, d.file, d.sha256
    FROM documents_document d
    JOIN django_content_type ct ON ct.id=d.content_type_id
    JOIN credits_creditapplication a ON a.id=d.object_id AND a.tenant_id=d.tenant_id
    WHERE ct.app_label='credits' AND ct.model='creditapplication'
      AND (NOT d.is_deleted OR coalesce(to_jsonb(d)->>'hold_reason','') <> '') AND d.file <> ''
    UNION ALL
    SELECT 'contrat', a.id, f.path, ''
    FROM contracts_generatedcontract c
    JOIN credits_creditapplication a ON a.id=c.application_id AND a.tenant_id=c.tenant_id
    CROSS JOIN LATERAL (VALUES (c.file), (c.signed_file)) AS f(path)
    WHERE f.path <> ''
) AS link;
