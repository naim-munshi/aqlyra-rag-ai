# Isolated text Converse checks

The Isolated text Converse workflow builds a clean Python 3.13 environment and audits every installed distribution before testing. It runs on backend pull requests. No provider credentials, account database or document dependencies are required.

For local reproduction, run the shell steps from .github/workflows/text-converse.yml in backend with RUNNER_TEMP set to an empty temporary directory and the listed synthetic environment values. The selected FastAPI tests use in-memory fixtures and mocked inference. The full backend suite separately exercises database integration and document behavior.

A passing result covers text routing, synthetic requests and the isolated dependency graph only. It cannot authorize a release or replace Core, container, voice, model-quality or independent review checks. Never point production traffic at this test environment.
