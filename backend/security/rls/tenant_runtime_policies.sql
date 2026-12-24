-- STAGING ACCEPTANCE SCRIPT; review the paired service-role SQL and exact grants.
-- Requires Neon Data API / pg_session_jwt on the target branch. The JWK is passed
-- only in the API connection startup packet; no private key is stored in PostgreSQL.
CREATE ROLE aqlyra_tenant_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

CREATE SCHEMA aqlyra_identity;
REVOKE ALL ON SCHEMA aqlyra_identity FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_identity TO aqlyra_tenant_runtime;
GRANT USAGE ON SCHEMA auth TO aqlyra_tenant_runtime;
GRANT EXECUTE ON FUNCTION auth.jwt_session_init(text), auth.user_id()
    TO aqlyra_tenant_runtime;

CREATE FUNCTION aqlyra_identity.current_tenant()
RETURNS text
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, auth, pg_temp
AS $tenant$
    SELECT auth.user_id()
$tenant$;
REVOKE ALL ON FUNCTION aqlyra_identity.current_tenant() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_identity.current_tenant() TO aqlyra_tenant_runtime;

CREATE FUNCTION aqlyra_identity.install_jwt(token text)
RETURNS text
LANGUAGE plpgsql VOLATILE SECURITY INVOKER
SET search_path = pg_catalog, auth, pg_temp
AS $install$
BEGIN
    IF session_user <> 'aqlyra_api_login' OR current_user <> 'aqlyra_tenant_runtime'
    THEN RETURN NULL; END IF;
    PERFORM auth.jwt_session_init(token);
    RETURN auth.user_id();
END;
$install$;
REVOKE ALL ON FUNCTION aqlyra_identity.install_jwt(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_identity.install_jwt(text) TO aqlyra_tenant_runtime;

CREATE ROLE aqlyra_tenant_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;


GRANT USAGE ON SCHEMA public TO aqlyra_tenant_runtime;

GRANT SELECT, UPDATE ON TABLE public.users TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.users FOR ALL TO aqlyra_tenant_runtime USING (id = aqlyra_identity.current_tenant()) WITH CHECK (id = aqlyra_identity.current_tenant());

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.documents TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.documents FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant()) WITH CHECK (user_id = aqlyra_identity.current_tenant());

ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.conversations TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.conversations FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant() AND (project_id IS NULL OR EXISTS (SELECT 1 FROM public.projects p WHERE p.id = conversations.project_id AND p.user_id = aqlyra_identity.current_tenant()))) WITH CHECK (user_id = aqlyra_identity.current_tenant() AND (project_id IS NULL OR EXISTS (SELECT 1 FROM public.projects p WHERE p.id = conversations.project_id AND p.user_id = aqlyra_identity.current_tenant())));

ALTER TABLE public.conversations ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.projects TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.projects FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant()) WITH CHECK (user_id = aqlyra_identity.current_tenant());

ALTER TABLE public.projects ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.memories TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.memories FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant() AND (source_message_id IS NULL OR EXISTS (SELECT 1 FROM public.messages m JOIN public.conversations c ON c.id = m.conversation_id WHERE m.id = memories.source_message_id AND c.user_id = aqlyra_identity.current_tenant()))) WITH CHECK (user_id = aqlyra_identity.current_tenant() AND (source_message_id IS NULL OR EXISTS (SELECT 1 FROM public.messages m JOIN public.conversations c ON c.id = m.conversation_id WHERE m.id = memories.source_message_id AND c.user_id = aqlyra_identity.current_tenant())));

ALTER TABLE public.memories ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.cloud_upload_intents TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.cloud_upload_intents FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant() AND (document_id IS NULL OR EXISTS (SELECT 1 FROM public.documents d WHERE d.id = cloud_upload_intents.document_id AND d.user_id = aqlyra_identity.current_tenant()))) WITH CHECK (user_id = aqlyra_identity.current_tenant() AND (document_id IS NULL OR EXISTS (SELECT 1 FROM public.documents d WHERE d.id = cloud_upload_intents.document_id AND d.user_id = aqlyra_identity.current_tenant())));

