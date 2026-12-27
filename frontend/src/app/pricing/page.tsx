import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

export const metadata: Metadata = {
  title: "Pricing Preview",
  description: "A draft comparison of current Aqlyra access and a proposed plan.",
  robots: { index: false, follow: false },
};

export const dynamic = "force-dynamic";

export default function PricingPage() {
  const deployment = process.env.VERCEL_ENV;
  const previewEnvironment =
    deployment === "preview" ||
    (!deployment && process.env.NODE_ENV === "development");
  if (!previewEnvironment || process.env.AQLYRA_PRICING_PREVIEW !== "1") {
    notFound();
  }

  return (
    <main className="min-h-screen bg-[var(--aq-bg)] px-5 py-12 text-[var(--aq-text)] sm:px-8">
      <div className="mx-auto max-w-4xl">
        <Link href="/" className="text-sm text-[var(--aq-blue)] underline underline-offset-4">
          Back to Aqlyra
        </Link>

        <header className="mt-10 max-w-2xl">
          <p className="text-xs font-semibold uppercase tracking-wider text-[var(--aq-muted)]">
            Research preview
          </p>
          <h1 className="mt-2 text-4xl font-bold tracking-tight sm:text-5xl">Aqlyra pricing</h1>
          <p className="mt-4 text-base leading-7 text-[var(--aq-muted)]">
            Aqlyra is free to use today. The paid plan below is an idea for feedback,
            not a subscription you can buy.
          </p>
        </header>

        <div className="mt-9 grid gap-4 sm:grid-cols-2">
          <section aria-labelledby="free-plan" className="rounded-2xl border border-[var(--aq-border)] bg-[var(--aq-panel)] p-6">
            <p className="text-xs font-semibold uppercase tracking-wider text-[var(--aq-muted)]">
              Available now
            </p>
            <h2 id="free-plan" className="mt-2 text-xl font-semibold">Free</h2>
            <p className="mt-3 text-3xl font-bold">¥0</p>
            <ul className="mt-5 list-disc space-y-2 pl-5 text-sm leading-6 text-[var(--aq-muted)]">
              <li>Ask questions about selected indexed documents.</li>
              <li>Open source citations when available.</li>
            </ul>
            <Link href="/help" className="mt-6 inline-block text-sm text-[var(--aq-blue)] underline underline-offset-4">
              See how Aqlyra works
            </Link>
          </section>

          <section aria-labelledby="plus-plan" className="rounded-2xl border border-[var(--aq-border)] bg-[var(--aq-panel)] p-6">
            <p className="text-xs font-semibold uppercase tracking-wider text-[var(--aq-muted)]">
              Not available
            </p>
            <h2 id="plus-plan" className="mt-2 text-xl font-semibold">Plus concept</h2>
            <p className="mt-3 text-3xl font-bold">
              ¥980 <span className="text-sm font-normal text-[var(--aq-muted)]">per month</span>
            </p>
            <p className="mt-5 text-sm leading-6 text-[var(--aq-muted)]">
              A price to test for people who regularly search longer documents or need
              more usage than the free plan. No limits or paid features are promised.
            </p>
            <p className="mt-6 text-sm font-semibold">No checkout or payment.</p>
          </section>
        </div>
      </div>
    </main>
  );
}
