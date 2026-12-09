-- Staging only. Requires the separately reviewed aqlyra_tenant_runtime role
-- and a request connection that cannot assume an owner or BYPASSRLS role.
-- Do not run in production without the shared auth/indexer role split.
GRANT SELECT, INSERT, UPDATE ON public.agent_runs TO aqlyra_tenant_runtime;
GRANT SELECT, INSERT ON public.agent_steps TO aqlyra_tenant_runtime;
GRANT SELECT, INSERT, UPDATE ON public.agent_daily_usage TO aqlyra_tenant_runtime;

ALTER TABLE public.agent_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY aqlyra_tenant_scope ON public.agent_runs
  FOR ALL TO aqlyra_tenant_runtime
  USING (user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), ''))
  WITH CHECK (user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), ''));

ALTER TABLE public.agent_steps ENABLE ROW LEVEL SECURITY;
CREATE POLICY aqlyra_tenant_scope ON public.agent_steps
  FOR ALL TO aqlyra_tenant_runtime
  USING (EXISTS (
    SELECT 1 FROM public.agent_runs r
    WHERE r.id = agent_steps.run_id
      AND r.user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), '')
  ))
  WITH CHECK (EXISTS (
    SELECT 1 FROM public.agent_runs r
    WHERE r.id = agent_steps.run_id
      AND r.user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), '')
  ));

ALTER TABLE public.agent_daily_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY aqlyra_tenant_scope ON public.agent_daily_usage
  FOR ALL TO aqlyra_tenant_runtime
  USING (user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), ''))
  WITH CHECK (user_id = NULLIF(current_setting('aqlyra.tenant_user_id', true), ''));