ALTER TABLE public.cloud_upload_intents ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.study_cases TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.study_cases FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant()) WITH CHECK (user_id = aqlyra_identity.current_tenant());

ALTER TABLE public.study_cases ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.document_units TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.document_units FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.document_units ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.document_chunks TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.document_chunks FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_chunks.document_id AND d.user_id = aqlyra_identity.current_tenant()) AND (document_unit_id IS NULL OR EXISTS (SELECT 1 FROM public.document_units u WHERE u.id = document_chunks.document_unit_id AND u.document_id = document_chunks.document_id))) WITH CHECK (EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_chunks.document_id AND d.user_id = aqlyra_identity.current_tenant()) AND (document_unit_id IS NULL OR EXISTS (SELECT 1 FROM public.document_units u WHERE u.id = document_chunks.document_unit_id AND u.document_id = document_chunks.document_id)));

ALTER TABLE public.document_chunks ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.embedding_records TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.embedding_records FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.document_chunks c JOIN public.documents d ON d.id = c.document_id WHERE c.id = embedding_records.chunk_id AND d.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.document_chunks c JOIN public.documents d ON d.id = c.document_id WHERE c.id = embedding_records.chunk_id AND d.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.embedding_records ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.memory_embeddings TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.memory_embeddings FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.memories m WHERE m.id = memory_id AND m.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.memories m WHERE m.id = memory_id AND m.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.memory_embeddings ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.messages TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.messages FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = conversation_id AND c.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = conversation_id AND c.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.conversation_documents TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.conversation_documents FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = conversation_id AND c.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = conversation_id AND c.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.conversation_documents ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.message_attachments TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.message_attachments FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.messages m JOIN public.conversations c ON c.id = m.conversation_id WHERE m.id = message_attachments.message_id AND c.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = message_attachments.document_id AND d.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.messages m JOIN public.conversations c ON c.id = m.conversation_id WHERE m.id = message_attachments.message_id AND c.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = message_attachments.document_id AND d.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.message_attachments ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.study_case_documents TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.study_case_documents FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant()) AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id AND d.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.study_case_documents ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.study_research_reports TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.study_research_reports FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.study_research_reports ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.study_universities TO aqlyra_tenant_runtime;

CREATE POLICY aqlyra_tenant_scope ON public.study_universities FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.study_cases s WHERE s.id = case_id AND s.user_id = aqlyra_identity.current_tenant()));

ALTER TABLE public.study_universities ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.agent_runs TO aqlyra_tenant_runtime;
CREATE POLICY aqlyra_tenant_scope ON public.agent_runs FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant()) WITH CHECK (user_id = aqlyra_identity.current_tenant());
ALTER TABLE public.agent_runs ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.agent_steps TO aqlyra_tenant_runtime;
CREATE POLICY aqlyra_tenant_scope ON public.agent_steps FOR ALL TO aqlyra_tenant_runtime USING (EXISTS (SELECT 1 FROM public.agent_runs r WHERE r.id = agent_steps.run_id AND r.user_id = aqlyra_identity.current_tenant())) WITH CHECK (EXISTS (SELECT 1 FROM public.agent_runs r WHERE r.id = agent_steps.run_id AND r.user_id = aqlyra_identity.current_tenant()));
ALTER TABLE public.agent_steps ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.agent_daily_usage TO aqlyra_tenant_runtime;
CREATE POLICY aqlyra_tenant_scope ON public.agent_daily_usage FOR ALL TO aqlyra_tenant_runtime USING (user_id = aqlyra_identity.current_tenant()) WITH CHECK (user_id = aqlyra_identity.current_tenant());
ALTER TABLE public.agent_daily_usage ENABLE ROW LEVEL SECURITY;

-- No grants to PUBLIC, token tables (password_reset_codes/email_verification_codes), or migrations.
