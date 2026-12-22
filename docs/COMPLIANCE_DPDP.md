# DPDP / consumer-protection self-audit (22 December 2026)

Self-audit against five common failure points for AI-built apps, prompted by a
public checklist about India's Digital Personal Data Protection Act, 2023
(DPDP Act). This is an engineering record, **not legal advice**; DPDP rules
phase in over time and a qualified legal review is still recommended before
any commercial launch. Penalties quoted in popular checklists are statutory
maximums.

| # | Check | Verdict | Evidence / action |
|---|-------|---------|-------------------|
| 1 | Children's data: age check at signup; under-18 needs verifiable parental/guardian consent (DPDP s.9); no tracking/behavioural monitoring/targeted ads at children | **Fixed (proportionate)** | Previously no age gate and no privacy/terms pages. Added an explicit 18+/guardian-consent declaration checkbox gating both Google sign-in and guest entry (`(auth)/auth/page.tsx`), plus `/privacy` and `/terms` pages stating the children's-data stance. No date-of-birth collection (declaration suffices for a free research tool; revisit if accounts ever hold sensitive data). No ads/tracking exist to disable. |
| 2 | Database secret/service key exposed in frontend code | **Already OK** | Frontend exposes only `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SITE_URL`. Anon key is public by design and access is constrained by row-level-security policies in `supabase/migrations/` and `bioai-platform/backend/migrations/` (per-user own-row policies). `service_role` references exist only in backend code/config and CI, never in `bioai-platform/frontend`. Secret-pattern scan of frontend source: no service keys, no `sk_live`, no JWT literals, no private keys. No committed real secret found, so no rotation required from this audit. |
| 3 | Session replay / analytics recording keystrokes by default | **Already OK, now explicit** | No PostHog/Hotjar/FullStory/Clarity/Mixpanel/GA in the frontend. Sentry is used for error reporting + 10% tracing only; no `replayIntegration`. Added explicit `sendDefaultPii: false` (client + server) with a comment so replay/PII cannot creep in silently. |
| 4 | Subscription with no cancel option (dark pattern; CCPA/consumer rules) | **Not applicable** | BioNexus has no paid plans, checkout, billing or subscriptions anywhere in frontend/backend (searched for stripe/razorpay/checkout/pricing/billing; only auth-state "subscription" variable matched). Terms page now states this and commits to publishing cancellation terms before any future charge. |
| 5 | No notice before auto-renewal (RBI e-mandate pre-debit notification) | **Not applicable** | No recurring payments exist (see #4), so no e-mandate/pre-debit notice duty arises. Revisit before introducing any paid tier. |

## Privacy notice

`/privacy` covers: data collected (Google account basics, anonymous guest
session, analysis inputs/results, Sentry error reports, hashed API keys),
purpose, children's-data stance, retention (guest 24h; signed-in history
while account exists), sharing (infrastructure processors; public scientific
services receive scientific input only), security (RLS, server-only secrets),
and rights/grievance route. **Maintainer TODO:** replace the grievance-contact
placeholder with a real monitored email before relying on the notice.

## Remaining maintainer actions

1. Fill in the grievance contact email in `/privacy`.
2. Get a legal review of `/privacy` + `/terms` before any commercialisation
   or paid tier (which would also trigger checks 4–5 for real).
3. If user-submitted data ever includes personal/health data, revisit the
   age-declaration approach and consent records.
