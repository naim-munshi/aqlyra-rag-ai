# Aqlyra pricing validation

The unlisted `/pricing` preview describes the current free experience and one
hypothetical Plus price point (JPY 980/month). It is not a public offer or an
estimate of willingness to pay. There is no checkout, interest capture, new
analytics, or change to existing access or usage limits.

## Preview safely

Run `AQLYRA_PRICING_PREVIEW=1 npm run dev` from `frontend/` and visit
`http://localhost:3000/pricing`. The flag is off by default. Vercel production
returns 404 even if the flag is set. Only enable it for a protected Vercel
Preview after verifying deployment access restrictions. The route is not
linked from the public site, is absent from the sitemap, and is tagged noindex
when rendered. Noindex is not an access control.

## Test before committing to a price

Use the preview in individually approved conversations with 5–10 people who
have a recurring document question workflow. Let them try the free product
first with a document they have permission to use. Then show everyone the
same concept and ask:

1. What would you have to use more often than the free plan allows?
2. At JPY 980/month, would you start a paid trial next month, stay free, or
   stop using the product? Why?
3. Which concrete improvement would change your answer?

Report invitations, completed sessions, and the number choosing each answer.
Keep only aggregate results by default; request permission before retaining
identifiable quotes. Treat stated intent as feedback, not revenue. If at least
three independent participants describe the same unmet need and choose a trial,
use that as a reason to investigate an actual paid test, not to enable billing.
Before accepting any money, verify unit costs, payment/refund handling, tax
display, terms and privacy disclosures, then ask for approval.
