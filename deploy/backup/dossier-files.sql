-- La base d'un ancien snapshot peut précéder la création de certains champs.
-- Interroger uniquement les colonnes présentes, sans dépendre du code Django
-- actuellement installé ni des liens de la GED vers le dossier.
CREATE OR REPLACE FUNCTION pg_temp.finflow_file_links()
RETURNS TABLE(kind text, dossier text, file text, sha256 text)
LANGUAGE plpgsql AS $files$
DECLARE
    source record;
    snapshot_source record;
    relation regclass;
    fields text;
    owner_expr text;
    digest_expr text;
BEGIN
    FOR source IN SELECT * FROM (VALUES
        ('tenants_tenant', 'filiale', 'logo', ''),
        ('clients_client', 'KYC client', 'id_document_scan photo ifu_scan rccm_scan manager_id_document_scan', ''),
        ('credits_creditapplication', 'demande', 'request_letter_scan activity_ifu_scan activity_rccm_scan activity_ninea_scan', 'application'),
        ('credits_stockphoto', 'stock', 'image', ''),
        ('credits_externalbankaccount', 'relevé bancaire', 'statement', ''),
        ('credits_creditdocument', 'pièce crédit', 'file', 'credit_documents'),
        ('credits_financialdocument', 'analyse financière', 'file', 'analysis_documents'),
        ('credits_fieldvisit', 'visite', 'minutes', ''),
        ('credits_fieldvisitphoto', 'photo visite', 'image', ''),
        ('documents_document', 'GED', 'file', ''),
        ('guarantees_guarantee', 'garantie', 'document_scan expertise_report_scan lease_contract_scan legal_situation_certificate_scan registration_card_scan mechanical_expertise_scan technical_inspection_scan insurance_scan purchase_invoice_scan expertise_certificate_scan origin_certificate_scan pledge_deed_scan', 'guarantees'),
        ('guarantees_guaranteephoto', 'photo garantie', 'image', ''),
        ('guarantees_guaranteedocument', 'pièce garantie', 'file', ''),
        ('guarantees_guaranteereleaserequest', 'mainlevée', 'acte_generated acte_signed', ''),
        ('guarantees_guaranteeformalizationrequest', 'formalisation', 'acte_file acte_signed_file registration_proof', ''),
        ('sureties_surety', 'KYC caution', 'id_document_scan photo ifu_scan rccm_scan manager_id_document_scan', ''),
        ('sureties_suretydocument', 'pièce caution', 'file', ''),
        ('contracts_contracttemplate', 'modèle contrat', 'file', ''),
        ('contracts_generatedcontract', 'contrat', 'file signed_file', 'contracts'),
        ('collections_collectionaction', 'recouvrement', 'attachment', '')
    ) AS s(table_name, category, file_columns, approval_section)
    LOOP
        relation := to_regclass('public.' || source.table_name);
        SELECT string_agg(format('(t.%I)', a.attname), ',')
          INTO fields FROM pg_attribute a
         WHERE a.attrelid = relation AND NOT a.attisdropped
           AND a.attname = ANY(string_to_array(source.file_columns, ' '));
        IF fields IS NOT NULL THEN
            SELECT CASE WHEN source.table_name = 'documents_document' THEN 'coalesce(t.object_id::text, to_jsonb(t)->>''id'')'
                        WHEN EXISTS (SELECT FROM pg_attribute WHERE attrelid = relation AND attname = 'application_id' AND NOT attisdropped)
                        THEN 't.application_id::text' ELSE 't.id::text' END INTO owner_expr;
            digest_expr := quote_literal('');
            IF source.table_name = 'documents_document' THEN
                -- La purge physique supprime la ligne. Jusque-là, les versions
                -- retirées, sous rétention ou gelées doivent rester lisibles.
                digest_expr := 't.sha256';
            END IF;
            RETURN QUERY EXECUTE format(
                'SELECT %L::text, %s, f.path::text, %s::text FROM %s t CROSS JOIN LATERAL (VALUES %s) f(path) WHERE f.path <> %L',
                source.category, owner_expr, digest_expr, relation, fields, '');
        END IF;

        -- Les décisions peuvent désigner un fichier antérieur au fichier courant.
        IF source.approval_section <> '' THEN
            FOR snapshot_source IN
                SELECT s.* FROM (VALUES
                    ('credits_creditapplication', 'approval_snapshot', 'décision'),
                    ('workflow_approvaltask', 'decision_snapshot', 'avis')
                ) s(table_name, column_name, label)
                JOIN pg_attribute a ON a.attrelid = to_regclass('public.' || s.table_name)
                                   AND a.attname = s.column_name AND NOT a.attisdropped
            LOOP
                RETURN QUERY EXECUTE format($snapshot$
                    SELECT $1, t.id::text, item ->> col.name, ''::text
                      FROM public.%I t
                      CROSS JOIN LATERAL (SELECT t.%I -> $2 AS content) section
                      CROSS JOIN LATERAL jsonb_array_elements(CASE jsonb_typeof(section.content)
                          WHEN 'object' THEN jsonb_build_array(section.content)
                          WHEN 'array' THEN section.content ELSE '[]'::jsonb END) item
                      CROSS JOIN LATERAL unnest($3) col(name)
                     WHERE item ->> col.name <> ''
                $snapshot$, snapshot_source.table_name, snapshot_source.column_name)
                USING snapshot_source.label || ' / ' || source.category, source.approval_section,
                      string_to_array(source.file_columns, ' ');
            END LOOP;
        END IF;
    END LOOP;
END;
$files$;

SELECT row_to_json(link) FROM pg_temp.finflow_file_links() link;
