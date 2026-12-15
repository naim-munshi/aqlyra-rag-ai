# P0 production dependency remediation — 2026-12-15 JST

## Scope and evidence

- Actual Render Core deployed commit `d3069b68513205337a21bc4cc8beaff023a1597e` (2026-12-07), release branch unchanged, auto deploy disabled. Actual semantic worker deployed `28542fec4d10fb8e3e65a85a83ca90c929f66c7f` (2026-11-22). Vercel frontend latest READY main `82c9e786da0b06c417ccaeccaeba6ca87fcdac41`. These are distinct deployment histories.
- Main #303 already removed 13 pins, including orjson 3.11.9 and 12 LangChain/LangGraph/LangSmith packages. Main scheduled run 49391939403, 2026-12-14 21:02 UTC, reports zero known npm and pinned Python findings. That audit was not a resolved environment or deployed-image audit.
- Trail of Bits/OpenAI disclosure 2026-12-10: https://blog.trailofbits.com/2026/12/10/unpatched-critical-vulnerabilities-in-orjson/ . CVE-2026-111182 (deserialization integrity), CVE-2026-111186, CVE-2026-111189, CVE-2026-120505, CVE-2026-120506 (serializer issues; individual version applicability varies). All 3.11.x included in overall affected range; no safe upstream upgrade established. Installed dependency exposure is supported by manifest, not proven exploitability or incident. Need installed image inventory and exposure review; no malicious payloads tested.
- Existing #289 carries unrelated intelligence changes and #240 release synchronization is based on main. #270 previous release dependency backport is already merged. Use one minimal release-targeted draft from exact deployed SHA rather than merge unrelated main changes.

## Candidate changes

Reuse exactly the #303 requirements removal and both Docker installed-module/distribution guard checks; add same guard to existing backend CI. No application/auth/RAG/DB migration changes, no version downgrade, no findings ignored. Existing audit workflow adds isolated fully resolved core/voice/semantic/browser+core audit with pip check, inventory and strict pip-audit; npm build tooling high/critical now blocking; add builder/runtime OS+library image scans for core/voice/semantic/frontend using Grype 0.122.1 tarball SHA256 verified from release asset metadata at https://api.github.com/repos/anchore/grype/releases/tags/v0.122.1 (no unpinned scanner action). Grype high/critical gate includes unfixed findings. Candidate scans are not deployed image attestations; mutable base tags, platform images, provider-managed runtime and separately deployed SearXNG/voice/browser binaries need separate inventory/scan. No credentials or paid model calls.

## Completion gates

Fresh exact-head CI including both audit matrices and existing backend/full-stack tests, review all reported CVEs (including unfixed, transitive and OS), resolve failures without suppression, independently review candidate, prove production image identity and dependency inventory, verified authorized cutover and postdeploy smoke. Do not declare zero vulnerabilities or GO based on source removal alone. Existing old production dependencies remain live until approved deployment. No production mutation, merge, secret rotation or deployment in this candidate. Independent review and actual provider inventory remain pending.
