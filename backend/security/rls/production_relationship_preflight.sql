-- Read-only aggregate relationship preflight. Run via an authorized catalog/data
-- audit operator; this does not prove API-role permissions or absence of leakage.
-- Never return document content, identifiers, names or credentials.
SELECT
    (SELECT count(*) FROM public.document_chunks c
        LEFT JOIN public.document_units u ON u.id=c.document_unit_id AND u.document_id=c.document_id
        WHERE c.document_unit_id IS NOT NULL AND u.id IS NULL) AS invalid_chunk_unit_links,
    (SELECT count(*) FROM public.document_chunks c
        LEFT JOIN public.document_chunks p ON p.id=c.parent_chunk_id AND p.document_id=c.document_id
        WHERE c.parent_chunk_id IS NOT NULL AND p.id IS NULL) AS invalid_chunk_parent_links,
    (SELECT count(*) FROM public.conversations c JOIN public.projects p ON p.id=c.project_id
        WHERE c.user_id<>p.user_id) AS invalid_project_links,
    (SELECT count(*) FROM public.conversation_documents x
        JOIN public.conversations c ON c.id=x.conversation_id
        JOIN public.documents d ON d.id=x.document_id
        WHERE c.user_id<>d.user_id) AS invalid_conversation_document_links,
    (SELECT count(*) FROM public.message_attachments x
        JOIN public.messages m ON m.id=x.message_id JOIN public.conversations c ON c.id=m.conversation_id
        JOIN public.documents d ON d.id=x.document_id
        WHERE c.user_id<>d.user_id) AS invalid_attachment_links,
    (SELECT count(*) FROM pg_roles WHERE rolname='aqlyra_api_login') AS candidate_api_login_exists;
